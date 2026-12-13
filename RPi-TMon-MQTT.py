#Raspberry-Pi Temperature Monitoring which publishes data to MQTT-Brocker (RPi-TMon-MQTT) - v2.3.0.
#Copyright (C) 2020 Alessio Rossini <alessior@live.com>
#Original source code available at https://github.com/AxReds/RPi-TMon-MQTT

#
#This program is free software; you can redistribute it and/or modify it under
#the terms of the GNU General Public License as published by the Free Software Foundation;
#either version 3 of the License, or any later version.
#
#This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY;
#without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
#See the GNU General Public License for more details
#https://opensource.org/
#
#You should have received a copy of the GNU General Public License along with this program; 
#if not, write to the Free Software Foundation, Inc., 59 Temple Place, Suite 330, Boston, MA 02111-1307 USA
#
#
#

import argparse
import errno
import fcntl
import json
import logging
import math
import os
import platform
import shlex
import signal
import socket
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import paho.mqtt as paho_mqtt
import paho.mqtt.client as mqtt

from host_metrics import HostMetricsCollector


__version__ = "2.3.0"

LOG = logging.getLogger(__name__)
CPU_TEMP_SENSOR_FILE = "/sys/class/thermal/thermal_zone0/temp"
DEFAULT_LOCK_FILE = "/run/lock/rpi-tmon-mqtt.lock"
EXIT_INSTANCE_RUNNING = 75


class InstanceAlreadyRunning(RuntimeError):
    pass


