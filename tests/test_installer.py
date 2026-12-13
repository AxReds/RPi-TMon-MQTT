import errno
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
APP = "/home/example-user/RPi-TMon-MQTT"
CONFIG = "/home/example-user/.config/rpi-tmon-mqtt/config.json"
UNIT = "/etc/systemd/system/rpi-tmon-mqtt.service"
BACKUP = "/var/backups/rpi-tmon-mqtt"
KEEP_ANSWERS = "\n" * 10 + "yes\n"
FIRST_PASSWORD = "synthetic-password-entered-for-test"
FIRST_ANSWERS = "\n".join(["", "", "", FIRST_PASSWORD, "", "", "", "", "", "", "yes"]) + "\n"

STUB = r'''
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import sys

root = Path(os.environ["RPI_TMON_TEST_ROOT"])
command, *args = sys.argv
command = Path(command).name
with open(os.environ["CALLS_LOG"], "a") as log:
    log.write(json.dumps([command, *args]) + "\n")
control = json.loads((root / "control.json").read_text())
state_path = root / "state.json"
state = json.loads(state_path.read_text())
unit = root / "etc/systemd/system/rpi-tmon-mqtt.service"
def save():
    state_path.write_text(json.dumps(state))
def version():
    if not unit.exists():
        return "missing"
    text = unit.read_text()
    line = next(line for line in text.splitlines() if line.startswith("ExecStart="))
    script = shlex.split(line.split("=", 1)[1])[1]
    return re.search(r'__version__ = "([^"]+)"', (root / script.lstrip("/")).read_text())[1]
if command == "sudo":
    sys.exit(0 if args == ["-v"] else 99)
elif command == "id":
    print(control.get("uid", 1000))
elif command == "uname":
    print(control.get("architecture", "aarch64"))
elif command == "getent":
    user = args[-1]
    print(f"{user}:x:1000:1000:Example:/home/{user}:/bin/bash")
elif command == "chown":
    pass
elif command == "install":
    mode, directory, paths = 0o755, False, []
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "-d":
            directory = True
        elif arg in ("-m", "-o", "-g"):
            index += 1
            if arg == "-m":
                mode = int(args[index], 8)
        else:
            paths.append(arg)
        index += 1
    if directory:
        for value in paths:
            path = Path(value)
            path.mkdir(parents=True, exist_ok=True)
            path.chmod(mode)
    else:
        shutil.copyfile(*paths)
        Path(paths[-1]).chmod(mode)
elif command == "dpkg-query":
    if args[-1] in control.get("missing_packages", []):
        sys.exit(1)
    print("install ok installed")
elif command == "apt-get":
    if args[0] not in ("update", "install"):
        sys.exit(99)
    if control.get("apt_failure"):
        sys.exit(1)
elif command == "curl":
    if "curl_archive" not in control:
        sys.exit(99)
    if args[:2] != ["-fsSL", "https://github.com/AxReds/RPi-TMon-MQTT/archive/refs/tags/v2.3.0.tar.gz"]:
        sys.exit(99)
    shutil.copyfile(control["curl_archive"], args[args.index("-o") + 1])
elif command == "crontab":
    if "-l" not in args:
        sys.exit(99)
    user = args[args.index("-u") + 1]
    print(control.get("crontabs", {}).get(user, control.get("cron", "")))
elif command == "systemd-analyze":
    if args[0] != "verify" or Path(args[1]).name != "rpi-tmon-mqtt.service":
        sys.exit(99)
    if control.get("unit_failure"):
        sys.exit(1)
elif command == "systemctl":
    action = args[0]
    if args[-1] != "rpi-tmon-mqtt.service" and action != "show" and action != "daemon-reload":
        sys.exit(99)
    if action == "is-active":
        sys.exit(0 if state["active"] else 3)
    elif action == "is-enabled":
        print("enabled" if state["enabled"] else "disabled")
        sys.exit(0 if state["enabled"] else 1)
    elif action == "show":
        field = args[args.index("-p") + 1]
        print({"DropInPaths": control.get("dropins", ""),
               "MainPID": str(state.get("pid", 4242)),
               "NRestarts": str(state.get("restarts", 0))}[field])
    elif action == "stop":
        state["active"] = False
        save()
    elif action == "start":
        current = version()
        attempts = state.setdefault("start_attempts", {})
        attempts[current] = attempts.get(current, 0) + 1
        save()
        if (current in control.get("fail_start_versions", []) or
                attempts[current] <= control.get("fail_start_counts", {}).get(current, 0)):
            sys.exit(1)
        state["active"] = True
        state["journal_reads"] = 0
        save()
        interrupt = control.get("signal_on_start", {})
        if current == interrupt.get("version") and not state.get("signal_sent"):
            state["signal_sent"] = True
            save()
            os.kill(os.getppid(), interrupt["number"])
        if current == control.get("drop_output_on_start"):
            (root / "output-lost").write_text("disconnected terminal")
    elif action in ("enable", "disable"):
        state["enabled"] = action == "enable"
        save()
    elif action == "reset-failed":
        state["restarts"] = 0
        save()
    elif action != "daemon-reload":
        sys.exit(99)
elif command == "ps":
    if control.get("orphan"):
        print("999 python3 /home/example-user/RPi-TMon-MQTT/RPi-TMon-MQTT.py")
    elif state["active"] and unit.exists():
        line = next(line for line in unit.read_text().splitlines() if line.startswith("ExecStart="))
        arguments = shlex.split(line.split("=", 1)[1])
        print(str(state.get("pid", 4242)) + " " + shlex.join(arguments))
elif command == "journalctl":
    if args != ["_SYSTEMD_UNIT=rpi-tmon-mqtt.service",
                "_PID=" + str(state.get("pid", 4242)), "-o", "cat", "--no-pager"]:
        sys.exit(99)
    state["journal_reads"] = state.get("journal_reads", 0) + 1
    save()
    if state["journal_reads"] > control.get("empty_journal_reads", 0):
        print("RPi-TMon-MQTT v" + version() + " starting (synthetic runtime)")
else:
    sys.exit(99)
'''


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="installer-test-")
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.root = self.base / "root"
        self.bin = self.base / "bin"
        self.source = self.base / "release"
        self.calls_path = self.base / "calls.jsonl"
        self.argv_path = self.base / "python-argv"
        for path in (self.root, self.bin, self.source, self.base / "tmp"):
            path.mkdir()
        for path in ("etc", "proc/1", "usr/bin", "home/example-user", "etc/systemd/system"):
            (self.root / path).mkdir(parents=True, exist_ok=True)
        (self.root / "etc/os-release").write_text('ID=debian\nVERSION_ID="13"\n')
        (self.root / "proc/1/comm").write_text("systemd\n")
        (self.root / "broker-result").write_text("ok")
        self.control = {}
        self.state = dict(active=False, enabled=False, pid=4242, restarts=0)
        self.save()
        stub = self.bin / "stub"
        stub.write_text(f"#!{sys.executable}\n" + STUB)
        stub.chmod(0o755)
        for name in ("sudo", "systemctl", "systemd-analyze", "journalctl", "apt-get",
                     "dpkg-query", "curl", "crontab", "ps", "id", "getent", "uname",
                     "install", "chown"):
            (self.bin / name).symlink_to(stub)
        self.wrapper(self.root / "usr/bin/python3")
        self.create_source()
        self.env = {
            **os.environ,
            "RPI_TMON_TEST_ROOT": str(self.root),
            "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
            "CALLS_LOG": str(self.calls_path),
            "ARGV_LOG": str(self.argv_path),
            "TMPDIR": str(self.base / "tmp"),
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def wrapper(self, path, prelude=""):
        path.parent.mkdir(parents=True, exist_ok=True)
        if prelude:
            launcher = (prelude + "\nimport sys\nsys.argv = sys.argv[1:]\n"
                        "path = sys.argv[0]\n"
                        "exec(compile(open(path).read(), path, 'exec'), "
                        "{'__name__': '__main__', '__file__': path})\n")
            execute = (
                'if [[ $1 == /dev/fd/3 ]]; then\n'
                f"    exec {shlex.quote(sys.executable)} -c {shlex.quote(launcher)} \"$@\"\n"
                "fi\n"
                f"exec {shlex.quote(sys.executable)} \"$@\"\n"
            )
        else:
            execute = f"exec {shlex.quote(sys.executable)} \"$@\"\n"
        path.write_text(
            "#!/bin/bash\n"
            'printf "%s\\n" "$@" >> "$ARGV_LOG"\n'
            + execute
        )
        path.chmod(0o755)

    def create_source(self):
        for name in ("RPi-TMon-MQTT.py", "host_metrics.py", "config.example.json", "install.sh"):
            shutil.copyfile(ROOT / name, self.source / name)
        (self.source / "README.md").write_text("# RPi-TMon-MQTT v2.3.0\n")
        unit = self.source / "integrations/systemd/rpi-tmon-mqtt.service"
        unit.parent.mkdir(parents=True)
        shutil.copyfile(ROOT / "integrations/systemd/rpi-tmon-mqtt.service", unit)
        tests = self.source / "tests"
        tests.mkdir()
        (tests / "test_smoke.py").write_text(
            "import unittest\n"
            "class Smoke(unittest.TestCase):\n"
            "    def test_release(self):\n"
            "        self.assertTrue(True)\n"
        )
        (tests / "test_installer.py").write_text(
            "raise RuntimeError('installer suite must never run during staging')\n"
        )

    def save(self):
        (self.root / "control.json").write_text(json.dumps(self.control))
        (self.root / "state.json").write_text(json.dumps(self.state))

    def file(self, logical):
        return self.root / logical.lstrip("/")

    def fixture(self, version="2.2.0", venv=False, active=True, enabled=True):
        app = self.file(APP)
        shutil.copytree(self.source, app)
        script = (app / "RPi-TMon-MQTT.py").read_text().replace("2.3.0", version)
        if version in ("2.0.0", "2.1.0", "1.1.0"):
            script = "\n".join(line for line in script.splitlines()
                               if 'parser.add_argument("--version"' not in line) + "\n"
        (app / "RPi-TMon-MQTT.py").write_text(script)
        (app / "README.md").write_text(f"# RPi-TMon-MQTT v{version}\n")
        (app / "obsolete-file").write_text("old release artifact")
        interpreter = "/usr/bin/python3"
        if venv:
            interpreter = APP + "/.venv/bin/python"
            self.wrapper(self.file(interpreter))
            (app / ".venv/previous-environment").write_text("preserve this environment")
        template = (self.source / "integrations/systemd/rpi-tmon-mqtt.service").read_text()
        template = template.replace("v2.3.0", "v" + version)
        template = template.replace("REPLACE_WITH_NON_ROOT_USER", "example-user")
        template = template.replace("/ABSOLUTE/PATH/TO/PROJECT", APP)
        template = template.replace("/ABSOLUTE/PATH/TO/PRIVATE/config.json", CONFIG)
        template = template.replace("ExecStart=/usr/bin/python3", "ExecStart=" + interpreter)
        self.file(UNIT).write_text(template)
        config = json.loads((ROOT / "config.example.json").read_text())
        config.update(username="example-user", password="change-me",
                      server="mqtt.example.invalid", host_id="example-host.example.invalid",
                      topic="example-host/host-metrics/v1", sample_interval_seconds=3.5)
        self.file(CONFIG).parent.mkdir(parents=True)
        self.file(CONFIG).parent.chmod(0o700)
        self.file(CONFIG).write_text(json.dumps(config))
        self.file(CONFIG).chmod(0o600)
        self.state.update(active=active, enabled=enabled)
        self.save()
        return config

    def invoke(self, *args, answers=None, script=None):
        if answers is None:
            answers = KEEP_ANSWERS if self.file(UNIT).exists() else FIRST_ANSWERS
        return subprocess.run(
            ["bash", str(script or ROOT / "install.sh"), *args],
            input=answers, capture_output=True, text=True, env=self.env, timeout=100,
        )

    def install(self, **kwargs):
        return self.invoke("--source", str(self.source), "--service-user", "example-user", **kwargs)

    def rollback(self, **kwargs):
        return self.invoke("--rollback", "--service-user", "example-user",
                           answers=kwargs.pop("answers", "rollback\n"),
                           script=self.file(BACKUP + "/install.sh"), **kwargs)

    def assert_ok(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def calls(self):
        return [json.loads(line) for line in self.calls_path.read_text().splitlines()]

    def mutations(self):
        readonly = {"sudo", "id", "getent", "uname", "dpkg-query", "crontab", "ps"}
        return [call for call in self.calls() if call[0] not in readonly
                and not (call[0] == "systemctl" and call[1] in ("show", "is-active", "is-enabled"))]

    def tree_hash(self):
        digest = hashlib.sha256()
        for entry in sorted(self.root.rglob("*")):
            digest.update(str(entry.relative_to(self.root)).encode())
            digest.update(str(stat.S_IMODE(entry.lstat().st_mode)).encode())
            if entry.is_file():
                digest.update(entry.read_bytes())
        return digest.hexdigest()

    def test_first_install_and_unit_verification(self):
        self.control["empty_journal_reads"] = 1
        self.save()
        self.assert_ok(self.install())
        config = self.file(CONFIG)
        self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(config.parent.stat().st_mode), 0o700)
        self.assertEqual(json.loads(config.read_text())["server"], "mqtt.example.invalid")
        unit = self.file(UNIT).read_text()
        for line in ("Description=Raspberry Pi host metrics over MQTT v2.3.0",
                     "SyslogIdentifier=rpi-tmon-mqtt", "RestartPreventExitStatus=75",
                     "ExecStart=/usr/bin/python3 " + APP + "/RPi-TMon-MQTT.py --config " + CONFIG):
            self.assertIn(line, unit)
        calls = self.calls()
        self.assertEqual(sum(call[:2] == ["systemctl", "start"] for call in calls), 1)
        self.assertEqual([call for call in calls if call[0] == "journalctl"], [
            ["journalctl", "_SYSTEMD_UNIT=rpi-tmon-mqtt.service",
             "_PID=4242", "-o", "cat", "--no-pager"],
        ] * 2)
        self.assertTrue(json.loads((self.root / "state.json").read_text())["enabled"])
        self.assertFalse(self.file(BACKUP + "/previous.tar").exists())

    def test_upgrade_all_supported_fixtures_and_backup(self):
        for version in ("2.0.0", "2.1.0", "2.2.0"):
            with self.subTest(version=version):
                if self.file(APP).exists():
                    shutil.rmtree(self.file(APP))
                    shutil.rmtree(self.file(CONFIG).parent)
                expected = self.fixture(version, venv=version == "2.2.0")
                self.calls_path.unlink(missing_ok=True)
                result = self.install()
                self.assert_ok(result)
                self.assertIn(
                    "Rollback: sudo bash /var/backups/rpi-tmon-mqtt/install.sh "
                    "--rollback --service-user example-user", result.stdout,
                )
                self.assertEqual(sum(call[:2] == ["systemctl", "start"] for call in self.calls()), 1)
                self.assertEqual(json.loads(self.file(CONFIG).read_text()), expected)
                self.assertFalse(self.file(APP + "/obsolete-file").exists())
                self.assertFalse(self.file(APP + "/.venv").exists())
                recovery = self.file(BACKUP)
                self.assertEqual(stat.S_IMODE(recovery.stat().st_mode), 0o700)
                self.assertEqual([path.name for path in recovery.glob("*.tar")], ["previous.tar"])
                self.assertEqual(stat.S_IMODE((recovery / "previous.tar").stat().st_mode), 0o600)
                manifest = json.loads((recovery / "manifest.json").read_text())
                self.assertEqual(set(manifest), {
                    "format", "version", "version_method", "created_at", "service_user",
                    "app_dir", "config_path", "unit_path", "interpreter", "enabled",
                    "active", "installer_version",
                })
                self.assertEqual(manifest["version"], version)
                self.assertEqual(manifest["version_method"],
                                 "--version" if version == "2.2.0" else "header")
                with tarfile.open(recovery / "previous.tar") as archive:
                    self.assertIn("application/obsolete-file", archive.getnames())
                    if version == "2.2.0":
                        self.assertIn("application/.venv/previous-environment", archive.getnames())

    def test_inactive_disabled_state_survives_upgrade_and_rollback(self):
        for active, enabled in ((False, False), (False, True), (True, False)):
            with self.subTest(active=active, enabled=enabled):
                if self.file(APP).exists():
                    shutil.rmtree(self.file(APP))
                    shutil.rmtree(self.file(CONFIG).parent)
                self.fixture("2.1.0", active=active, enabled=enabled)
                self.assert_ok(self.install())
                state = json.loads((self.root / "state.json").read_text())
                self.assertEqual((state["active"], state["enabled"]), (active, enabled))
                self.assert_ok(self.rollback())
                state = json.loads((self.root / "state.json").read_text())
                self.assertEqual((state["active"], state["enabled"]), (active, enabled))

    def test_legacy_and_unknown_installations_stop_before_changes(self):
        for case in ("1.1.0", "unknown", "running", "cron"):
            with self.subTest(case=case):
                if case == "1.1.0":
                    self.fixture("1.1.0")
                elif case == "unknown":
                    self.file(UNIT).unlink()
                elif case == "running":
                    shutil.rmtree(self.file(APP))
                    self.control["orphan"] = True
                else:
                    self.control.pop("orphan")
                    self.control["cron"] = "@reboot python3 " + APP + "/RPi-TMon-MQTT.py"
                self.save()
                before = self.tree_hash()
                result = self.install()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Migrate without parallel producers", result.stderr)
                self.assertEqual(self.tree_hash(), before)

    def test_unsupported_architecture_and_root_without_user(self):
        self.control["architecture"] = "x86_64"
        self.save()
        before = self.tree_hash()
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual(self.tree_hash(), before)
        self.control.update(architecture="aarch64", uid=0)
        self.save()
        result = self.invoke("--source", str(self.source))
        self.assertIn("without --service-user", result.stderr)

    def test_root_legacy_cron_blocks_install_but_commented_entry_does_not(self):
        entry = "@reboot python3 " + APP + "/RPi-TMon-MQTT.py"
        self.control["crontabs"] = {"root": entry}
        self.save()
        before = self.tree_hash()
        result = self.install(answers="")
        self.assertIn("Migrate without parallel producers", result.stderr)
        self.assertEqual(self.tree_hash(), before)
        self.control["crontabs"]["root"] = "# " + entry
        self.save()
        before = self.tree_hash()
        result = self.invoke("--dry-run", "--source", str(self.source),
                             "--service-user", "example-user", answers="")
        self.assert_ok(result)
        self.assertEqual(self.tree_hash(), before)

    def test_broker_failures_change_nothing_and_offer_retry(self):
        for reason in ("auth", "unreachable", "timeout"):
            with self.subTest(reason=reason):
                (self.root / "broker-result").write_text(reason)
                before = self.tree_hash()
                result = self.install(answers=FIRST_ANSWERS + "no\n")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Re-enter broker settings?", result.stdout)
                self.assertIn("Broker ", result.stderr)
                self.assertEqual(self.tree_hash(), before)
                self.assertFalse(self.mutations())

    def test_newer_version_refused(self):
        self.fixture("2.4.0")
        before = self.tree_hash()
        result = self.install()
        self.assertIn("newer; use --rollback", result.stderr)
        self.assertEqual(self.tree_hash(), before)

    def test_already_installed_reconfiguration_preserves_previous_backup(self):
        self.fixture()
        self.assert_ok(self.install())
        backup = self.file(BACKUP + "/previous.tar").read_bytes()
        self.assert_ok(self.install(answers="no\n"))
        self.assert_ok(self.install(answers="yes\n" + KEEP_ANSWERS))
        self.assertEqual(self.file(BACKUP + "/previous.tar").read_bytes(), backup)

    def test_dry_run_changes_no_fake_root_files_or_service_state(self):
        for installed in (False, True):
            with self.subTest(installed=installed):
                if installed:
                    self.fixture()
                before = self.tree_hash()
                self.calls_path.unlink(missing_ok=True)
                result = self.invoke("--dry-run", "--source", str(self.source),
                                     "--service-user", "example-user", answers="")
                self.assert_ok(result)
                self.assertIn("Description=Raspberry Pi host metrics over MQTT v2.3.0", result.stdout)
                self.assertEqual(self.tree_hash(), before)
                self.assertFalse(self.mutations())
        self.assert_ok(self.install())
        before = self.tree_hash()
        self.calls_path.unlink()
        result = self.invoke("--rollback", "--dry-run", "--service-user", "example-user",
                             script=self.file(BACKUP + "/install.sh"), answers="")
        self.assert_ok(result)
        self.assertEqual(self.tree_hash(), before)
        self.assertFalse(self.mutations())

    def test_only_missing_dependencies_are_installed_with_apt(self):
        self.control["missing_packages"] = ["python3-paho-mqtt"]
        self.save()
        self.assert_ok(self.install())
        self.assertEqual([call for call in self.calls() if call[0] == "apt-get"], [
            ["apt-get", "update"],
            ["apt-get", "install", "-y", "--no-install-recommends", "python3-paho-mqtt"],
        ])

    def test_staged_tests_and_unit_errors_do_not_change_installation(self):
        self.fixture()
        (self.source / "tests/test_smoke.py").write_text("raise RuntimeError('synthetic failure')\n")
        before = self.tree_hash()
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual(self.tree_hash(), before)
        (self.source / "tests/test_smoke.py").write_text("import unittest\n")
        self.control["unit_failure"] = True
        self.save()
        before = self.tree_hash()
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual(self.tree_hash(), before)

    def test_staged_program_modules_exclude_installer_suite(self):
        self.fixture()
        extra = self.source / "tests/test_additional.py"
        extra.write_text("raise RuntimeError('another program module must be tested')\n")
        before = self.tree_hash()
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.tree_hash(), before)
        extra.unlink()
        for module in ("test_host_metrics.py", "test_monitor.py"):
            shutil.copyfile(ROOT / "tests" / module, self.source / "tests" / module)
        self.assert_ok(self.install())

    def test_target_python_requires_extraction_filters(self):
        prelude = "import sys, tarfile\nsys.version_info = (3, 11, 0)\n"
        self.wrapper(self.root / "usr/bin/python3", prelude + "del tarfile.data_filter\n")
        before = self.tree_hash()
        result = self.install()
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertIn("Python 3.12 or later is required; no changes made.", result.stderr)
        self.assertEqual(self.tree_hash(), before)
        self.assertFalse(self.mutations())
        self.wrapper(self.root / "usr/bin/python3", prelude)
        self.assert_ok(self.invoke("--dry-run", "--source", str(self.source),
                                   "--service-user", "example-user", answers=""))

    def test_first_install_requires_password_and_cancels_after_three_empty_attempts(self):
        before = self.tree_hash()
        result = self.install(answers="\n" * 6)
        self.assertEqual(result.returncode, 3)
        self.assertEqual(result.stdout.count("Broker password ["), 3)
        self.assertEqual(self.tree_hash(), before)
        self.assertFalse(self.mutations())
        answers = ["", "", "", "", "", FIRST_PASSWORD, "", "", "", "", "", "", "yes"]
        result = self.install(answers="\n".join(answers) + "\n")
        self.assert_ok(result)
        self.assertEqual(result.stdout.count("Broker password ["), 3)
        self.assertEqual(json.loads(self.file(CONFIG).read_text())["password"], FIRST_PASSWORD)

    def test_interrupts_during_upgrade_recover_previous_version(self):
        cases = [(number, "2.3.0") for number in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM)]
        cases.append((signal.SIGHUP, "2.2.0"))
        for number, interrupted_version in cases:
            with self.subTest(signal=number.name, version=interrupted_version):
                if self.file(APP).exists():
                    shutil.rmtree(self.file(APP))
                    shutil.rmtree(self.file(CONFIG).parent)
                expected = self.fixture(venv=True)
                self.control["signal_on_start"] = {
                    "version": interrupted_version, "number": int(number),
                }
                self.control["fail_start_versions"] = ["2.3.0"] if interrupted_version == "2.2.0" else []
                self.save()
                result = self.install()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(number.name, result.stderr)
                self.assertIn("Automatic rollback succeeded", result.stderr)
                self.assertIn('__version__ = "2.2.0"', self.file(APP + "/RPi-TMon-MQTT.py").read_text())
                self.assertTrue(json.loads((self.root / "state.json").read_text())["active"])
                self.assertEqual(json.loads(self.file(CONFIG).read_text()), expected)
                self.assertFalse(list(self.file(APP).parent.glob("RPi-TMon-MQTT.old-*")))

    def test_interrupts_during_reconfiguration_and_manual_restore_recover(self):
        self.fixture()
        self.assert_ok(self.install())
        self.control["signal_on_start"] = {"version": "2.3.0", "number": int(signal.SIGHUP)}
        self.save()
        result = self.install(answers="yes\n" + KEEP_ANSWERS)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SIGHUP", result.stderr)
        self.assertIn("previous configuration restored", result.stderr)
        self.assertTrue(json.loads((self.root / "state.json").read_text())["active"])
        self.control["signal_on_start"] = {"version": "2.2.0", "number": int(signal.SIGINT)}
        self.save()
        result = self.rollback()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SIGINT", result.stderr)
        self.assertIn("current-version recovery succeeded", result.stderr)
        self.assertIn('__version__ = "2.3.0"', self.file(APP + "/RPi-TMon-MQTT.py").read_text())
        self.assertTrue(json.loads((self.root / "state.json").read_text())["active"])

    def test_terminal_output_failures_during_upgrade_recover(self):
        for error, stream in ((errno.EIO, "stdout"), (errno.EPIPE, "stderr")):
            with self.subTest(errno=error, stream=stream):
                if self.file(APP).exists():
                    shutil.rmtree(self.file(APP))
                    shutil.rmtree(self.file(CONFIG).parent)
                self.file("/output-lost").unlink(missing_ok=True)
                self.fixture(venv=True)
                self.control["drop_output_on_start"] = "2.3.0"
                self.save()
                prelude = f'''
import os, sys
from pathlib import Path
if sys.argv[1] == "/dev/fd/3":
    class DroppedOutput:
        def __init__(self, stream):
            self.stream = stream
        def __getattr__(self, name):
            return getattr(self.stream, name)
        def write(self, text):
            if Path(os.environ["RPI_TMON_TEST_ROOT"], "output-lost").exists():
                raise OSError({error}, "synthetic terminal loss")
            return self.stream.write(text)
        def flush(self):
            if Path(os.environ["RPI_TMON_TEST_ROOT"], "output-lost").exists():
                raise OSError({error}, "synthetic terminal loss")
            self.stream.flush()
    sys.{stream} = DroppedOutput(sys.{stream})
'''
                self.wrapper(self.root / "usr/bin/python3", prelude)
                result = self.install()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Terminal output lost", result.stdout + result.stderr)
                self.assertIn("previous state recovered", result.stdout + result.stderr)
                self.assertIn('__version__ = "2.2.0"', self.file(APP + "/RPi-TMon-MQTT.py").read_text())
                self.assertTrue(json.loads((self.root / "state.json").read_text())["active"])

    def test_double_failure_recovers_new_release_with_truthful_state(self):
        self.fixture(venv=True)
        self.control["fail_start_counts"] = {"2.3.0": 1, "2.2.0": 1}
        self.save()
        result = self.install()
        self.assertEqual(result.returncode, 6)
        self.assertIn("Automatic rollback failed", result.stderr)
        self.assertIn("current-version recovery succeeded", result.stderr)
        self.assertIn("Installed: v2.3.0 at " + APP, result.stderr)
        self.assertIn("service: inactive, enabled", result.stderr)
        self.assertIn('__version__ = "2.3.0"', self.file(APP + "/RPi-TMon-MQTT.py").read_text())
        self.assertFalse(json.loads((self.root / "state.json").read_text())["active"])
        moved = list(self.file(APP).parent.glob("RPi-TMon-MQTT.old-*"))
        self.assertEqual(len(moved), 1)
        self.assertIn(str(moved[0]), result.stderr)
        self.assertIn('__version__ = "2.2.0"', (moved[0] / "RPi-TMon-MQTT.py").read_text())
        self.assertTrue(self.file(BACKUP + "/previous.tar").is_file())

    def test_failure_after_swap_automatically_restores_previous_version(self):
        expected = self.fixture(venv=True)
        self.control["fail_start_versions"] = ["2.3.0"]
        self.save()
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Installation failed:", result.stderr)
        self.assertIn("Automatic rollback succeeded", result.stderr)
        self.assertIn('__version__ = "2.2.0"', self.file(APP + "/RPi-TMon-MQTT.py").read_text())
        self.assertTrue(self.file(APP + "/.venv/previous-environment").exists())
        self.assertEqual(json.loads(self.file(CONFIG).read_text()), expected)

    def test_delayed_offline_rollback_restores_each_version_and_environment(self):
        for version in ("2.0.0", "2.2.0"):
            with self.subTest(version=version):
                if self.file(APP).exists():
                    shutil.rmtree(self.file(APP))
                    shutil.rmtree(self.file(CONFIG).parent)
                expected = self.fixture(version, venv=version == "2.2.0")
                self.assert_ok(self.install())
                backup = self.file(BACKUP + "/previous.tar").read_bytes()
                saved_installer = self.file(BACKUP + "/install.sh").read_bytes()
                self.file(APP + "/noticed-later").write_text("delayed rollback")
                self.assert_ok(self.rollback())
                self.assertEqual(json.loads(self.file(CONFIG).read_text()), expected)
                self.assertEqual(self.file(BACKUP + "/previous.tar").read_bytes(), backup)
                self.assertEqual(self.file(BACKUP + "/install.sh").read_bytes(), saved_installer)
                self.assertFalse(self.file(APP + "/noticed-later").exists())
                self.assertEqual(self.file(APP + "/.venv/previous-environment").exists(),
                                 version == "2.2.0")
                self.assertFalse(any(call[0] == "curl" for call in self.calls()))

    def test_rollback_cancelled_missing_corrupt_and_already_at_target(self):
        result = self.invoke("--rollback", "--service-user", "example-user")
        self.assertIn("nothing to roll back", result.stderr)
        self.fixture()
        self.assert_ok(self.install())
        before = self.tree_hash()
        result = self.rollback(answers="cancel\n")
        self.assertEqual(result.returncode, 3)
        self.assertEqual(self.tree_hash(), before)
        self.assert_ok(self.rollback())
        before = self.tree_hash()
        result = self.rollback(answers="")
        self.assert_ok(result)
        self.assertIn("already equals", result.stdout)
        self.assertEqual(self.tree_hash(), before)
        self.file(BACKUP + "/previous.tar").write_bytes(b"not an archive")
        before = self.tree_hash()
        result = self.rollback()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.tree_hash(), before)

    def test_failed_rollback_recovers_current_version_and_keeps_backup(self):
        self.fixture(venv=True)
        self.assert_ok(self.install())
        self.file(APP + "/current-marker").write_text("current application")
        backup = self.file(BACKUP + "/previous.tar").read_bytes()
        self.control["fail_start_versions"] = ["2.2.0"]
        self.save()
        result = self.rollback()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Restore failed:", result.stderr)
        self.assertIn("current-version recovery succeeded", result.stderr)
        self.assertIn('__version__ = "2.3.0"', self.file(APP + "/RPi-TMon-MQTT.py").read_text())
        self.assertTrue(self.file(APP + "/current-marker").exists())
        self.assertEqual(self.file(BACKUP + "/previous.tar").read_bytes(), backup)

    def test_first_install_failure_preserves_preexisting_config(self):
        self.file(CONFIG).parent.mkdir(parents=True)
        existing = json.loads((ROOT / "config.example.json").read_text())
        existing.update(username="example-user", password="change-me", server="mqtt.example.invalid")
        self.file(CONFIG).write_text(json.dumps(existing))
        before = self.file(CONFIG).read_bytes()
        self.control["fail_start_versions"] = ["2.3.0"]
        self.save()
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("First installation cleaned up", result.stderr)
        self.assertEqual(self.file(CONFIG).read_bytes(), before)
        self.assertEqual(stat.S_IMODE(self.file(CONFIG).parent.stat().st_mode), 0o755)
        self.assertFalse(self.file(APP).exists())
        self.assertFalse(self.file(UNIT).exists())

    def test_secret_is_not_in_output_calls_or_interpreter_arguments(self):
        marker = "change-me-sentinel-for-secret-safety"
        answers = ["", "", "", marker, "", "", "", "", "", "", "yes"]
        result = self.install(answers="\n".join(answers) + "\n")
        self.assert_ok(result)
        for text in (result.stdout, result.stderr, self.calls_path.read_text(),
                     self.argv_path.read_text()):
            self.assertNotIn(marker, text)
        self.assertEqual(json.loads(self.file(CONFIG).read_text())["password"], marker)

    def test_source_archive_and_version_rejection(self):
        archive = self.base / "release.tar.gz"
        with tarfile.open(archive, "w:gz") as output:
            output.add(self.source, arcname="release")
        self.assert_ok(self.invoke("--source", str(archive), "--service-user", "example-user"))
        script = self.source / "RPi-TMon-MQTT.py"
        script.write_text(script.read_text().replace("2.3.0", "2.2.0"))
        shutil.rmtree(self.file(APP))
        self.file(UNIT).unlink()
        self.state.update(active=False, enabled=False)
        self.save()
        before = self.tree_hash()
        result = self.install()
        self.assertIn("Source __version__", result.stderr)
        self.assertEqual(self.tree_hash(), before)

    def test_default_download_is_pinned_to_installer_release(self):
        archive = self.base / "release.tar.gz"
        with tarfile.open(archive, "w:gz") as output:
            output.add(self.source, arcname="release")
        self.control["curl_archive"] = str(archive)
        self.save()
        self.assert_ok(self.invoke("--service-user", "example-user"))
        self.assertEqual(sum(call[0] == "curl" for call in self.calls()), 1)

    def test_unsafe_recovery_paths_rejected_before_service_changes(self):
        self.fixture()
        self.assert_ok(self.install())
        archive = self.file(BACKUP + "/previous.tar")
        original = archive.read_bytes()
        for name in ("/absolute-escape", "../parent-escape"):
            with self.subTest(name=name):
                archive.write_bytes(original)
                with tarfile.open(archive, "a") as output:
                    entry = tarfile.TarInfo(name)
                    entry.size = 3
                    output.addfile(entry, io.BytesIO(b"bad"))
                before = self.tree_hash()
                self.calls_path.unlink()
                result = self.rollback()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Unsafe archive entry", result.stderr)
                self.assertEqual(self.tree_hash(), before)
                self.assertFalse(any(call[0] == "systemctl" and call[1] not in (
                    "show", "is-active", "is-enabled") for call in self.calls()))

    def test_installer_version_matches_program_and_help_documents_exits(self):
        installer = (ROOT / "install.sh").read_text()
        program = (ROOT / "RPi-TMon-MQTT.py").read_text()
        self.assertEqual(re.search(r'^INSTALLER_VERSION="([^"]+)"', installer, re.M)[1],
                         re.search(r'^__version__ = "([^"]+)"', program, re.M)[1])
        result = self.invoke("--help")
        self.assert_ok(result)
        self.assertIn("--rollback [--dry-run]", result.stdout)
        self.assertIn("Exit codes:", result.stdout)
