#!/usr/bin/env bash
set -Eeuo pipefail

INSTALLER_VERSION="2.3.0"

if [[ $# == 1 && $1 == --help ]]; then
    cat <<'HELP'
Usage:
  bash install.sh [--dry-run] [--source PATH] [--service-user NAME]
  bash install.sh --rollback [--dry-run]
  bash install.sh --help

Run as your regular user; privileged steps use sudo.
Root must explicitly supply --service-user NAME.
Exit codes: 0 success/unchanged, 1 operation failed, 2 invalid arguments,
3 cancelled, 4 unsupported host/installation, 5 verification failed,
6 recovery failed. See README.md before running on a live installation.
HELP
    exit 0
fi

python=/usr/bin/python3
# Test harness only: prefix system paths with a fake root and stub privileged commands.
if [[ -n ${RPI_TMON_TEST_ROOT:-} ]]; then
    [[ $RPI_TMON_TEST_ROOT == /* && $RPI_TMON_TEST_ROOT != / ]] || exit 4
    python="${RPI_TMON_TEST_ROOT%/}/usr/bin/python3"
fi
if [[ ! -x $python ]]; then
    printf 'Python 3.12 or later is required; no changes made.\n' >&2
    exit 4
fi

# FD 3 holds the stdlib installer; stdin stays available for interactive answers.
exec "$python" /dev/fd/3 "$INSTALLER_VERSION" "${BASH_SOURCE[0]}" "$@" 3<<'PY'
import argparse
import configparser
import datetime
import errno
from functools import wraps
import getpass
import inspect
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from contextlib import contextmanager


VERSION, INSTALLER = sys.argv[1:3]
UNIT = "rpi-tmon-mqtt.service"
RECOVERY = "/var/backups/rpi-tmon-mqtt"
SCRIPT = "RPi-TMon-MQTT.py"
VERSION_PATTERN = r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
OUTPUT_ERRORS = []


class Failure(Exception):
    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


class SafeTerminal:
    def __init__(self, stream, name):
        self.stream = stream
        self.name = name
        self.failed = False

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def lost(self, error):
        if error.errno not in (errno.EIO, errno.EPIPE):
            raise error
        self.failed = True
        OUTPUT_ERRORS.append(f"{self.name}: {errno.errorcode[error.errno]}")
        descriptor = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(descriptor, self.stream.fileno())
        finally:
            os.close(descriptor)

    def write(self, text):
        if not self.failed:
            try:
                return self.stream.write(text)
            except OSError as error:
                self.lost(error)
        return len(text)

    def flush(self):
        if not self.failed:
            try:
                self.stream.flush()
            except OSError as error:
                self.lost(error)


def report_error(message):
    print(message, file=sys.stderr, flush=True)
    if getattr(sys.stderr, "failed", False) and not getattr(sys.stdout, "failed", False):
        print(message, file=sys.stdout, flush=True)


def transactional(method):
    @wraps(method)
    def guarded(self, *args, **kwargs):
        previous = {sig: signal.signal(sig, self.interrupt)
                    for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM)}
        try:
            result = method(self, *args, **kwargs)
            self.checkpoint()
            return result
        except Failure as error:
            details = str(error)
            reason = self.cancellation()
            if reason and reason not in details:
                details += "\nDeferred until the recovery attempt finished: " + reason
            if self._critical:
                details += "\n" + self.describe_state()
            raise Failure(details, error.code) from None
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
            self._critical = False
    return guarded


def version_tuple(value):
    if not re.fullmatch(VERSION_PATTERN, value):
        raise Failure("Unrecognized program version; use the manual migration guide.", 4)
    return tuple(map(int, value.split(".")))


def answer(prompt, default=""):
    print(f"{prompt} [{default}]: ", end="", flush=True)
    data = bytearray()
    while True:
        char = os.read(0, 1)
        if not char:
            raise Failure("Input ended; cancelled without confirmation.", 3)
        if char == b"\n":
            break
        data.extend(char)
    return data.decode("utf-8").rstrip("\r") or default


def secret(default=None):
    for _ in range(3):
        hint = "required; hidden" if default is None else "Enter keeps the existing value; hidden"
        print(f"Broker password [{hint}]: ", end="", flush=True)
        result = subprocess.run(
            ["bash", "-c", 'IFS= read -rs reply || exit 1; printf "%s\\n" "$reply"'],
            stdout=subprocess.PIPE, text=True, check=False,
        )
        print()
        if result.returncode:
            raise Failure("Password input ended; cancelled.", 3)
        value = result.stdout.rstrip("\n")
        if default is not None:
            return value or default
        if value and value not in ("change-me", "your_mqtt_password"):
            return value
        print("A nonempty broker password, not an example placeholder, is required.")
    raise Failure("No password supplied after 3 attempts; cancelled; no changes made.", 3)


def absolute(value):
    path = PurePosixPath(value)
    if (not path.is_absolute() or value.startswith("//") or ".." in path.parts
            or not re.fullmatch(r"/[A-Za-z0-9_./-]+", value)):
        raise Failure("Use literal absolute paths without spaces or shell/systemd expansions.", 4)
    return str(path)


class Installer:
    def __init__(self, options, work):
        self.options = options
        self.work = Path(work)
        self.root = Path(os.environ["RPI_TMON_TEST_ROOT"]).resolve() if os.environ.get(
            "RPI_TMON_TEST_ROOT") else None
        self.python = self.path("/usr/bin/python3")
        self.unit_path = "/etc/systemd/system/" + UNIT
        self.invoking_user = os.environ.get("SUDO_USER") or getpass.getuser()
        self.user = options.service_user or self.invoking_user
        self.app = ""
        self.working = ""
        self.config = ""
        self.old = None
        self.stage = None
        self.created_dirs = []
        self._critical = False
        self._interrupted = None
        self._recovering = 0
        self._moved_apps = set()
        self._has_process_group = "process_group" in inspect.signature(subprocess.Popen).parameters
        self.uid = int(self.run(["id", "-u"]).stdout.strip())

    def enter_critical(self):
        if not (self._critical or self._recovering):
            self.run(["sudo", "-v"])
        self._critical = True

    def confirm_ssh(self):
        if self.options.dry_run:
            return
        ssh = any(name in os.environ for name in ("SSH_CONNECTION", "SSH_TTY"))
        multiplexed = any(name in os.environ for name in ("TMUX", "STY"))
        if ssh and not multiplexed:
            print("Warning: a dropped SSH connection can interrupt this session. Use tmux or screen.")
            if answer("Continue without tmux or screen?", "no") != "yes":
                raise Failure("Cancelled without tmux or screen; no changes made.", 3)

    def interrupt(self, signum, frame):
        self._interrupted = self._interrupted or signum
        if not (self._critical or self._recovering):
            raise Failure(self.cancellation() + " No cutover started.", 3)

    def cancellation(self):
        reasons = []
        if self._interrupted is not None:
            reasons.append("Interrupted by " + signal.Signals(self._interrupted).name + ".")
        if OUTPUT_ERRORS:
            reasons.append("Terminal output lost (" + ", ".join(OUTPUT_ERRORS) + ").")
        return " ".join(reasons)

    def checkpoint(self):
        sys.stdout.flush()
        sys.stderr.flush()
        if not self._recovering and self.cancellation():
            raise Failure(self.cancellation(), 5)

    @contextmanager
    def recovering(self):
        self._recovering += 1
        try:
            yield
        finally:
            self._recovering -= 1

    def describe_state(self):
        try:
            header = self.read(self.path(self.app) / SCRIPT).splitlines()[0]
            match = re.search(r"\bv(" + VERSION_PATTERN + r")\b", header)
            version = "v" + match[1] if match else "unrecognized script header"
        except (Failure, IndexError) as error:
            version = "unavailable (" + str(error) + ")"
        try:
            enabled, active = self.service_state()
            state = ("active" if active else "inactive") + ", " + (
                "enabled" if enabled else "disabled")
        except Failure as error:
            state = "unavailable (" + str(error) + ")"
        moved = []
        for path in sorted(self._moved_apps):
            try:
                if self.exists(path):
                    moved.append(str(path))
            except Failure as error:
                moved.append(str(path) + " (inspection failed: " + str(error) + ")")
        return (f"Installed: {version} at {self.app}; service: {state}.\n"
                "Moved application directories: " + (", ".join(moved) or "none") + ".\n"
                f"Recovery backup: {RECOVERY}/previous.tar.")

    def path(self, value):
        return self.root / str(value).lstrip("/") if self.root else Path(value)

    def run(self, args, *, privileged=False, user=None, check=True, binary=False, **kwargs):
        command = [str(arg) for arg in args]
        protected = self._critical or self._recovering
        if not self.root and (privileged or user is not None):
            command = ["sudo", *(["-n"] if protected else []),
                       *(["-u", user] if user else []), "--", *command]
        if protected:
            kwargs["stdin"] = subprocess.DEVNULL
            if self._has_process_group:
                kwargs["process_group"] = 0
            else:
                # Older filter-backported Pythons lack process_group; this engine is single-threaded.
                kwargs["preexec_fn"] = os.setpgrp
        try:
            result = subprocess.run(command, capture_output=True, check=False,
                                    timeout=kwargs.pop("timeout", 60), **kwargs)
        except subprocess.TimeoutExpired:
            raise Failure(f"{Path(str(args[0])).name} timed out; stopped.", 5) from None
        except OSError:
            raise Failure(f"Could not execute {Path(str(args[0])).name}; stopped.") from None
        if check and result.returncode:
            raise Failure(f"{Path(str(args[0])).name} failed (exit {result.returncode}); stopped.")
        if isinstance(result.stdout, bytes) and not binary and not kwargs.get("text"):
            result.stdout = result.stdout.decode("utf-8")
            result.stderr = result.stderr.decode("utf-8")
        return result

    def read(self, path):
        return self.run(["cat", path], privileged=True).stdout

    def exists(self, path):
        try:
            os.lstat(path)
            return True
        except FileNotFoundError:
            return False
        except PermissionError:
            code = "import os,sys; print(int(os.path.lexists(sys.argv[1])))"
            result = self.run([self.python, "-c", code, path], privileged=True)
            if result.stdout.strip() not in ("0", "1"):
                raise Failure("Cannot inspect a protected installation path.", 4)
            return result.stdout.strip() == "1"

    def symlink(self, path):
        try:
            return stat.S_ISLNK(os.lstat(path).st_mode)
        except FileNotFoundError:
            return False
        except PermissionError:
            code = "import os,sys; print(int(os.path.islink(sys.argv[1])))"
            result = self.run([self.python, "-c", code, path], privileged=True)
            if result.stdout.strip() not in ("0", "1"):
                raise Failure("Cannot inspect a protected installation path.", 4)
            return result.stdout.strip() == "1"

    def preflight(self):
        if sys.version_info < (3, 12) and not hasattr(tarfile, "data_filter"):
            raise Failure("Python 3.12 or later is required; no changes made.", 4)
        if self.uid == 0 and not self.options.service_user:
            raise Failure("Do not run as root without --service-user NAME.", 4)
        release = self.path("/etc/os-release").read_text()
        fields = {}
        for line in release.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                fields[key] = value.strip("'\"")
        if "debian" not in (fields.get("ID", "") + " " + fields.get("ID_LIKE", "")).split():
            raise Failure("Debian-family operating system required.", 4)
        if self.run(["uname", "-m"]).stdout.strip() != "aarch64":
            raise Failure("aarch64 architecture required.", 4)
        if self.path("/proc/1/comm").read_text().strip() != "systemd":
            raise Failure("systemd must be PID 1.", 4)
        self.run(["sudo", "-v"])
        self.account(self.user)

    def account(self, user):
        if not re.fullmatch(r"[a-z_][a-z0-9_-]*\$?", user):
            raise Failure("Unsupported service user name.", 4)
        entry = self.run(["getent", "passwd", user], check=False)
        fields = entry.stdout.strip().split(":")
        if entry.returncode or len(fields) != 7 or fields[2] == "0":
            raise Failure("Choose an existing non-root service user.", 4)
        return fields

    def producers(self):
        found = []
        for line in self.run(["ps", "-eo", "pid=,args="], timeout=5).stdout.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) != 2:
                continue
            try:
                arguments = shlex.split(parts[1])
            except ValueError:
                raise Failure("Cannot safely inspect the process list.", 4) from None
            if (arguments and Path(arguments[0]).name.startswith("python")
                    and any(Path(arg).name == SCRIPT for arg in arguments[1:])):
                found.append((int(parts[0]), arguments))
        return found

    def service_state(self):
        active = self.run(["systemctl", "is-active", "--quiet", UNIT], check=False)
        if active.returncode not in (0, 3):
            raise Failure("Cannot determine the service active state.", 4)
        enabled = self.run(["systemctl", "is-enabled", UNIT], check=False)
        if enabled.stdout.strip() not in ("enabled", "disabled"):
            raise Failure("Only enabled or disabled, unmasked local units are supported.", 4)
        return enabled.stdout.strip() == "enabled", active.returncode == 0

    def installed_version(self, app, interpreter, method=None):
        script = self.path(app) / SCRIPT
        header = self.read(script).splitlines()[0]
        match = re.search(r"\bv(" + VERSION_PATTERN + r")\b", header)
        detected_method = "header"
        if match is None:
            title = self.read(self.path(app) / "README.md").splitlines()[0]
            match = re.search(r"\bv(" + VERSION_PATTERN + r")\b", title)
            detected_method = "README"
        if match is None:
            raise Failure("Unknown installed version. See README: Migrate without parallel producers.", 4)
        version = match[1]
        if method == "--version" or (method is None and version_tuple(version) >= (2, 2, 0)):
            result = self.run([self.path(interpreter), script, "--version"])
            if result.stdout.strip() != "RPi-TMon-MQTT " + version:
                raise Failure("Installed header and --version disagree.", 4)
            detected_method = "--version"
        elif method is not None and method != detected_method:
            raise Failure("Installed version method does not match the recovery manifest.", 4)
        return version, detected_method

    def check_layout(self, app, config):
        broad = {"/", "/home", "/opt", "/etc", "/usr", "/var", "/var/lib", "/var/backups"}
        app, config = absolute(app), absolute(config)
        if app in broad or app.startswith(RECOVERY) or (
                not self.exists(self.path(self.unit_path))
                and app == str(Path(INSTALLER).resolve().parent)):
            raise Failure("Application target must be an isolated installation, not this source checkout.", 4)
        if config == app or config.startswith(app + "/") or app.startswith(config + "/"):
            raise Failure("Private configuration must be outside the application directory.", 4)
        if config in broad or config.startswith(RECOVERY):
            raise Failure("Unsafe private configuration target.", 4)
        for target in (self.path(app), self.path(config), self.path(self.unit_path), self.path(RECOVERY)):
            for parent in (target, *target.parents):
                if self.symlink(parent):
                    raise Failure("Symlinked installation or recovery paths need manual review.", 4)
                if self.root and parent == self.root:
                    break

    def detect(self):
        home = self.account(self.user)[5]
        self.app = absolute(home + "/RPi-TMon-MQTT")
        self.config = absolute(home + "/.config/rpi-tmon-mqtt/config.json")
        if self.exists(self.path(self.unit_path)):
            parser = configparser.ConfigParser(interpolation=None)
            try:
                parser.read_string(self.read(self.path(self.unit_path)))
                section = parser["Service"]
                arguments = shlex.split(section["ExecStart"])
                self.user = section["User"]
                self.working = absolute(section["WorkingDirectory"])
            except (configparser.Error, KeyError, ValueError):
                raise Failure("Unsupported unit; review the manual migration guide.", 4) from None
            if (len(arguments) != 4 or arguments[2] != "--config"
                    or Path(arguments[1]).name != SCRIPT):
                raise Failure("Unsupported ExecStart; use the manual migration guide.", 4)
            interpreter, script, _, self.config = arguments
            interpreter, script = absolute(interpreter), absolute(script)
            self.app = str(PurePosixPath(script).parent)
            self.account(self.user)
            overrides = self.run(["systemctl", "show", UNIT, "-p", "DropInPaths", "--value"])
            if overrides.stdout.strip():
                raise Failure("Unit drop-ins require manual review before installation.", 4)
            self.check_layout(self.app, self.config)
            version, method = self.installed_version(self.app, interpreter)
            if version_tuple(version) < (2, 0, 0):
                raise Failure("Legacy installation. See README: Migrate without parallel producers.", 4)
            enabled, active = self.service_state()
            self.old = dict(format=1, version=version, version_method=method,
                            created_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                            service_user=self.user, app_dir=self.app, config_path=self.config,
                            unit_path=self.unit_path, interpreter=interpreter,
                            enabled=enabled, active=active, installer_version=VERSION)
            if version_tuple(version) > version_tuple(VERSION) and not self.options.rollback:
                raise Failure("Installed version is newer; use --rollback to restore a saved version.", 4)
        else:
            legacy_cron = False
            for user in sorted({self.user, self.invoking_user, "root"}):
                cron = self.run(["crontab", "-u", user, "-l"], privileged=True, check=False)
                if cron.returncode not in (0, 1):
                    raise Failure("Could not inspect an existing crontab; no changes made.", 4)
                legacy_cron |= any(SCRIPT in line and not line.lstrip().startswith("#")
                                   for line in cron.stdout.splitlines())
            if self.exists(self.path(self.app)) or self.producers() or legacy_cron:
                raise Failure("Legacy or unknown installation. See README: Migrate without parallel producers.", 4)
            self.working = self.app
            self.check_layout(self.app, self.config)
        return self.old

    def prepare_source(self):
        source = self.options.source
        if source is None:
            if shutil.which("curl") is None:
                raise Failure("curl is required unless --source is supplied.", 4)
            source = self.work / "release.tar.gz"
            self.run(["curl", "-fsSL",
                      f"https://github.com/AxReds/RPi-TMon-MQTT/archive/refs/tags/v{VERSION}.tar.gz",
                      "-o", source])
        source = Path(source).resolve()
        if source.is_file():
            extracted = self.work / "source"
            extracted.mkdir()
            with tarfile.open(source) as archive:
                self.extract(archive, extracted, source=True)
            children = list(extracted.iterdir())
            source = children[0] if len(children) == 1 and children[0].is_dir() else extracted
        if not source.is_dir():
            raise Failure("Source must be a release directory or .tar.gz archive.", 4)
        required = (SCRIPT, "host_metrics.py", "config.example.json",
                    "integrations/systemd/" + UNIT, "tests")
        if not all((source / name).exists() for name in required):
            raise Failure("Incomplete application source.", 4)
        match = re.search(r'^__version__ = "(' + VERSION_PATTERN + r')"$',
                          (source / SCRIPT).read_text(), re.MULTILINE)
        if match is None or match[1] != VERSION:
            raise Failure("Source __version__ must equal INSTALLER_VERSION.", 4)
        for entry in source.rglob("*"):
            if ".git" not in entry.relative_to(source).parts and entry.is_symlink():
                raise Failure("Release source must not contain symlinks.", 4)
        return source

    def questions(self, source=None):
        if self.exists(self.path(self.config)):
            try:
                values = json.loads(self.read(self.path(self.config)))
            except ValueError:
                raise Failure("Existing private configuration is invalid JSON.", 4) from None
        else:
            values = json.loads(self.read(source / "config.example.json"))
            values.update(server="mqtt.example.invalid", username="example-user",
                          topic="example-host/host-metrics/v1",
                          host_id="example-host.example.invalid")
            values.pop("password", None)
        for key in ("server", "port", "username"):
            values[key] = answer("Broker " + key, str(values[key]))
        values["password"] = secret(values.get("password") if self.old else None)
        for key in ("topic", "host_id"):
            values[key] = answer(key, str(values[key]))
        user = answer("Service user", self.user)
        home = self.account(user)[5]
        app_default = home + "/RPi-TMon-MQTT" if not self.old and user != self.user else self.app
        config_default = home + "/.config/rpi-tmon-mqtt/config.json" if (
            not self.old and user != self.user) else self.config
        app = answer("Application path", app_default)
        config = answer("Private configuration path", config_default)
        if self.old and (user, app, config) != (self.user, self.app, self.config):
            raise Failure("Upgrades reuse the installed service user and paths; migrate them manually.", 4)
        self.check_layout(app, config)
        if not self.old and self.exists(self.path(app)):
            raise Failure("Application path already exists; no files will be overwritten.", 4)
        self.user, self.app, self.config = user, app, config
        if not self.old:
            self.working = self.app
        if answer("Edit advanced settings? (yes/no)", "no").lower() in ("y", "yes"):
            for key, default in (
                ("timeout", 60), ("sample_interval_seconds", 2),
                ("mqtt_connect_timeout_seconds", 5), ("mqtt_reconnect_min_seconds", 1),
                ("mqtt_reconnect_max_seconds", 60), ("mqtt_max_pending_messages", 4),
                ("mqtt_shutdown_timeout_seconds", 2), ("log_level", "INFO"),
            ):
                values[key] = answer(key, str(values.get(key, default)))
        try:
            for key in ("port", "timeout", "mqtt_reconnect_min_seconds",
                        "mqtt_reconnect_max_seconds", "mqtt_max_pending_messages"):
                if key in values:
                    if isinstance(values[key], str):
                        values[key] = int(values[key])
            for key in ("sample_interval_seconds", "mqtt_connect_timeout_seconds",
                        "mqtt_shutdown_timeout_seconds"):
                if key in values:
                    if isinstance(values[key], str):
                        values[key] = float(values[key])
        except (ValueError, TypeError):
            raise Failure("Numeric settings must contain valid numbers.", 4) from None
        print(f"Version: {VERSION}; service user: {self.user}; application: {self.app}")
        print(f"Private config: {self.config}; broker port: {values['port']}; password: (hidden)")
        print(f"Broker: {values['server']}; username: {values['username']}; "
              f"topic: {values['topic']}; host_id: {values['host_id']}")
        if answer("Proceed? (yes/no)", "no").lower() not in ("y", "yes"):
            raise Failure("Cancelled; installation unchanged.", 3)
        path = self.work / "config.json"
        path.write_text(json.dumps(values, indent=2) + "\n")
        path.chmod(0o600)
        return path

    def dependencies(self, install=True):
        missing = []
        for package in ("python3", "python3-paho-mqtt"):
            result = self.run(["dpkg-query", "-W", "-f=${Status}", package], check=False)
            if result.returncode or result.stdout.strip() != "install ok installed":
                missing.append(package)
        if install and missing:
            self.run(["apt-get", "update"], privileged=True)
            self.run(["apt-get", "install", "-y", "--no-install-recommends", *missing],
                     privileged=True)
        return missing

    def broker(self, config):
        if self.root:
            result = (self.root / "broker-result").read_text().strip()
            if result not in ("ok", "auth", "unreachable", "timeout"):
                raise Failure("Invalid scripted broker result.", 5)
        else:
            code = '''
import json, socket, sys, threading
import paho.mqtt.client as mqtt
config = json.load(open(sys.argv[1], encoding="utf-8"))
done, outcome = threading.Event(), ["timeout"]
client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
client.username_pw_set(config["username"], config["password"])
client.connect_timeout = config.get("mqtt_connect_timeout_seconds", 5)
def connected(client, userdata, flags, reason, properties):
    outcome[0] = "ok" if not reason.is_failure else (
        "auth" if reason.value in (4, 5, 134, 135) else "unreachable")
    done.set()
client.on_connect = connected
try:
    client.connect(config["server"], config["port"], config["timeout"])
    client.loop_start()
    done.wait(config.get("mqtt_connect_timeout_seconds", 5))
except (TimeoutError, socket.timeout):
    outcome[0] = "timeout"
except OSError:
    outcome[0] = "unreachable"
finally:
    client.disconnect()
    client.loop_stop()
print(outcome[0])
'''
            result = self.run([self.python, "-c", code, config]).stdout.strip()
        if result != "ok":
            reasons = {"auth": "authentication refused", "unreachable": "unreachable",
                       "timeout": "connection timeout"}
            raise Failure("Broker " + reasons.get(result, "check failed") + ".", 5)

    def validate_config(self, source, config, user=None):
        code = '''
import runpy, sys
sys.path.insert(0, sys.argv[1])
module = runpy.run_path(sys.argv[1] + "/RPi-TMon-MQTT.py")
module["load_settings"](sys.argv[2])
'''
        self.run([self.python, "-c", code, source, config], user=user)

    def unit_text(self, template):
        changes = {
            "Description": "Raspberry Pi host metrics over MQTT v" + VERSION,
            "User": self.user, "WorkingDirectory": self.working,
            "ExecStart": f"/usr/bin/python3 {self.app}/{SCRIPT} --config {self.config}",
        }
        lines = template.splitlines()
        for key, value in changes.items():
            indices = [index for index, line in enumerate(lines) if line.startswith(key + "=")]
            if len(indices) != 1:
                raise Failure("Unit template has missing or repeated required directives.", 4)
            lines[indices[0]] = key + "=" + value
        return "\n".join(lines) + "\n"

    def mkdir(self, path, mode=0o755, owner=None):
        path = Path(path)
        if not self.exists(path):
            if not self.exists(path.parent):
                self.mkdir(path.parent, mode, owner)
            self.run(["install", "-d", "-m", oct(mode)[2:], "-o", owner or self.user,
                      path], privileged=True)
            self.created_dirs.append(path)

    def install_file(self, source, target, mode, owner):
        self.run(["install", "-m", oct(mode)[2:], "-o", owner, source, target], privileged=True)

    def remove_tree(self, path):
        path = Path(path)
        if path in (self.work, self.path(self.app)) or str(path).startswith(str(self.work) + "/") or (
                path.parent == self.path(self.app).parent and path.name.startswith(
                    self.path(self.app).name + ".")):
            self.run(["rm", "-rf", "--", path], privileged=True)
        else:
            raise Failure("Refusing unsafe cleanup target.", 6)

    def stage_release(self, source):
        self.mkdir(self.path(self.app).parent)
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        self.stage = self.path(self.app + ".new-" + stamp)
        self.run(["mkdir", "-m", "755", self.stage], privileged=True)
        for entry in source.iterdir():
            if entry.name not in (".git", ".venv", "__pycache__"):
                self.run(["cp", "-a", entry, self.stage / entry.name], privileged=True)
        self.run(["chown", "-R", self.user, self.stage], privileged=True)
        program_tests = '''
from pathlib import Path
import sys, unittest
loader = unittest.TestLoader()
suite = unittest.TestSuite()
modules = sorted(path for path in Path("tests").glob("test_*.py")
                 if path.name != "test_installer.py")
if not modules:
    sys.exit("Release contains no program test modules")
for module in modules:
    suite.addTests(loader.discover("tests", pattern=module.name))
sys.exit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
'''
        self.run([self.python, "-c", program_tests],
                 user=self.user, cwd=self.stage, timeout=1800)
        print("Staged program Python tests passed (installer suite excluded).")
        unit = self.work / UNIT
        unit.write_text(self.unit_text((source / "integrations/systemd" / UNIT).read_text()))
        self.run(["systemd-analyze", "verify", unit], privileged=True)
        return unit

    def extract(self, archive, target, source=False):
        members = archive.getmembers()
        links = {PurePosixPath(member.name) for member in members if member.issym()}
        seen = set()
        for member in members:
            path = PurePosixPath(member.name)
            if (path.is_absolute() or ".." in path.parts or not path.parts
                    or str(path) in seen or member.islnk()
                    or not (member.isfile() or member.isdir() or member.issym())
                    or any(parent in links for parent in path.parents)):
                raise Failure("Unsafe archive entry; recovery material left untouched.", 4)
            seen.add(str(path))
            if source and member.issym():
                raise Failure("Release archive must not contain symlinks.", 4)
            if not source:
                if path.parts[0] not in ("application", "unit", "config", "manifest.json"):
                    raise Failure("Unexpected recovery archive entry.", 4)
                if member.issym():
                    link = PurePosixPath(member.linkname)
                    if path.parts[0] != "application" or (
                            link.is_absolute() and not re.fullmatch(
                                r"/usr/bin/python[0-9.]*", str(link))):
                        raise Failure("Unsafe recovery symlink.", 4)
                    if ".." in link.parts:
                        raise Failure("Parent-relative recovery symlink requires manual review.", 4)
        archive.extractall(target, filter="fully_trusted")

    def manifest(self, path):
        try:
            data = json.loads(path.read_text())
            expected = {"format", "version", "version_method", "created_at", "service_user",
                        "app_dir", "config_path", "unit_path", "interpreter", "enabled",
                        "active", "installer_version"}
            if (set(data) != expected or data["format"] != 1
                    or type(data["enabled"]) is not bool or type(data["active"]) is not bool
                    or data["version_method"] not in ("--version", "header", "README")
                    or version_tuple(data["version"]) < (2, 0, 0)
                    or data["unit_path"] != self.unit_path):
                raise ValueError
            datetime.datetime.fromisoformat(data["created_at"])
            self.account(data["service_user"])
            self.check_layout(data["app_dir"], data["config_path"])
            absolute(data["interpreter"])
        except (ValueError, KeyError, TypeError):
            raise Failure("Invalid recovery manifest; no changes made.", 4) from None
        return data

    def unpack_backup(self, archive_path, target):
        self.run(["tar", "-tf", archive_path])
        target.mkdir()
        with tarfile.open(archive_path) as archive:
            self.extract(archive, target)
        if not all((target / name).is_file() for name in ("application/" + SCRIPT, "unit",
                                                         "config", "manifest.json")):
            raise Failure("Recovery archive is incomplete.", 4)
        manifest = self.manifest(target / "manifest.json")
        parser = configparser.ConfigParser(interpolation=None)
        try:
            parser.read_string((target / "unit").read_text())
            service = parser["Service"]
            command = shlex.split(service["ExecStart"])
            if (service["User"] != manifest["service_user"] or command != [
                    manifest["interpreter"], manifest["app_dir"] + "/" + SCRIPT,
                    "--config", manifest["config_path"]]):
                raise ValueError
            absolute(service["WorkingDirectory"])
        except (configparser.Error, KeyError, ValueError):
            raise Failure("Recovery unit does not match the manifest.", 4) from None
        return manifest

    def snapshot(self):
        bundle = self.work / "snapshot"
        bundle.mkdir(mode=0o700)
        for source, name in ((self.path(self.app), "application"),
                             (self.path(self.unit_path), "unit"),
                             (self.path(self.config), "config")):
            self.run(["cp", "-a", source, bundle / name], privileged=True)
        (bundle / "manifest.json").write_text(json.dumps(self.old, indent=2) + "\n")
        archive = self.work / "previous.tar"
        self.run(["tar", "-cpf", archive, "-C", bundle, "application", "unit", "config",
                  "manifest.json"], privileged=True)
        self.run(["chown", str(self.uid), archive], privileged=True)
        archive.chmod(0o600)
        verified = self.unpack_backup(archive, self.work / "backup-verify")
        if verified != self.old:
            raise Failure("Recovery manifest verification failed.", 5)
        self.run(["install", "-d", "-m", "700", "-o", "root", "-g", "root",
                  self.path(RECOVERY)], privileged=True)
        items = ((archive, "previous.tar", 0o600),
                 (bundle / "manifest.json", "manifest.json", 0o600),
                 (Path(INSTALLER).resolve(), "install.sh", 0o700))
        saved = {}
        try:
            for source, name, mode in items:
                target = self.path(RECOVERY + "/" + name)
                if self.exists(target):
                    saved[name] = self.work / ("saved-" + name)
                    self.run(["cp", "-a", target, saved[name]], privileged=True)
                self.install_file(source, str(target) + ".tmp", mode, "root")
            for _, name, _ in items:
                target = self.path(RECOVERY + "/" + name)
                self.run(["mv", "--", str(target) + ".tmp", target], privileged=True)
        except Failure:
            for _, name, _ in items:
                target = self.path(RECOVERY + "/" + name)
                if name in saved:
                    self.run(["cp", "-a", saved[name], target], privileged=True)
                elif self.exists(target):
                    self.run(["rm", "-f", "--", target], privileged=True)
                self.run(["rm", "-f", "--", str(target) + ".tmp"], privileged=True)
            raise

    def stop(self):
        deadline = time.monotonic() + 30
        self.run(["systemctl", "stop", UNIT], privileged=True, timeout=30)
        while True:
            state = self.run(["systemctl", "is-active", "--quiet", UNIT], check=False,
                             timeout=5)
            self.checkpoint()
            if state.returncode == 3 and not self.producers():
                return
            if time.monotonic() >= deadline:
                raise Failure("Producer did not stop within 30 seconds; cutover refused.", 5)
            time.sleep(0.25)

    def enabled(self, enabled):
        self.run(["systemctl", "enable" if enabled else "disable", UNIT], privileged=True)

    def start_verify(self, version, method, interpreter):
        deadline = time.monotonic() + 20
        self.run(["systemctl", "reset-failed", UNIT], privileged=True, timeout=5)
        self.run(["systemctl", "start", UNIT], privileged=True, timeout=20)
        self.checkpoint()
        while True:
            self.checkpoint()
            active = self.run(["systemctl", "is-active", "--quiet", UNIT], check=False, timeout=5)
            pid = self.run(["systemctl", "show", UNIT, "-p", "MainPID", "--value"],
                           timeout=5).stdout.strip()
            restarts = self.run(["systemctl", "show", UNIT, "-p", "NRestarts", "--value"],
                                timeout=5).stdout.strip()
            processes = self.producers()
            if active.returncode == 0 and pid.isdecimal() and int(pid) > 0 and restarts == "0":
                listed = [process for process, arguments in processes
                          if str(self.path(self.app) / SCRIPT) in arguments
                          or self.app + "/" + SCRIPT in arguments]
                if listed == [int(pid)] and len(processes) == 1:
                    actual, _ = self.installed_version(self.app, interpreter, method)
                    if actual != version:
                        raise Failure("Installed version verification failed.", 5)
                    if version_tuple(version) >= (2, 2, 0):
                        journal = self.run(["journalctl", "_SYSTEMD_UNIT=" + UNIT,
                                            "_PID=" + pid, "-o", "cat", "--no-pager"],
                                           privileged=True).stdout
                        if f"RPi-TMon-MQTT v{version} starting " not in journal:
                            if time.monotonic() < deadline:
                                time.sleep(0.25)
                                continue
                            raise Failure("Fresh startup line for MainPID not found.", 5)
                    self.checkpoint()
                    return pid
            if time.monotonic() >= deadline:
                raise Failure("Service verification failed within 20 seconds.", 5)
            time.sleep(0.25)

    def apply_config(self, candidate, app):
        directory = self.path(self.config).parent
        self.mkdir(directory, 0o700)
        self.run(["chmod", "700", directory], privileged=True)
        self.run(["chown", self.user, directory], privileged=True)
        temporary = directory / (".config-" + self.work.name)
        try:
            self.install_file(candidate, temporary, 0o600, self.user)
            self.validate_config(app, temporary, self.user)
            self.run(["mv", "--", temporary, self.path(self.config)], privileged=True)
        finally:
            self.run(["rm", "-f", "--", temporary], privileged=True)

    def restore(self, bundle, manifest, *, current_version, current_method, current_interpreter,
                current_enabled, current_active):
        verification = self.work / "restore-unit"
        verification.mkdir(exist_ok=True)
        self.run(["cp", bundle / "unit", verification / UNIT], privileged=True)
        self.run(["systemd-analyze", "verify", verification / UNIT], privileged=True)
        app = self.path(self.app)
        moved = app.with_name(app.name + ".rollback-" + self.work.name)
        current = self.work / "before-restore"
        current.mkdir()
        for path, name in ((self.path(self.unit_path), "unit"), (self.path(self.config), "config")):
            if self.exists(path):
                self.run(["cp", "-a", path, current / name], privileged=True)
        moved_app = False
        installed_app = False
        self.enter_critical()
        try:
            self.checkpoint()
            self.stop()
            if self.exists(app):
                self._moved_apps.add(moved)
                try:
                    self.run(["mv", "--", app, moved], privileged=True)
                finally:
                    moved_app = self.exists(moved)
            self.checkpoint()
            installed_app = True
            self.run(["cp", "-a", bundle / "application", app], privileged=True)
            self.checkpoint()
            self.run(["cp", "-a", bundle / "unit", self.path(self.unit_path)], privileged=True)
            self.install_file(bundle / "config", self.path(self.config), 0o600, self.user)
            self.run(["systemctl", "daemon-reload"], privileged=True)
            self.enabled(manifest["enabled"])
            pid = self.start_verify(manifest["version"], manifest["version_method"],
                                    manifest["interpreter"])
            if not manifest["active"]:
                self.stop()
            self.checkpoint()
        except Failure as original:
            print("Restore failed: " + str(original), file=sys.stderr)
            try:
                with self.recovering():
                    self.stop()
                    if installed_app:
                        self.remove_tree(app)
                    if moved_app:
                        self.run(["mv", "--", moved, app], privileged=True)
                    for path, name in ((self.path(self.unit_path), "unit"),
                                       (self.path(self.config), "config")):
                        if (current / name).exists():
                            self.run(["cp", "-a", current / name, path], privileged=True)
                    self.run(["systemctl", "daemon-reload"], privileged=True)
                    self.enabled(current_enabled)
                    self.start_verify(current_version, current_method, current_interpreter)
                    if not current_active:
                        self.stop()
                print("Pre-rollback installation recovered; backup remains intact.", file=sys.stderr)
            except Failure as recovery:
                raise Failure("Restore failed AND current-version recovery failed: " + str(recovery), 6) from None
            raise Failure("Restore failed; current-version recovery succeeded; backup remains intact.", 5) from None
        if moved_app:
            self.remove_tree(moved)
        print(f"Restored v{manifest['version']}; verification PID {pid}.")

    def backup_copy(self):
        archive = self.path(RECOVERY + "/previous.tar")
        if not self.exists(archive):
            raise Failure("nothing to roll back")
        local = self.work / "rollback.tar"
        local.write_bytes(self.run(["cat", archive], privileged=True, binary=True).stdout)
        local.chmod(0o600)
        manifest = self.unpack_backup(local, self.work / "restore")
        external = json.loads(self.read(self.path(RECOVERY + "/manifest.json")))
        if external != manifest:
            raise Failure("Recovery manifest does not match the archive.", 4)
        if self.old is None or any(manifest[key] != self.old[key] for key in (
                "service_user", "app_dir", "config_path", "unit_path")):
            raise Failure("Recovery paths/user do not match the installed unit.", 4)
        return self.work / "restore", manifest

    @transactional
    def rollback(self):
        self.confirm_ssh()
        current_state = self.service_state() if self.old else None
        bundle, manifest = self.backup_copy()
        if current_state is None:
            raise Failure("An installed service state is required for rollback.", 4)
        if self.old["version"] == manifest["version"]:
            print("Installed version already equals the backup version; no changes made.")
            return
        print(f"Current v{self.old['version']}; target v{manifest['version']}; backup {manifest['created_at']}.")
        if self.options.dry_run:
            print("Would validate/extract backup, stop, restore application/unit/config, daemon-reload,")
            print("restore enabled state, start once, verify version/log/single producer, restore inactive state.")
            return
        if answer('Type "rollback" to confirm', "cancel") != "rollback":
            raise Failure("Rollback cancelled; no changes made.", 3)
        self.restore(bundle, manifest, current_version=self.old["version"],
                     current_method=self.old["version_method"],
                     current_interpreter=self.old["interpreter"],
                     current_enabled=current_state[0], current_active=current_state[1])
        print("Backup and saved installer retained. To upgrade again, run the v2.3.0 installer.")

    def dry_run(self, source):
        missing = self.dependencies(install=False)
        print(f"Dry run: application {self.app}; config {self.config}; user {self.user}")
        print("Packages to install: " + (", ".join(missing) or "none"))
        print("Would stage source, run Python tests as the service user, validate config and unit.")
        print(self.unit_text(self.read(source / "integrations/systemd" / UNIT)), end="")
        if self.old and self.old["version"] != VERSION:
            print(f"Would create {RECOVERY}/previous.tar (600), manifest.json (600), install.sh (700).")
            print("Would stop and wait for producer exit; atomically swap the application.")
        elif self.old:
            print("Already installed: would offer reconfiguration only; never replace the backup.")
        print("Would install/validate private config and unit, daemon-reload, start once and verify.")
        print("Would restore enabled/active state (or enable a verified first installation).")
        print("No packages, broker connections, files or service state changed.")

    def reconfigure(self, source):
        if answer("Already installed: reconfigure only? (yes/no)", "no").lower() not in ("y", "yes"):
            print("Already installed; no changes made.")
            return
        candidate = self.questions(source)
        self.dependencies()
        self.validate_config(self.path(self.app), candidate)
        self.broker(candidate)
        saved = self.work / "original-config"
        self.run(["cp", "-a", self.path(self.config), saved], privileged=True)
        self.enter_critical()
        try:
            self.checkpoint()
            self.stop()
            self.apply_config(candidate, self.path(self.app))
            pid = self.start_verify(VERSION, "--version", self.old["interpreter"])
            if not self.old["active"]:
                self.stop()
            self.checkpoint()
        except Failure as original:
            print("Reconfiguration failed: " + str(original), file=sys.stderr)
            try:
                with self.recovering():
                    self.stop()
                    self.run(["cp", "-a", saved, self.path(self.config)], privileged=True)
                    if self.old["active"]:
                        self.start_verify(VERSION, "--version", self.old["interpreter"])
            except Failure as recovery:
                raise Failure("Reconfiguration recovery failed: " + str(recovery), 6) from None
            raise Failure("Reconfiguration failed; previous configuration restored.", 5) from None
        print(f"Reconfigured v{VERSION}; verification PID {pid}; previous.tar unchanged.")

    @transactional
    def install(self):
        self.confirm_ssh()
        source = self.path(self.app) if self.old and self.old["version"] == VERSION else self.prepare_source()
        if self.options.dry_run:
            self.dry_run(source)
            return
        if self.old and self.old["version"] == VERSION:
            self.reconfigure(source)
            return
        candidate = self.questions(source)
        self.dependencies()
        while True:
            self.validate_config(source, candidate)
            try:
                self.broker(candidate)
                break
            except Failure as error:
                print(str(error), file=sys.stderr)
                if answer("Re-enter broker settings? (yes/no)", "no").lower() not in ("y", "yes"):
                    raise
                candidate = self.questions(source)
        staged_unit = self.stage_release(source)
        old_dir = self.path(self.app + ".old-" + self.work.name)
        original_config = self.work / "first-install-config"
        config_directory_metadata = None
        if self.old:
            self.snapshot()
        elif self.exists(self.path(self.config)):
            self.run(["cp", "-a", self.path(self.config), original_config], privileged=True)
            config_directory_metadata = self.run(
                ["stat", "-c", "%a %u %g", self.path(self.config).parent],
                privileged=True).stdout.split()
        swapped = False
        installed_app = False
        self.enter_critical()
        try:
            self.checkpoint()
            if self.old:
                self.stop()
                self._moved_apps.add(old_dir)
                try:
                    self.run(["mv", "--", self.path(self.app), old_dir], privileged=True)
                finally:
                    swapped = self.exists(old_dir)
            self.checkpoint()
            installed_app = True
            self.run(["mv", "--", self.stage, self.path(self.app)], privileged=True)
            self.stage = None
            self.checkpoint()
            self.apply_config(candidate, self.path(self.app))
            self.mkdir(self.path(self.unit_path).parent, owner="root")
            self.install_file(staged_unit, self.path(self.unit_path), 0o644, "root")
            self.run(["systemctl", "daemon-reload"], privileged=True)
            pid = self.start_verify(VERSION, "--version", "/usr/bin/python3")
            self.enabled(self.old["enabled"] if self.old else True)
            if self.old and not self.old["active"]:
                self.stop()
            self.checkpoint()
        except Failure as original:
            print("Installation failed: " + str(original), file=sys.stderr)
            with self.recovering():
                if self.old:
                    try:
                        bundle, manifest = self.backup_copy()
                        self.restore(
                            bundle, manifest,
                            current_version=VERSION if installed_app else self.old["version"],
                            current_method="--version" if installed_app else self.old["version_method"],
                            current_interpreter="/usr/bin/python3" if installed_app else self.old["interpreter"],
                            current_enabled=self.old["enabled"], current_active=self.old["active"],
                        )
                        if swapped and self.exists(old_dir):
                            self.remove_tree(old_dir)
                        print("Automatic rollback succeeded.", file=sys.stderr)
                    except Failure as recovery:
                        raise Failure("Automatic rollback failed: " + str(recovery), 6) from None
                else:
                    if self.exists(self.path(self.unit_path)):
                        self.stop()
                    if installed_app:
                        self.remove_tree(self.path(self.app))
                    self.run(["rm", "-f", "--", self.path(self.unit_path)], privileged=True)
                    if original_config.exists():
                        self.run(["cp", "-a", original_config, self.path(self.config)], privileged=True)
                        self.run(["chmod", config_directory_metadata[0],
                                  self.path(self.config).parent], privileged=True)
                        self.run(["chown", ":".join(config_directory_metadata[1:]),
                                  self.path(self.config).parent], privileged=True)
                    else:
                        self.run(["rm", "-f", "--", self.path(self.config)], privileged=True)
                    self.run(["systemctl", "daemon-reload"], privileged=True)
                    print("First installation cleaned up.", file=sys.stderr)
            raise Failure("Installation failed; previous state recovered.", 5) from None
        if swapped:
            self.remove_tree(old_dir)
        print(f"Installed v{VERSION}; verification PID {pid}.")
        if self.old:
            print(f"Backup: {RECOVERY}/previous.tar")
            print(f"Rollback: sudo bash {RECOVERY}/install.sh --rollback --service-user {self.user}")
        else:
            print("First installation: nothing to roll back until a successful upgrade.")
        print("Logs: journalctl -t rpi-tmon-mqtt --no-pager")

    def cleanup(self):
        if self.stage is not None and self.exists(self.stage):
            self.remove_tree(self.stage)
        for directory in reversed(self.created_dirs):
            if self.exists(directory):
                if not self.run(["ls", "-A", directory], privileged=True).stdout.strip():
                    self.run(["rmdir", "--", directory], privileged=True)
        # Privileged snapshots can contain files unreadable to the invoking user.
        for name in ("snapshot", "backup-verify", "restore", "before-restore"):
            path = self.work / name
            if path.exists():
                self.remove_tree(path)


def main():
    parser = argparse.ArgumentParser(
        description="Guided install/upgrade and offline rollback; see bash install.sh --help.")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--source")
    parser.add_argument("--service-user")
    parser.add_argument("--rollback", action="store_true")
    options = parser.parse_args(sys.argv[3:])
    if options.rollback and options.source:
        parser.error("--rollback cannot be combined with --source")
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="rpi-tmon-installer-") as work:
        installer = Installer(options, work)
        sys.stdout = SafeTerminal(sys.stdout, "stdout")
        sys.stderr = SafeTerminal(sys.stderr, "stderr")

        try:
            installer.preflight()
            installer.detect()
            if options.rollback:
                installer.rollback()
            else:
                installer.install()
        finally:
            installer.cleanup()


try:
    main()
except Failure as error:
    report_error("ERROR: " + str(error))
    sys.exit(error.code)
except (OSError, ValueError, tarfile.TarError, UnicodeError) as error:
    report_error(f"ERROR: {type(error).__name__}; operation stopped. No success is claimed.")
    sys.exit(1)
PY