def acquire_instance_lock(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        os.close(descriptor)
        if error.errno in (errno.EACCES, errno.EAGAIN):
            raise InstanceAlreadyRunning from error
        raise
    return descriptor


def other_producers():
    excluded_pids = {os.getpid()}
    parent_pid = os.getppid()
    while parent_pid and parent_pid not in excluded_pids:
        excluded_pids.add(parent_pid)
        try:
            status = (Path("/proc") / str(parent_pid) / "status").read_text()
        except (PermissionError, FileNotFoundError, ProcessLookupError):
            break
        except OSError as error:
            LOG.warning("Single-instance guard: cannot inspect ancestor PID %s (%s)",
                        parent_pid, error)
            break
        for line in status.splitlines():
            if line.startswith("PPid:"):
                parent_pid = int(line.split()[1])
                break
        else:
            LOG.warning("Single-instance guard: missing parent for ancestor PID %s", parent_pid)
            break

    processes = []
    for entry in Path("/proc").glob("[0-9]*"):
        if not entry.name.isdecimal() or int(entry.name) in excluded_pids:
            continue
        try:
            arguments = [os.fsdecode(arg) for arg in
                         (entry / "cmdline").read_bytes().split(b"\0") if arg]
        except (PermissionError, FileNotFoundError, ProcessLookupError):
            continue
        except OSError as error:
            LOG.warning("Single-instance guard: cannot inspect PID %s (%s)", entry.name, error)
            continue
        if (arguments and Path(arguments[0]).name.startswith("python")
                and any(Path(arg).name == "RPi-TMon-MQTT.py" for arg in arguments[1:])):
            processes.append((int(entry.name), shlex.join(arguments)))
    return processes


@dataclass(frozen=True)
class Settings:
    username: str
    password: str
    server: str
    port: int
    timeout: int
    topic: str
    host_id: str
    sample_interval_seconds: float
    mqtt_connect_timeout_seconds: float
    mqtt_reconnect_min_seconds: int
    mqtt_reconnect_max_seconds: int
    mqtt_max_pending_messages: int
    mqtt_shutdown_timeout_seconds: float
    log_level: str

    @classmethod
    def from_mapping(cls, data):
        if not isinstance(data, dict):
            raise ValueError("configuration must be a JSON object")
        defaults = {
            "sample_interval_seconds": 2,
            "mqtt_connect_timeout_seconds": 5,
            "mqtt_reconnect_min_seconds": 1,
            "mqtt_reconnect_max_seconds": 60,
            "mqtt_max_pending_messages": 4,
            "mqtt_shutdown_timeout_seconds": 2,
            "log_level": "INFO",
        }
        required = {"username", "password", "server", "port", "timeout", "topic", "host_id"}
        if set(data) - (required | set(defaults)):
            raise ValueError("configuration contains unsupported fields")
        values = {**defaults, **data}
        for key in ("username", "password", "server", "topic", "host_id", "log_level"):
            if not isinstance(values.get(key), str):
                raise ValueError(key + " must be a string")
        if not values["server"].strip() or "\0" in values["server"]:
            raise ValueError("server must be a nonempty broker address")
        try:
            topic_length = len(values["topic"].encode("utf-8"))
            host_length = len(values["host_id"].encode("utf-8"))
        except UnicodeError:
            raise ValueError("topic and host_id must be valid UTF-8") from None
        if not 1 <= topic_length <= 65535 or any(
                char in values["topic"] for char in ("+", "#", "\0")):
            raise ValueError("topic must be a nonempty MQTT publication topic")
        if not 1 <= host_length <= 255 or any(
                char.isspace() or ord(char) < 32 or ord(char) == 127
                for char in values["host_id"]):
            raise ValueError("host_id must be 1..255 UTF-8 bytes without whitespace/control characters")
        for key, minimum, maximum in (
            ("port", 1, 65535), ("timeout", 0, 65535),
            ("mqtt_reconnect_min_seconds", 1, 3600),
            ("mqtt_reconnect_max_seconds", 1, 3600),
            ("mqtt_max_pending_messages", 1, 1024),
        ):
            if type(values.get(key)) is not int or not minimum <= values[key] <= maximum:
                raise ValueError(f"{key} must be an integer from {minimum} to {maximum}")
        for key, minimum, maximum in (
            ("sample_interval_seconds", 0.1, 3600),
            ("mqtt_connect_timeout_seconds", 0.1, 120),
            ("mqtt_shutdown_timeout_seconds", 0.1, 30),
        ):
            value = values[key]
            if (type(value) not in (int, float) or not minimum <= value <= maximum
                    or not math.isfinite(value)):
                raise ValueError(f"{key} must be finite and between {minimum} and {maximum}")
            values[key] = float(value)
        if values["mqtt_reconnect_min_seconds"] > values["mqtt_reconnect_max_seconds"]:
            raise ValueError("MQTT reconnect minimum must not exceed maximum")
        if values["log_level"] not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
            raise ValueError("log_level must be DEBUG, INFO, WARNING, ERROR or CRITICAL")
        return cls(**values)


def resolve_config_path(config_argument=None, script_path=None):
    script_directory = Path(script_path or __file__).resolve().parent
    requested = Path(config_argument) if config_argument is not None else Path("config.json")
    return requested if requested.is_absolute() else script_directory / requested


def load_settings(config_argument=None, script_path=None):
    try:
        path = resolve_config_path(config_argument, script_path)
        with path.open(encoding="utf-8") as config:
            data = json.load(config)
    except (OSError, ValueError):
        raise ValueError("configuration file is missing, unreadable or invalid JSON") from None
    return Settings.from_mapping(data)


def CPUTempF():
    content = Path(CPU_TEMP_SENSOR_FILE).read_text()
    return float(content.strip()) / 1000


class MqttPublisher:
    """Bound even QoS 0 packets, which Paho's QoS > 0 queue limit does not cover."""

    def __init__(self, client, settings):
        self.client = client
        self.settings = settings
        self._lock = threading.Lock()
        self._connected = False
        self._stopping = False
        self._pending = []
        self._disconnected = threading.Event()
        client.username_pw_set(settings.username, settings.password)
        client.max_queued_messages_set(settings.mqtt_max_pending_messages)
        client.reconnect_delay_set(min_delay=settings.mqtt_reconnect_min_seconds,
                                   max_delay=settings.mqtt_reconnect_max_seconds)
        client.connect_timeout = settings.mqtt_connect_timeout_seconds
        client.on_connect = self.on_connect
        client.on_connect_fail = self.on_connect_fail
        client.on_disconnect = self.on_disconnect

    def on_connect(self, client, userdata, flags, reason_code, properties):
        with self._lock:
            self._connected = not reason_code.is_failure and not self._stopping
            if self._connected:
                self._disconnected.clear()
                # Paho reconnect discards its old QoS 0 outgoing packets.
                if self._pending:
                    LOG.warning("MQTT: discarding %d old in-flight samples on reconnect",
                                len(self._pending))
                self._pending.clear()
        if reason_code.is_failure:
            LOG.error("MQTT: connection refused (%s); retrying with backoff", reason_code)
        else:
            LOG.info("MQTT: connected")

    def on_connect_fail(self, client, userdata):
        with self._lock:
            self._connected = False
        LOG.warning("MQTT: connection attempt failed; retrying with backoff")

    def on_disconnect(self, client, userdata, disconnect_flags, reason_code, properties):
        with self._lock:
            self._connected = False
            self._disconnected.set()
        if not self._stopping:
            LOG.warning("MQTT: disconnected (%s); retrying with backoff", reason_code)

    def start(self):
        self._disconnected.clear()
        self.client.connect_async(
            self.settings.server, self.settings.port, self.settings.timeout
        )
        if self.client.loop_start() != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError("MQTT network loop could not start")

    def publish(self, payload):
        with self._lock:
            if not self._connected or self._stopping:
                LOG.warning("MQTT: dropping sample while disconnected/stopping")
                return False
            pending = []
            for info in self._pending:
                try:
                    if info.rc != mqtt.MQTT_ERR_SUCCESS:
                        LOG.warning("MQTT: in-flight sample lost (result %s)", info.rc)
                    elif not info.is_published():
                        pending.append(info)
                except (RuntimeError, ValueError) as error:
                    LOG.warning("MQTT: in-flight sample lost (%s)", type(error).__name__)
            self._pending = pending
            if len(self._pending) >= self.settings.mqtt_max_pending_messages:
                LOG.warning("MQTT: dropping sample; in-flight limit reached")
                return False
            try:
                info = self.client.publish(self.settings.topic, payload, qos=0, retain=False)
            except (OSError, ValueError) as error:
                LOG.error("MQTT: publish failed (%s)", type(error).__name__)
                return False
            if info.rc != mqtt.MQTT_ERR_SUCCESS:
                LOG.warning("MQTT: dropping sample (result %s)", info.rc)
                return False
            self._pending.append(info)
            return True

    def stop(self):
        with self._lock:
            self._stopping = True
            self._connected = False
            self._disconnected.clear()
        try:
            try:
                result = self.client.disconnect()
            except (OSError, ValueError) as error:
                LOG.error("MQTT: normal disconnect failed (%s)", type(error).__name__)
                graceful = False
            else:
                if result == mqtt.MQTT_ERR_SUCCESS:
                    graceful = self._disconnected.wait(
                        self.settings.mqtt_shutdown_timeout_seconds
                    )
                elif result == mqtt.MQTT_ERR_NO_CONN:
                    graceful = self.client.socket() is None
                else:
                    LOG.warning("MQTT: normal disconnect rejected (result %s)", result)
                    graceful = False
            if not graceful:
                LOG.warning("MQTT: disconnect grace expired/failed; forcing transport shutdown")
                transport = self.client.socket()
                if transport is not None:
                    # loop_stop otherwise waits for queued packets on a stalled socket.
                    try:
                        transport.shutdown(socket.SHUT_RDWR)
                    except OSError as error:
                        LOG.warning("MQTT: transport shutdown raced/failed (%s)",
                                    type(error).__name__)
        finally:
            self.client.loop_stop()
            with self._lock:
                self._pending.clear()
        LOG.info("MQTT: stopped; pending samples are not replayed")


def next_deadline(deadline, interval, now):
    return deadline + (math.floor((now - deadline) / interval) + 1) * interval


class Monitor:
    def __init__(self, publisher, collector, settings, monotonic=time.monotonic):
        self.publisher = publisher
        self.collector = collector
        self.settings = settings
        self.monotonic = monotonic

    def run(self, stop_event):
        due = self.monotonic()
        try:
            if stop_event.is_set():
                return
            self.publisher.start()
            while not stop_event.is_set():
                if self.monotonic() >= due:
                    sample = self.collector.collect()
                    if sample is not None and not stop_event.is_set():
                        self.publisher.publish(
                            json.dumps(sample, allow_nan=False, separators=(",", ":")),
                        )
                    due = next_deadline(due, self.settings.sample_interval_seconds,
                                        self.monotonic())
                stop_event.wait(max(0.0, due - self.monotonic()))
        finally:
            self.publisher.stop()


def install_signal_handlers(stop_event):
    def request_stop(signum, frame):
        stop_event.set()

    return {
        signum: signal.signal(signum, request_stop)
        for signum in (signal.SIGINT, signal.SIGTERM)
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Publish Raspberry Pi host metrics as MQTT JSON.")
    parser.add_argument("--version", action="version", version=f"RPi-TMon-MQTT {__version__}")
    parser.add_argument("--config", help="Absolute path, or path relative to the script directory")
    parser.add_argument("--lock-file", default=DEFAULT_LOCK_FILE,
                        help="Single-instance lock path (default: %(default)s)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    LOG.info("RPi-TMon-MQTT v%s starting (Python %s, paho-mqtt %s, config %s)",
             __version__, platform.python_version(), paho_mqtt.__version__,
             resolve_config_path(args.config).resolve())
    try:
        settings = load_settings(args.config)
    except ValueError as error:
        LOG.error("Configuration: %s", error)
        return 1
    logging.getLogger().setLevel(settings.log_level)
    try:
        lock_descriptor = acquire_instance_lock(args.lock_file)
    except InstanceAlreadyRunning:
        processes = other_producers()
        LOG.error("another RPi-TMon-MQTT v2 instance is already running (lock %s held); "
                  "other producer PIDs: %s", args.lock_file,
                  ", ".join(str(pid) for pid, _ in processes) or "unavailable")
        return EXIT_INSTANCE_RUNNING
    except OSError as error:
        LOG.error("Single-instance guard: cannot open/acquire lock %s: %s",
                  args.lock_file, error)
        return 1
    try:
        for pid, command in other_producers():
            LOG.warning("Single-instance guard: another producer found, PID %d: %s; "
                        "startup allowed (legacy producers may not use a lock)", pid, command)
        return run_monitor(settings)
    finally:
        os.close(lock_descriptor)


def run_monitor(settings):
    if os.uname()[4] != "aarch64":
        LOG.error("Collection: Raspberry Pi aarch64 host required")
        return 1
    stop_event = threading.Event()
    previous_handlers = install_signal_handlers(stop_event)
    try:
        publisher = MqttPublisher(
            mqtt.Client(mqtt.CallbackAPIVersion.VERSION2), settings
        )
        collector = HostMetricsCollector(settings.host_id, CPUTempF)
        Monitor(publisher, collector, settings).run(stop_event)
    except (OSError, RuntimeError, ValueError) as error:
        LOG.error("MQTT: monitor stopped (%s)", type(error).__name__)
        return 1
    finally:
        for signum, previous in previous_handlers.items():
            signal.signal(signum, previous)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
