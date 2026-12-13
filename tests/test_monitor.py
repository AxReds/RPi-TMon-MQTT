import importlib.util
import io
import json
import os
import select
import signal
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from host_metrics import HostMetricsCollector
from test_host_metrics import INSTANT, MEMORY, stat


SPEC = importlib.util.spec_from_file_location(
    "monitor", Path(__file__).resolve().parents[1] / "RPi-TMon-MQTT.py"
)
monitor = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = monitor
SPEC.loader.exec_module(monitor)

CONFIG = {
    "username": "TEST_USERNAME", "password": "TEST_PASSWORD",
    "server": "broker.invalid", "port": 1883, "timeout": 60,
    "topic": "test-host/host-metrics/v1", "host_id": "test-host",
}
SAMPLE = {
    "schema_version": 1, "host": "test-host",
    "sampled_at": "2026-12-12T02:00:00.123Z",
    "cpu_temp_c": 47.2, "cpu_busy_pct": 70.0, "cpu_iowait_pct": 10.0,
    "ram_total_bytes": 1024000, "ram_available_bytes": 256000,
    "ram_used_bytes": 768000, "ram_used_pct": 75.0,
}


class FakeInfo:
    def __init__(self, rc=0, published=False):
        self.rc = rc
        self.published = published

    def is_published(self):
        if self.rc != 0:
            raise RuntimeError("synthetic lost message")
        return self.published


class FakeClient:
    def __init__(self, clock=None, blocked=False):
        self.clock = clock or SimpleNamespace(now=0)
        self.blocked = blocked
        self.messages = []
        self.infos = []
        self.result = 0
        self.start_result = 0
        self.disconnect = Mock(side_effect=self.normal_disconnect)
        self.loop_stop = Mock()
        self.socket = Mock(return_value=None)
        self.username_pw_set = Mock()
        self.max_queued_messages_set = Mock()
        self.reconnect_delay_set = Mock()
        self.connect_async = Mock()

    def reconnect(self, failed=False):
        self.on_connect(self, None, {}, SimpleNamespace(is_failure=failed), None)

    def loop_start(self):
        if self.start_result == 0:
            self.reconnect()
        return self.start_result

    def publish(self, topic, payload, qos, retain):
        self.messages.append((self.clock.now, topic, payload, qos, retain))
        info = FakeInfo(self.result, not self.blocked)
        self.infos.append(info)
        return info

    def lose_connection(self):
        self.on_disconnect(self, None, {}, "synthetic disconnect", None)

    def normal_disconnect(self):
        self.on_disconnect(self, None, {}, "normal", None)
        return 0


class FakeClock:
    def __init__(self, duration, events=None):
        self.now = 0.0
        self.duration = duration
        self.stopped = False
        self.events = dict(events or {})

    def monotonic(self):
        return self.now

    def is_set(self):
        return self.stopped

    def set(self):
        self.stopped = True

    def wait(self, delay):
        target = min(self.now + delay, self.duration)
        if self.events:
            target = min(target, min(self.events))
        self.now = target
        if target in self.events:
            self.events.pop(target)()
        if self.now >= self.duration:
            self.set()
        return self.stopped


class VersionTests(unittest.TestCase):
    def test_systemd_description_matches_version_constant(self):
        template = (Path(monitor.__file__).parent / "integrations" / "systemd" /
                    "rpi-tmon-mqtt.service")
        descriptions = [line for line in template.read_text().splitlines()
                        if line.startswith("Description=")]
        self.assertEqual(descriptions, [
            f"Description=Raspberry Pi host metrics over MQTT v{monitor.__version__}"
        ])

    def test_header_and_readme_title_match_version_constant(self):
        script = Path(monitor.__file__)
        self.assertTrue(script.read_text().splitlines()[0].endswith(
            f" - v{monitor.__version__}."
        ))
        self.assertEqual((script.parent / "README.md").read_text().splitlines()[0],
                         f"# RPi-TMon-MQTT v{monitor.__version__}")

    def test_version_exits_before_architecture_configuration_lock_or_mqtt(self):
        with patch.object(monitor.os, "uname") as architecture, \
                patch.object(monitor, "load_settings") as load, \
                patch.object(monitor, "acquire_instance_lock") as acquire, \
                patch.object(monitor.mqtt, "Client") as client, \
                patch.object(monitor.logging, "basicConfig") as logging_setup, \
                redirect_stdout(io.StringIO()) as output, \
                self.assertRaises(SystemExit) as caught:
            monitor.main(["--version"])
        self.assertEqual(caught.exception.code, 0)
        self.assertEqual(output.getvalue(), f"RPi-TMon-MQTT {monitor.__version__}\n")
        for operation in (architecture, load, acquire, client, logging_setup):
            operation.assert_not_called()
        result = subprocess.run(
            [sys.executable, monitor.__file__, "--version"],
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, output.getvalue())
        self.assertEqual(result.stderr, "")

    def test_startup_line_precedes_configuration_validation_without_exposing_values(self):
        arguments = [None, "private/settings.json", "/PRIVATE/settings.json"]
        for argument in arguments:
            with self.subTest(config=argument), \
                    patch.object(monitor.platform, "python_version", return_value="3.13.11"), \
                    patch.object(monitor.paho_mqtt, "__version__", "2.1.test"), \
                    patch.object(monitor, "acquire_instance_lock") as acquire, \
                    self.assertLogs("monitor", level="INFO") as logs:
                def invalid_config(config):
                    self.assertEqual(len(logs.records), 1)
                    raise ValueError("configuration contains unsupported fields")

                with patch.object(monitor, "load_settings", side_effect=invalid_config):
                    result = monitor.main([] if argument is None else ["--config", argument])
            self.assertEqual(result, 1)
            self.assertEqual(len(logs.records), 2)
            self.assertEqual(logs.records[0].levelname, "INFO")
            self.assertEqual(
                logs.records[0].getMessage(),
                f"RPi-TMon-MQTT v{monitor.__version__} starting "
                f"(Python 3.13.11, paho-mqtt 2.1.test, "
                f"config {monitor.resolve_config_path(argument).resolve()})",
            )
            for value in (CONFIG["username"], CONFIG["password"], CONFIG["server"]):
                self.assertNotIn(value, "\n".join(logs.output))
            acquire.assert_not_called()


