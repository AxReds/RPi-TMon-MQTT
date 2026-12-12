"""Complete Raspberry Pi host samples, independent of MQTT."""

import logging
import math
from datetime import datetime, timezone
from pathlib import Path


LOG = logging.getLogger(__name__)


def parse_cpu(stat):
    for line in stat.splitlines():
        fields = line.split()
        if fields and fields[0] == "cpu":
            values = fields[1:11]
            if len(values) < 8 or any(not value.isascii() or not value.isdecimal()
                                      for value in values):
                raise ValueError("invalid aggregate /proc/stat counters")
            return tuple(int(value) for value in values)
    raise ValueError("aggregate cpu row missing from /proc/stat")


def cpu_percentages(previous, current):
    if len(previous) != len(current):
        raise ValueError("CPU counter layout changed; resetting baseline")
    deltas = tuple(new - old for old, new in zip(previous, current))
    if any(delta < 0 for delta in deltas):
        raise ValueError("CPU counters regressed; resetting baseline")
    # Linux user/nice already include guest/guest_nice: sum only the first eight.
    total = sum(deltas[:8])
    if total <= 0:
        raise ValueError("CPU counters did not advance")
    idle, iowait = deltas[3:5]
    return {
        "cpu_busy_pct": round(100.0 * (total - idle - iowait) / total, 3),
        "cpu_iowait_pct": round(100.0 * iowait / total, 3),
    }


def parse_memory(meminfo):
    values = {}
    for line in meminfo.splitlines():
        fields = line.split()
        if not fields or fields[0] not in ("MemTotal:", "MemAvailable:"):
            continue
        key = fields[0][:-1]
        if (key in values or len(fields) != 3 or fields[2] != "kB"
                or not fields[1].isascii() or not fields[1].isdecimal()):
            raise ValueError("invalid " + key + " in /proc/meminfo")
        values[key] = int(fields[1]) * 1024
    if set(values) != {"MemTotal", "MemAvailable"}:
        raise ValueError("MemTotal or MemAvailable missing from /proc/meminfo")
    total, available = values["MemTotal"], values["MemAvailable"]
    if total <= 0 or available > total:
        raise ValueError("inconsistent MemTotal/MemAvailable")
    used = total - available
    return {
        "ram_total_bytes": total,
        "ram_available_bytes": available,
        "ram_used_bytes": used,
        "ram_used_pct": round(100.0 * used / total, 3),
    }


def utc_timestamp(instant):
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("sample clock must be timezone-aware")
    return instant.astimezone(timezone.utc).isoformat(
        timespec="milliseconds"
    ).replace("+00:00", "Z")


class HostMetricsCollector:
    def __init__(self, host_id, temperature_reader, read_text=None, utcnow=None):
        self._host_id = host_id
        self._temperature_reader = temperature_reader
        self._read_text = read_text or (lambda path: Path(path).read_text())
        self._utcnow = utcnow or (lambda: datetime.now(timezone.utc))
        self._previous_cpu = None

    def collect(self):
        try:
            current = parse_cpu(self._read_text("/proc/stat"))
        except (OSError, ValueError) as error:
            self._previous_cpu = None
            LOG.error("Collection: CPU read failed: %s", error)
            return None
        previous, self._previous_cpu = self._previous_cpu, current
        try:
            memory = parse_memory(self._read_text("/proc/meminfo"))
        except (OSError, ValueError, OverflowError) as error:
            LOG.error("Collection: RAM read failed: %s", error)
            return None
        try:
            temperature = self._temperature_reader()
            if type(temperature) not in (int, float) or not math.isfinite(temperature):
                raise ValueError("temperature must be a finite number")
        except (OSError, RuntimeError, ValueError, OverflowError) as error:
            LOG.error("Collection: temperature read failed (%s)", type(error).__name__)
            return None
        try:
            sampled_at = utc_timestamp(self._utcnow())
        except ValueError as error:
            LOG.error("Collection: sample time failed: %s", error)
            return None
        if previous is None:
            LOG.info("Collection: initial CPU baseline; skipping host sample")
            return None
        try:
            cpu = cpu_percentages(previous, current)
        except (ValueError, OverflowError) as error:
            LOG.warning("Collection: CPU sample skipped: %s", error)
            return None
        return {
            "schema_version": 1,
            "host": self._host_id,
            "sampled_at": sampled_at,
            "cpu_temp_c": float(temperature),
            **cpu,
            **memory,
        }
