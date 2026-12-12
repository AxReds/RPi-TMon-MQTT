import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

from host_metrics import (
    HostMetricsCollector, cpu_percentages, parse_cpu, parse_memory, utc_timestamp,
)


MEMORY = "MemTotal: 1000 kB\nMemFree: 1 kB\nMemAvailable: 250 kB\n"
INSTANT = datetime(2026, 12, 12, 2, 0, 0, 123456, tzinfo=timezone.utc)


def stat(values):
    return "cpu  " + " ".join(str(value) for value in values) + "\ncpu0 999 0 0 0\n"


class CpuTests(unittest.TestCase):
    def test_aggregate_guest_and_iowait(self):
        previous = parse_cpu(stat((100, 20, 40, 1000, 20, 1, 2, 3, 10, 5)))
        current = parse_cpu(stat((130, 30, 60, 1020, 30, 3, 5, 8, 30, 10)))
        # 100 ticks total, of which 20 idle and 10 iowait. Guest is already in user/nice.
        self.assertEqual(cpu_percentages(previous, current),
                         {"cpu_busy_pct": 70.0, "cpu_iowait_pct": 10.0})

    def test_idle_only_and_busy_only_are_normalized(self):
        baseline = (0,) * 8
        self.assertEqual(cpu_percentages(baseline, (0, 0, 0, 50, 0, 0, 0, 0)),
                         {"cpu_busy_pct": 0.0, "cpu_iowait_pct": 0.0})
        self.assertEqual(cpu_percentages(baseline, (500, 0, 0, 0, 0, 0, 0, 0)),
                         {"cpu_busy_pct": 100.0, "cpu_iowait_pct": 0.0})

    def test_invalid_missing_or_per_core_rows_are_not_samples(self):
        for text in ("cpu0 1 2 3 4 5 6 7 8\n", "cpu 1 2",
                     "cpu 1 2 3 -1 5 6 7 8", "cpu 1 2 3 x 5 6 7 8"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_cpu(text)

    def test_reset_zero_delta_layout_change_and_guest_regression(self):
        baseline = (10,) * 10
        for current in (baseline, (9,) + baseline[1:], baseline[:8],
                        baseline[:8] + (9, 10)):
            with self.subTest(current=current), self.assertRaises(ValueError):
                cpu_percentages(baseline, current)


class MemoryTests(unittest.TestCase):
    def test_linux_kb_to_bytes_and_used_percentage(self):
        self.assertEqual(parse_memory(MEMORY), {
            "ram_total_bytes": 1024000,
            "ram_available_bytes": 256000,
            "ram_used_bytes": 768000,
            "ram_used_pct": 75.0,
        })

    def test_zero_available_is_valid_but_missing_is_not(self):
        self.assertEqual(parse_memory("MemTotal: 1 kB\nMemAvailable: 0 kB")["ram_used_pct"],
                         100.0)
        for text in (
            "", "MemTotal: 1 kB", "MemAvailable: 1 kB",
            "MemTotal: 0 kB\nMemAvailable: 0 kB",
            "MemTotal: 1 kB\nMemAvailable: 2 kB",
            "MemTotal: 1 kB\nMemAvailable: -1 kB",
            "MemTotal: 1 kB\nMemAvailable: nope kB",
            "MemTotal: 1 MB\nMemAvailable: 0 kB",
            "MemTotal: 1 kB\nMemAvailable: 0",
            "MemTotal: 1 kB\nMemAvailable: 0 kB\nMemTotal: 1 kB",
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_memory(text)


class CollectorTests(unittest.TestCase):
    def collector(self, snapshots, memory=MEMORY, temperature_reader=None):
        snapshots = iter(snapshots)

        def read_text(path):
            if path == "/proc/stat":
                value = next(snapshots)
                if isinstance(value, Exception):
                    raise value
                return value
            if path == "/proc/meminfo":
                return memory
            self.fail("unexpected path: " + path)

        return HostMetricsCollector(
            "test-host", temperature_reader or (lambda: 47.2),
            read_text=read_text, utcnow=lambda: INSTANT,
        )

    def test_first_sample_then_exact_contract_and_measurement_time(self):
        collector = self.collector([stat((0,) * 10), stat((7, 0, 0, 2, 1, 0, 0, 0, 3, 0))])
        self.assertIsNone(collector.collect())
        self.assertEqual(collector.collect(), {
            "schema_version": 1, "host": "test-host",
            "sampled_at": "2026-12-12T02:00:00.123Z",
            "cpu_temp_c": 47.2,
            "cpu_busy_pct": 70.0, "cpu_iowait_pct": 10.0,
            "ram_total_bytes": 1024000, "ram_available_bytes": 256000,
            "ram_used_bytes": 768000, "ram_used_pct": 75.0,
        })

    def test_reset_and_no_advance_resume_from_next_valid_pair(self):
        collector = self.collector([
            stat((100,) * 10), stat((10,) * 10), stat((10,) * 10), stat((20,) * 10),
        ])
        self.assertIsNone(collector.collect())
        for _ in range(2):
            with self.assertLogs("host_metrics", level="WARNING") as logs:
                self.assertIsNone(collector.collect())
            self.assertIn("Collection: CPU sample skipped", logs.output[0])
        self.assertIsNotNone(collector.collect())

    def test_read_failure_resets_baseline_and_logs_collection_not_mqtt(self):
        collector = self.collector([
            stat((0,) * 10), OSError("fixture failure"),
            stat((10,) * 10), stat((20,) * 10),
        ])
        self.assertIsNone(collector.collect())
        with self.assertLogs("host_metrics", level="ERROR") as logs:
            self.assertIsNone(collector.collect())
        self.assertIn("Collection: CPU read failed", logs.output[0])
        self.assertIsNone(collector.collect())
        self.assertIsNotNone(collector.collect())

    def test_invalid_memory_is_logged_and_never_replaced_by_zeros(self):
        collector = self.collector([stat((0,) * 10), stat((10,) * 10)], "MemTotal: 10 kB")
        for _ in range(2):
            with self.assertLogs("host_metrics", level="ERROR"):
                self.assertIsNone(collector.collect())

    def test_malformed_cpu_resets_and_recovers_without_inventing_a_sample(self):
        collector = self.collector([
            stat((0,) * 10), "cpu 1 2 3 invalid 5 6 7 8",
            stat((10,) * 10), stat((20,) * 10),
        ])
        self.assertIsNone(collector.collect())
        with self.assertLogs("host_metrics", level="ERROR"):
            self.assertIsNone(collector.collect())
        self.assertIsNone(collector.collect())
        self.assertIsNotNone(collector.collect())

    def test_memory_read_failure_skips_whole_sample_then_recovers(self):
        cpu = iter([stat((0,) * 10), stat((10,) * 10), stat((20,) * 10)])
        memory = iter([MEMORY, OSError("fixture RAM read failure"), MEMORY])

        def read_text(path):
            value = next(cpu if path == "/proc/stat" else memory)
            if isinstance(value, Exception):
                raise value
            return value

        collector = HostMetricsCollector("test-host", lambda: 47.2,
                                         read_text=read_text, utcnow=lambda: INSTANT)
        self.assertIsNone(collector.collect())
        with self.assertLogs("host_metrics", level="ERROR"):
            self.assertIsNone(collector.collect())
        self.assertEqual(collector.collect()["cpu_busy_pct"], 75.0)

    def test_invalid_temperature_discards_whole_sample_and_recovers(self):
        for invalid in (None, True, "47.2", float("nan"), float("inf"), 10**1000,
                        OSError("synthetic sensor failure"), RuntimeError("synthetic sensor")):
            reader = Mock(side_effect=[47.2, invalid, 48.0])
            collector = self.collector(
                [stat((0,) * 10), stat((10,) * 10), stat((20,) * 10)],
                temperature_reader=reader,
            )
            with self.subTest(invalid=invalid):
                self.assertIsNone(collector.collect())
                with self.assertLogs("host_metrics", level="ERROR") as logs:
                    self.assertIsNone(collector.collect())
                self.assertIn("Collection: temperature", logs.output[0])
                self.assertEqual(collector.collect()["cpu_temp_c"], 48.0)

    def test_utc_milliseconds_and_no_naive_clock(self):
        local = INSTANT.astimezone(timezone(timedelta(hours=2)))
        self.assertEqual(utc_timestamp(local), "2026-12-12T02:00:00.123Z")
        with self.assertRaises(ValueError):
            utc_timestamp(INSTANT.replace(tzinfo=None))


if __name__ == "__main__":
    unittest.main()