class SettingsTests(unittest.TestCase):
    def test_defaults_custom_operational_parameters_and_zero_keepalive(self):
        settings = monitor.Settings.from_mapping({**CONFIG, "timeout": 0})
        self.assertEqual(settings.timeout, 0)
        self.assertEqual(settings.sample_interval_seconds, 2)
        custom = {
            **CONFIG, "sample_interval_seconds": 3.5, "mqtt_connect_timeout_seconds": 7,
            "mqtt_reconnect_min_seconds": 2, "mqtt_reconnect_max_seconds": 12,
            "mqtt_max_pending_messages": 2, "mqtt_shutdown_timeout_seconds": 0.5,
            "log_level": "DEBUG",
        }
        settings = monitor.Settings.from_mapping(custom)
        for key in custom:
            self.assertEqual(getattr(settings, key), custom[key])
        self.assertNotEqual(settings.server, settings.host_id)

    def test_invalid_types_limits_backoff_and_obsolete_options(self):
        for key in ("sample_interval_seconds", "mqtt_connect_timeout_seconds",
                    "mqtt_shutdown_timeout_seconds"):
            for value in (None, True, 0, -1, "2", float("inf"), float("nan"), 10**1000):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    monitor.Settings.from_mapping({**CONFIG, key: value})
        for change in (
            {"port": 0}, {"port": 65536}, {"port": "1883"}, {"timeout": -1},
            {"timeout": 65536}, {"timeout": True}, {"server": ""}, {"topic": "bad/#"},
            {"username": None}, {"host_id": ""}, {"host_id": "bad host"},
            {"host_id": "x" * 256}, {"log_level": "NO_LEVEL"},
            {"mqtt_reconnect_min_seconds": 2, "mqtt_reconnect_max_seconds": 1},
            {"mqtt_reconnect_min_seconds": 0}, {"mqtt_reconnect_max_seconds": 3601},
            {"mqtt_reconnect_min_seconds": 1.5}, {"mqtt_max_pending_messages": 0},
            {"mqtt_max_pending_messages": 1025}, {"mqtt_max_pending_messages": True},
            {"sample_interval_seconds": 3601}, {"mqtt_connect_timeout_seconds": 121},
            {"mqtt_shutdown_timeout_seconds": 31}, {"host_metrics_interval_seconds": 10},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                monitor.Settings.from_mapping({**CONFIG, **change})

    def test_configuration_paths_ignore_current_working_directory(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            root = Path(directory).resolve()
            app = root / "app"
            other = root / "other"
            app.mkdir()
            other.mkdir()
            script = app / "monitor.py"
            for name in ("config.json", "custom.json"):
                (app / name).write_text(json.dumps(CONFIG))
            original = Path.cwd()
            try:
                os.chdir(other)
                for argument in (None, "custom.json", str(app / "custom.json")):
                    settings = monitor.load_settings(argument, script)
                    self.assertEqual(settings.host_id, CONFIG["host_id"])
                self.assertEqual(monitor.resolve_config_path(None, script), app / "config.json")
                self.assertEqual(monitor.resolve_config_path("../app/custom.json", script),
                                 app / "../app/custom.json")
                self.assertFalse((other / "config.json").exists())
            finally:
                os.chdir(original)

    def test_missing_unreadable_or_invalid_config_errors_never_expose_values(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            script = Path(directory).resolve() / "monitor.py"
            path = script.with_name("config.json")
            with self.assertRaisesRegex(ValueError, "missing, unreadable or invalid"):
                monitor.load_settings(None, script)
            self.assertFalse(path.exists())
            marker = "synthetic-private-value"
            for text in (marker + " broken JSON",
                         json.dumps({**CONFIG, "log_level": marker}),
                         json.dumps({**CONFIG, marker: "unexpected key"})):
                path.write_text(text)
                with self.assertRaises(ValueError) as caught:
                    monitor.load_settings(None, script)
                self.assertNotIn(marker, str(caught.exception))
            with patch.object(Path, "open", side_effect=PermissionError(marker)):
                with self.assertRaises(ValueError) as caught:
                    monitor.load_settings(None, script)
            self.assertNotIn(marker, str(caught.exception))


class SingleInstanceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(self.directory.cleanup)
        self.lock_path = Path(self.directory.name).resolve() / "producer.lock"
        self.config_path = self.lock_path.with_name("settings.json")
        self.config_path.write_text(json.dumps(CONFIG))
        self.arguments = ["--config", str(self.config_path), "--lock-file", str(self.lock_path)]

    def test_second_instance_exits_before_mqtt_creation_or_connection(self):
        descriptor = monitor.acquire_instance_lock(self.lock_path)
        try:
            with patch.object(monitor.mqtt, "Client") as client, \
                    patch.object(monitor, "other_producers", return_value=[(4321, "python script")]), \
                    self.assertLogs("monitor", level="INFO") as logs:
                result = monitor.main(self.arguments)
            self.assertEqual(result, monitor.EXIT_INSTANCE_RUNNING)
            client.assert_not_called()
            client.return_value.connect_async.assert_not_called()
            client.return_value.publish.assert_not_called()
            self.assertEqual(len(logs.records), 2)
            self.assertIn(f"RPi-TMon-MQTT v{monitor.__version__} starting ",
                          logs.records[0].getMessage())
            self.assertEqual(logs.records[0].levelname, "INFO")
            self.assertEqual(logs.records[1].levelname, "ERROR")
            self.assertIn("another RPi-TMon-MQTT v2 instance is already running", logs.output[1])
            self.assertIn(str(self.lock_path), logs.output[1])
            self.assertIn("4321", logs.output[1])
        finally:
            os.close(descriptor)

    def test_read_only_nontruncating_lock_releases_on_descriptor_close(self):
        self.lock_path.write_text("preserve existing contents")
        descriptor = monitor.acquire_instance_lock(self.lock_path)
        try:
            flags = monitor.fcntl.fcntl(descriptor, monitor.fcntl.F_GETFL)
            self.assertEqual(flags & os.O_ACCMODE, os.O_RDONLY)
            self.assertFalse(os.get_inheritable(descriptor))
            self.assertEqual(self.lock_path.read_text(), "preserve existing contents")
            with self.assertRaises(monitor.InstanceAlreadyRunning):
                monitor.acquire_instance_lock(self.lock_path)
        finally:
            os.close(descriptor)
        descriptor = monitor.acquire_instance_lock(self.lock_path)
        os.close(descriptor)

    def test_kernel_releases_lock_after_sigkill_without_deleting_file(self):
        script = str(Path(monitor.__file__).resolve())
        code = (
            "import runpy, sys; "
            "module = runpy.run_path(sys.argv[1]); "
            "fd = module['acquire_instance_lock'](sys.argv[2]); "
            "print('locked', flush=True); sys.stdin.readline()"
        )
        with subprocess.Popen(
            [sys.executable, "-c", code, script, str(self.lock_path)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) as process:
            try:
                ready, _, _ = select.select([process.stdout], [], [], 5)
                self.assertTrue(ready, "lock helper did not become ready")
                self.assertEqual(process.stdout.readline().strip(), "locked")
                with self.assertRaises(monitor.InstanceAlreadyRunning):
                    monitor.acquire_instance_lock(self.lock_path)
                process.kill()
                self.assertEqual(process.wait(timeout=5), -signal.SIGKILL)
                self.assertTrue(self.lock_path.exists())
                descriptor = monitor.acquire_instance_lock(self.lock_path)
                os.close(descriptor)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)

    def test_symlink_missing_directory_and_permissions_fail_before_mqtt(self):
        target = self.lock_path.with_name("target")
        target.write_text("do not modify")
        self.lock_path.symlink_to(target)
        for path in (self.lock_path, self.lock_path.parent / "missing" / "producer.lock"):
            with self.subTest(path=path), patch.object(monitor.mqtt, "Client") as client, \
                    self.assertLogs("monitor", level="ERROR") as logs:
                result = monitor.main(["--config", str(self.config_path), "--lock-file", str(path)])
            self.assertEqual(result, 1)
            self.assertIn("cannot open/acquire lock", logs.output[0])
            self.assertIn(str(path), logs.output[0])
            client.assert_not_called()
        self.assertEqual(target.read_text(), "do not modify")
        with patch.object(monitor.os, "open", side_effect=PermissionError("synthetic denial")), \
                patch.object(monitor.mqtt, "Client") as client, \
                self.assertLogs("monitor", level="ERROR") as logs:
            self.assertEqual(monitor.main(self.arguments), 1)
        self.assertIn("synthetic denial", logs.output[0])
        client.assert_not_called()

    def test_configuration_validation_precedes_lock_acquisition(self):
        self.config_path.write_text(json.dumps({**CONFIG, "lock_file": str(self.lock_path)}))
        with patch.object(monitor, "acquire_instance_lock") as acquire, \
                patch.object(monitor.mqtt, "Client") as client, \
                self.assertLogs("monitor", level="ERROR"):
            self.assertEqual(monitor.main(self.arguments), 1)
        acquire.assert_not_called()
        client.assert_not_called()

    def test_flock_contention_and_io_errors_close_descriptor_and_stop_startup(self):
        for error_number, expected in (
            (monitor.errno.EACCES, monitor.EXIT_INSTANCE_RUNNING),
            (monitor.errno.EIO, 1),
        ):
            with self.subTest(errno=error_number), \
                    patch.object(monitor.fcntl, "flock",
                                 side_effect=OSError(error_number, "synthetic flock error")), \
                    patch.object(monitor.os, "close", wraps=os.close) as close, \
                    patch.object(monitor, "other_producers", return_value=[]), \
                    patch.object(monitor.mqtt, "Client") as client, \
                    self.assertLogs("monitor", level="ERROR") as logs:
                self.assertEqual(monitor.main(self.arguments), expected)
            close.assert_called_once()
            client.assert_not_called()
            expected_message = ("already running" if expected == monitor.EXIT_INSTANCE_RUNNING
                                else "synthetic flock error")
            self.assertIn(expected_message, logs.output[0])

    def test_legacy_process_only_warns_and_lock_remains_held_during_monitoring(self):
        own_pid = os.getpid()
        entries = [Path("/proc") / str(pid) for pid in (own_pid, 4321, 4322, 4323, 4324)]
        command = b"/usr/bin/python3\0/LEGACY/PROJECT/RPi-TMon-MQTT.py\0"
        reads = [command, PermissionError("denied"), FileNotFoundError("exited"),
                 b"sh\0-c\0echo RPi-TMon-MQTT.py\0"]
        client = FakeClient()

        def run(stop_event):
            with self.assertRaises(monitor.InstanceAlreadyRunning):
                monitor.acquire_instance_lock(self.lock_path)

        with patch.object(Path, "glob", return_value=entries), \
                patch.object(Path, "read_bytes", side_effect=reads) as read, \
                patch.object(monitor.os, "getppid", return_value=0), \
                patch.object(monitor.os, "uname", return_value=("", "", "", "", "aarch64")), \
                patch.object(monitor.mqtt, "Client", return_value=client) as create, \
                patch.object(monitor.Monitor, "run", side_effect=run), \
                self.assertLogs("monitor", level="WARNING") as logs:
            self.assertEqual(monitor.main(self.arguments), 0)
        self.assertEqual(read.call_count, 4)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("WARNING", logs.output[0])
        self.assertIn("PID 4321", logs.output[0])
        self.assertIn("/LEGACY/PROJECT/RPi-TMon-MQTT.py", logs.output[0])
        self.assertIn("startup allowed", logs.output[0])
        create.assert_called_once()
        descriptor = monitor.acquire_instance_lock(self.lock_path)
        os.close(descriptor)

    def test_only_other_python_producers_are_listed_not_wrappers_or_ancestors(self):
        script = "/PROJECT/RPi-TMon-MQTT.py"
        commands = {
            100: ["/usr/bin/python3", script],
            101: ["timeout", "10", "/usr/bin/python3", script],
            102: ["sudo", "/usr/bin/python3", script],
            103: ["bash", "-c", f"/usr/bin/python3 {script}"],
            104: ["code", script],
            105: ["grep", script],
            106: ["pgrep", "-af", script],
            107: ["/usr/bin/python3.13", "/LEGACY/RPi-TMon-MQTT.py", "--config", "/private.json"],
            108: ["/usr/bin/python", "RPi-TMon-MQTT.py"],
            109: ["/usr/bin/python3", "/OTHER/script.py", "--note=RPi-TMon-MQTT.py"],
            110: [],
            111: ["/usr/bin/python3", "-c", f"print('{script}')"],
            112: ["bash", "-c", "/usr/bin/python3", script],
            113: ["/usr/bin/RPi-TMon-MQTT.py"],
            90: ["/usr/bin/python3", script],
            80: ["/usr/bin/python3", script],
            70: ["timeout", "10", "/usr/bin/python3", script],
        }
        entries = [Path("/proc") / str(pid) for pid in commands]
        parents = {90: 80, 80: 70, 70: 1, 1: 0}
        inspected = []

        def read_status(path):
            self.assertEqual(path.name, "status")
            return f"Name:\tparent\nPPid:\t{parents[int(path.parent.name)]}\n"

        def read_command(path):
            self.assertEqual(path.name, "cmdline")
            pid = int(path.parent.name)
            inspected.append(pid)
            return b"\0".join(os.fsencode(arg) for arg in commands[pid]) + b"\0"

        with patch.object(monitor.os, "getpid", return_value=100), \
                patch.object(monitor.os, "getppid", return_value=90), \
                patch.object(Path, "glob", return_value=entries), \
                patch.object(Path, "read_text", autospec=True, side_effect=read_status), \
                patch.object(Path, "read_bytes", autospec=True, side_effect=read_command):
            producers = monitor.other_producers()
        self.assertEqual(producers, [(pid, monitor.shlex.join(commands[pid]))
                                     for pid in (107, 108)])
        self.assertTrue({100, 90, 80, 70, 1}.isdisjoint(inspected))

    def test_ancestor_exit_does_not_hide_unrelated_python_producer(self):
        entry = Path("/proc/4321")
        for error in (FileNotFoundError("exited"), PermissionError("denied")):
            with self.subTest(error=type(error).__name__), \
                    patch.object(monitor.os, "getpid", return_value=100), \
                    patch.object(monitor.os, "getppid", return_value=90), \
                    patch.object(Path, "read_text", side_effect=error), \
                    patch.object(Path, "glob", return_value=[entry, Path("/proc/90")]), \
                    patch.object(Path, "read_bytes", return_value=
                                 b"/usr/bin/python3\0/LEGACY/RPi-TMon-MQTT.py\0") as read:
                self.assertEqual(monitor.other_producers(),
                                 [(4321, "/usr/bin/python3 /LEGACY/RPi-TMon-MQTT.py")])
            read.assert_called_once()

    def test_monitor_failure_still_releases_lock(self):
        with patch.object(monitor, "other_producers", return_value=[]), \
                patch.object(monitor.os, "uname", return_value=("", "", "", "", "aarch64")), \
                patch.object(monitor.mqtt, "Client", side_effect=RuntimeError("synthetic failure")), \
                self.assertLogs("monitor", level="ERROR"):
            self.assertEqual(monitor.main(self.arguments), 1)
        descriptor = monitor.acquire_instance_lock(self.lock_path)
        os.close(descriptor)


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.settings = monitor.Settings.from_mapping({
            **CONFIG, "mqtt_max_pending_messages": 2,
            "mqtt_reconnect_min_seconds": 2, "mqtt_reconnect_max_seconds": 12,
            "mqtt_connect_timeout_seconds": 7, "mqtt_shutdown_timeout_seconds": 0.5,
        })
        self.client = FakeClient(blocked=True)
        self.publisher = monitor.MqttPublisher(self.client, self.settings)

    def test_async_connection_uses_configured_backoff_limits_and_zero_keepalive(self):
        self.client.reconnect_delay_set.assert_called_once_with(min_delay=2, max_delay=12)
        self.client.max_queued_messages_set.assert_called_once_with(2)
        self.assertEqual(self.client.connect_timeout, 7)
        settings = monitor.Settings.from_mapping({**CONFIG, "timeout": 0})
        publisher = monitor.MqttPublisher(self.client, settings)
        publisher.start()
        self.client.connect_async.assert_called_once_with(CONFIG["server"], 1883, 0)
        self.client.reconnect_delay_set.assert_called_with(min_delay=1, max_delay=60)
        self.client.max_queued_messages_set.assert_called_with(4)
        self.assertEqual(self.client.connect_timeout, settings.mqtt_connect_timeout_seconds)
        publisher.stop()

    def test_saturated_transport_bounds_only_in_flight_and_drops_without_replay(self):
        self.publisher.start()
        with self.assertLogs("monitor", level="WARNING"):
            accepted = [self.publisher.publish(str(index)) for index in range(20)]
        self.assertEqual(accepted.count(True), 2)
        self.assertEqual([message[2] for message in self.client.messages], ["0", "1"])
        self.assertTrue(all(message[1] == CONFIG["topic"] and message[3:] == (0, False)
                            for message in self.client.messages))
        self.client.infos[0].published = True
        self.assertTrue(self.publisher.publish("fresh"))
        self.assertEqual([message[2] for message in self.client.messages], ["0", "1", "fresh"])
        self.publisher.stop()

    def test_lost_in_flight_message_does_not_stop_monitor_or_consume_slot(self):
        self.publisher.start()
        self.publisher.publish("lost")
        self.client.infos[0].rc = monitor.mqtt.MQTT_ERR_CONN_LOST
        with self.assertLogs("monitor", level="WARNING") as logs:
            self.assertTrue(self.publisher.publish("fresh"))
        self.assertIn("in-flight sample lost", logs.output[0])
        self.assertEqual([message[2] for message in self.client.messages], ["lost", "fresh"])
        self.publisher.stop()

    def test_completion_race_runtime_error_is_logged_not_fatal(self):
        self.publisher.start()
        self.publisher.publish("lost")
        self.client.infos[0].is_published = Mock(side_effect=RuntimeError("lost during check"))
        with self.assertLogs("monitor", level="WARNING"):
            self.assertTrue(self.publisher.publish("fresh"))
        self.publisher.stop()

    def test_disconnected_refused_and_reconnected_samples_are_not_replayed(self):
        with self.assertLogs("monitor", level="WARNING"):
            self.assertFalse(self.publisher.publish("offline"))
            self.publisher.on_connect_fail(self.client, None)
            self.client.reconnect(failed=True)
            self.assertFalse(self.publisher.publish("refused"))
        self.publisher.start()
        self.assertTrue(self.publisher.publish("before"))
        with self.assertLogs("monitor", level="WARNING"):
            self.client.lose_connection()
            self.assertFalse(self.publisher.publish("discarded"))
            self.client.reconnect()
        self.assertTrue(self.publisher.publish("fresh"))
        self.assertEqual([message[2] for message in self.client.messages], ["before", "fresh"])
        self.publisher.stop()

    def test_rejected_or_failed_send_is_logged_without_consuming_pending_capacity(self):
        self.publisher.start()
        self.client.result = monitor.mqtt.MQTT_ERR_NO_CONN
        with self.assertLogs("monitor", level="WARNING"):
            for _ in range(10):
                self.assertFalse(self.publisher.publish("not queued"))
        self.client.result = 0
        self.assertTrue(self.publisher.publish("fresh"))
        self.client.publish = Mock(side_effect=OSError("synthetic socket failure"))
        with self.assertLogs("monitor", level="ERROR") as logs:
            self.assertFalse(self.publisher.publish("failed"))
        self.assertIn("MQTT: publish failed", logs.output[0])
        self.publisher.stop()

    def test_normal_shutdown_waits_for_callback_without_forcing_transport(self):
        self.publisher.start()
        transport = SimpleNamespace(shutdown=Mock())
        self.client.socket.return_value = transport
        with patch.object(self.publisher._disconnected, "wait", wraps=
                          self.publisher._disconnected.wait) as wait:
            self.publisher.stop()
        wait.assert_called_once_with(0.5)
        transport.shutdown.assert_not_called()
        self.client.disconnect.assert_called_once()
        self.client.loop_stop.assert_called_once()
        with self.assertLogs("monitor", level="WARNING"):
            self.assertFalse(self.publisher.publish("after stop"))

    def test_blocked_shutdown_waits_grace_then_interrupts_transport_before_join(self):
        self.publisher.start()
        for _ in range(2):
            self.publisher.publish("pending")
        transport = SimpleNamespace(shutdown=Mock())
        self.client.socket.return_value = transport
        self.client.disconnect.side_effect = None
        self.client.disconnect.return_value = 0
        self.client.loop_stop.side_effect = lambda: transport.shutdown.assert_called_once_with(
            monitor.socket.SHUT_RDWR
        )

        def grace_expires(timeout):
            self.client.disconnect.assert_called_once()
            transport.shutdown.assert_not_called()
            return False

        with patch.object(self.publisher._disconnected, "wait", side_effect=grace_expires) as wait:
            with self.assertLogs("monitor", level="WARNING"):
                self.publisher.stop()
        wait.assert_called_once_with(0.5)
        self.client.loop_stop.assert_called_once()

    def test_disconnect_failure_and_closed_socket_still_stop_network_loop(self):
        self.client.disconnect.side_effect = OSError("synthetic disconnect failure")
        self.client.socket.return_value = SimpleNamespace(
            shutdown=Mock(side_effect=OSError("synthetic closed socket"))
        )
        with self.assertLogs("monitor", level="WARNING"):
            self.publisher.stop()
        self.client.loop_stop.assert_called_once()


class IntegrationTests(unittest.TestCase):
    def run_monitor(self, interval=2, duration=7, events=None, temperature_reader=None):
        clock = FakeClock(duration)
        settings = monitor.Settings.from_mapping({**CONFIG, "sample_interval_seconds": interval})
        client = FakeClient(clock)
        publisher = monitor.MqttPublisher(client, settings)
        if events:
            clock.events = events(client)

        def read_text(path):
            if path == "/proc/stat":
                ticks = int(clock.now * 10)
                return stat((ticks * 7, 0, 0, ticks * 2, ticks, 0, 0, 0, ticks * 3, 0))
            if path == "/proc/meminfo":
                return MEMORY
            self.fail("unexpected path")

        reader = temperature_reader or Mock(return_value=47.2)
        collector = HostMetricsCollector(
            settings.host_id, reader, read_text=read_text,
            utcnow=lambda: INSTANT + timedelta(seconds=clock.now),
        )
        monitor.Monitor(publisher, collector, settings, clock.monotonic).run(clock)
        return client, reader

    def test_one_complete_json_per_valid_sample_default_two_second_cadence(self):
        client, reader = self.run_monitor()
        self.assertEqual([message[0] for message in client.messages], [2, 4, 6])
        self.assertEqual(reader.call_count, 4)
        for at, topic, payload, qos, retain in client.messages:
            self.assertEqual(topic, CONFIG["topic"])
            self.assertEqual((qos, retain), (0, False))
            self.assertEqual(json.loads(payload), {
                "schema_version": 1, "host": CONFIG["host_id"],
                "sampled_at": f"2026-12-12T02:00:0{int(at)}.123Z",
                "cpu_temp_c": 47.2, "cpu_busy_pct": 70.0, "cpu_iowait_pct": 10.0,
                "ram_total_bytes": 1024000, "ram_available_bytes": 256000,
                "ram_used_bytes": 768000, "ram_used_pct": 75.0,
            })
        client.disconnect.assert_called_once()
        client.loop_stop.assert_called_once()

    def test_configurable_single_cadence(self):
        client, _ = self.run_monitor(interval=3.5, duration=11)
        self.assertEqual([message[0] for message in client.messages], [3.5, 7, 10.5])

    def test_outage_discards_whole_samples_then_resumes_without_replay(self):
        with self.assertLogs("monitor", level="WARNING"):
            client, _ = self.run_monitor(
                duration=11, events=lambda client: {3: client.lose_connection, 7: client.reconnect}
            )
        self.assertEqual([message[0] for message in client.messages], [2, 8, 10])
        self.assertEqual(json.loads(client.messages[1][2])["sampled_at"],
                         "2026-12-12T02:00:08.123Z")

    def test_sensor_failure_never_publishes_partial_sample(self):
        reader = Mock(side_effect=[47.2, OSError("synthetic sensor failure"), 48.0, 49.0])
        with self.assertLogs("host_metrics", level="ERROR"):
            client, _ = self.run_monitor(temperature_reader=reader)
        self.assertEqual([message[0] for message in client.messages], [4, 6])
        self.assertEqual(json.loads(client.messages[0][2])["cpu_temp_c"], 48.0)

    def test_lost_message_during_monitoring_does_not_trigger_shutdown_or_replay(self):
        def events(client):
            client.blocked = True

            def lose_in_flight():
                client.infos[0].rc = monitor.mqtt.MQTT_ERR_CONN_LOST

            return {3: lose_in_flight}

        with self.assertLogs("monitor", level="WARNING") as logs:
            client, _ = self.run_monitor(events=events)
        self.assertTrue(any("in-flight sample lost" in line for line in logs.output))
        self.assertEqual([message[0] for message in client.messages], [2, 4, 6])
        client.loop_stop.assert_called_once()

    def test_stalled_collection_skips_ticks_and_keeps_measurement_timestamp(self):
        clock = FakeClock(12)
        settings = monitor.Settings.from_mapping(CONFIG)
        client = FakeClient(clock)
        publisher = monitor.MqttPublisher(client, settings)
        collector = Mock()
        measured_at = "2026-12-12T02:00:00.123Z"
        calls = []

        def collect():
            calls.append(clock.now)
            timestamp = (INSTANT + timedelta(seconds=clock.now)).isoformat(
                timespec="milliseconds"
            ).replace("+00:00", "Z")
            if len(calls) == 1:
                clock.now += 7
            return {**SAMPLE, "sampled_at": timestamp}

        collector.collect.side_effect = collect
        monitor.Monitor(publisher, collector, settings, clock.monotonic).run(clock)
        self.assertEqual(calls, [0, 8, 10])
        self.assertEqual(client.messages[0][0], 7)
        self.assertEqual(json.loads(client.messages[0][2])["sampled_at"], measured_at)

    def test_start_failure_still_stops_network_loop(self):
        clock = FakeClock(1)
        client = FakeClient()
        client.start_result = monitor.mqtt.MQTT_ERR_INVAL
        settings = monitor.Settings.from_mapping(CONFIG)
        with self.assertRaises(RuntimeError):
            monitor.Monitor(monitor.MqttPublisher(client, settings), Mock(), settings,
                            clock.monotonic).run(clock)
        client.disconnect.assert_called_once()
        client.loop_stop.assert_called_once()

    def test_both_signals_stop_running_monitor(self):
        for signum in (signal.SIGINT, signal.SIGTERM):
            clock = FakeClock(30)
            callbacks = {}

            def register(sig, handler):
                callbacks[sig] = handler
                return signal.SIG_DFL

            with patch.object(monitor.signal, "signal", side_effect=register):
                monitor.install_signal_handlers(clock)
            clock.events = {5: lambda: callbacks[signum](signum, None)}
            client = FakeClient(clock)
            settings = monitor.Settings.from_mapping(CONFIG)
            monitor.Monitor(
                monitor.MqttPublisher(client, settings),
                Mock(collect=Mock(return_value=SAMPLE)),
                settings, clock.monotonic,
            ).run(clock)
            self.assertEqual(clock.now, 5)
            self.assertEqual([message[0] for message in client.messages], [0, 2, 4])
            client.disconnect.assert_called_once()
            client.loop_stop.assert_called_once()


class TemperatureTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.sensor = Path(directory.name) / "temp"
        sensor_patch = patch.object(monitor, "CPU_TEMP_SENSOR_FILE", self.sensor)
        sensor_patch.start()
        self.addCleanup(sensor_patch.stop)

    def test_millidegrees_and_whitespace_keep_exact_float_payload(self):
        for content, expected in (
            ("50634\n", 50.634),
            ("  50634  ", 50.634),
            ("50634.5", 50.6345),
        ):
            with self.subTest(content=content):
                self.sensor.write_text(content)
                self.assertEqual(monitor.CPUTempF(), expected)
                clock = FakeClock(3)
                client = FakeClient(clock)
                settings = monitor.Settings.from_mapping(CONFIG)
                counters = iter((stat((0,) * 10), stat((7, 0, 0, 2, 1, 0, 0, 0, 0, 0))))
                collector = HostMetricsCollector(
                    settings.host_id, monitor.CPUTempF,
                    read_text=lambda path: next(counters) if path == "/proc/stat" else MEMORY,
                    utcnow=lambda: INSTANT,
                )
                monitor.Monitor(
                    monitor.MqttPublisher(client, settings), collector, settings, clock.monotonic
                ).run(clock)
                self.assertEqual(len(client.messages), 1)
                _, topic, payload, qos, retain = client.messages[0]
                self.assertEqual((topic, qos, retain), (CONFIG["topic"], 0, False))
                sample = json.loads(payload)
                self.assertEqual(sample, {**SAMPLE, "cpu_temp_c": expected})
                self.assertIs(type(sample["cpu_temp_c"]), float)

    def assert_collection_recovers(self, exception_type):
        with self.assertRaises(exception_type):
            monitor.CPUTempF()
        clock = FakeClock(7)
        client = FakeClient(clock)
        settings = monitor.Settings.from_mapping(CONFIG)

        def read_text(path):
            if path == "/proc/stat":
                ticks = int(clock.now)
                return stat((ticks * ticks, 0, 0, ticks, 0, 0, 0, 0, 0, 0))
            return MEMORY

        def restore_sensor():
            if self.sensor.exists():
                self.sensor.chmod(0o600)
            self.sensor.write_text("50634\n")

        clock.events = {3: restore_sensor}
        collector = HostMetricsCollector(
            settings.host_id, monitor.CPUTempF, read_text=read_text,
            utcnow=lambda: INSTANT,
        )
        with self.assertLogs("host_metrics", level="ERROR") as logs:
            monitor.Monitor(
                monitor.MqttPublisher(client, settings), collector, settings, clock.monotonic
            ).run(clock)
        self.assertEqual(logs.output, [
            f"ERROR:host_metrics:Collection: temperature read failed ({exception_type.__name__})"
        ] * 2)
        self.assertEqual([message[0] for message in client.messages], [4, 6])
        first_sample = json.loads(client.messages[0][2])
        self.assertEqual(first_sample["cpu_temp_c"], 50.634)
        self.assertEqual(first_sample["cpu_busy_pct"], 85.714)
        client.disconnect.assert_called_once()
        client.loop_stop.assert_called_once()

    def test_missing_file_logs_drops_and_continues(self):
        self.assert_collection_recovers(FileNotFoundError)

    def test_unreadable_file_logs_drops_and_continues(self):
        self.sensor.write_text("50634\n")
        self.sensor.chmod(0o000)
        self.addCleanup(self.sensor.chmod, 0o600)
        try:
            self.sensor.read_text()
        except PermissionError:
            pass
        else:
            self.skipTest("test account can bypass file permissions (e.g. root)")
        self.assert_collection_recovers(PermissionError)

    def test_non_numeric_content_logs_drops_and_continues(self):
        self.sensor.write_text("abc")
        self.assert_collection_recovers(ValueError)


if __name__ == "__main__":
    unittest.main()
