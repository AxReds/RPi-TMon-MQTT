# RPi-TMon-MQTT v2.3.0

Raspberry-Pi Temperature Monitoring with MQTT integration (RPi-TMon-MQTT)
Copyright (C) 2022 Alessio Rossini alessior@live.com

One Python process and one Paho MQTT v2 client publish **one complete JSON
sample to one configured topic**, every 2 seconds by default. Each sample
contains CPU temperature, aggregate CPU busy and I/O wait percentages, and RAM.
There is no second publication to the old scalar temperature topic.
Python runs directly: no compilation or new application dependencies are needed.

Version v2.3.0 adds a guided installer and offline rollback. The producer's
behavior, configuration keys and MQTT schema are unchanged. Complete the host
and integration checks described below before activation.
Never run two producers feeding the same temperature-writing route.

## Install or upgrade with the guided installer

An existing MQTT broker is required. The installer supports Debian-family
aarch64 hosts with systemd as PID 1, an existing non-root service account,
Python 3.12 or later and working sudo. A distribution backport providing
`tarfile.data_filter` is also accepted; otherwise preflight stops before changes.
The installer never installs or configures a broker.
Run as your regular user after reviewing the pinned release:

```sh
curl -fsSL https://raw.githubusercontent.com/AxReds/RPi-TMon-MQTT/v2.3.0/install.sh -o /tmp/rpi-tmon-mqtt-install.sh && bash /tmp/rpi-tmon-mqtt-install.sh
```

Download first, inspect, then run; never pipe a moving branch into a shell.
This URL requires the v2.3.0 tag to have been published. Before publication,
use a reviewed local release with `--source` instead.

Over SSH, **tmux or screen is still required for a reliable interactive session**:
signal isolation does not preserve output or a foreground sudo prompt after the
terminal is lost. For installation, upgrade, reconfiguration and rollback, an
`SSH_CONNECTION` or `SSH_TTY` environment variable without `TMUX` or `STY`
triggers a warning and `Continue without tmux or screen? [no]`. Only the exact
answer `yes` accepts the remaining risk; every other answer cancels with exit 3
before changes. Local/multiplexed sessions do not prompt, and `--dry-run` and
`--help` never ask or consume confirmation input.

Immediately before each critical section, `sudo -v` refreshes credentials in the
foreground, where the operator can answer a password prompt. During cutover and
recovery, every child command runs in its own process group with no terminal
input/output; privileged children use non-interactive `sudo -n`. Ctrl+C or an
SSH hangup reaches the installer but does not kill a running copy, move or
service-management child. SIGINT/SIGHUP/SIGTERM request recovery at safe
checkpoints; further requests during recovery are deferred until it finishes.
A non-interactive privilege failure follows the normal failure/recovery path,
never a background password prompt.
Before cutover, these signals instead cancel with exit 3, remove staging and
leave the existing application/configuration/service state unchanged. Genuine
critical-section and recovery failures retain their failure exit codes.
An EIO/EPIPE terminal-output failure cannot abort recovery midway. If the
connection is gone, reconnect and inspect the service and journal; output cannot
be delivered to a disconnected terminal. A late interrupt after verification
finishes cleanup safely, then reports the installed version, service state and
any retained moved application directories rather than claiming success.

The Bash entry point uses Python's standard library for configuration, archive
validation and transaction handling. It checks the OS, architecture, service
manager and sudo before installation, detects an existing unit and reuses its
service user, application directory, working directory and private config path.
Unknown/legacy installations, including v1.1.0 or a legacy cron launcher, stop
with guidance to [Migrate without parallel producers](#migrate-without-parallel-producers);
the installer never edits crontab. Unit drop-ins require manual review.

Questions cover broker server/port, username, hidden password, topic, host_id,
service user and paths. First installation has **no default password**: empty
answers or example placeholders are rejected, with at most three attempts before
cancellation (exit 3, no installation changes). Enter retains existing values
on upgrade or reconfiguration, including the password; advanced settings are
retained unless explicitly selected. Review the
summary and confirm before proceeding. New installations default to the selected
user's home directory and private configuration under that user's `.config`;
the private directory is mode 700 and config file mode 600.

Only missing `python3` and `python3-paho-mqtt` packages are installed, using apt.
New releases use `/usr/bin/python3`; an old virtual environment and its
interpreter are backed up for rollback rather than used by the new release.
No apt upgrade, removal or autoremove is performed. Configuration is generated
with Python, validated by the program's own loader and atomically installed.
The broker check authenticates and disconnects without publishing/subscribing.

The installer stages the release beside the active directory, runs every
`tests/test_*.py` program module except `test_installer.py` as the service user,
verifies a staged unit, and creates a recovery point
before stopping the old producer. The unit keeps the template's restart/lock
settings, `SyslogIdentifier=rpi-tmon-mqtt` and versioned Description. After a
bounded stop and producer-exit check, one start follows the swap. Verification
checks the version, active service, zero restarts, a fresh startup record for
MainPID and exactly one producer. Previous enabled/active state is restored;
a verified first installation is enabled. Failures recover the previous
installation or explicitly report recovery failure, never success.
Startup verification retries the privileged field-match query
`journalctl _SYSTEMD_UNIT=rpi-tmon-mqtt.service _PID=<MainPID> -o cat --no-pager`
until the bounded deadline; it uses neither `--since` nor a combined `-u`/PID
query. The installer's own suite runs separately in the fake-root harness, never
during application staging.

An installed v2.3.0 offers reconfiguration only and does not replace the recovery
archive. A newer installed version is refused; use a reviewed rollback instead.

```sh
bash install.sh --dry-run --source /path/to/reviewed-release
bash install.sh --source /path/to/reviewed-release.tar.gz --service-user example-user
bash install.sh --help
```

`--source` accepts a directory or tar.gz with matching `__version__`, including
the application, tests, configuration example and unit template. It avoids
downloading application code; missing apt dependencies still require package
access. `--dry-run` performs read-only checks and prints the paths, missing
packages, proposed unit, backup and service actions. It uses only a private
temporary directory, removed at exit: no apt actions, broker connection or
service changes. Root must supply `--service-user` explicitly.

The installer never reboots or changes Node-RED, InfluxDB, Grafana, broker
configuration, crontab or other services. It writes no persistent installer log:
terminal output only. Existing-data and end-to-end checks remain operator tasks.

Exit codes: 0 success or already unchanged; 1 operation failed; 2 argument error;
3 cancelled; 4 unsupported host/installation; 5 verification/cutover failed
with recovery; 6 recovery failed. Inspect the error and recovery outcome, not
just the service's apparent state.

## Roll back with the installer

After an upgrade, `/var/backups/rpi-tmon-mqtt/` is root-owned, mode 700, and holds
exactly one `previous.tar` (600), `manifest.json` (600) and saved `install.sh`
(700). The archive contains the previous application, including any `.venv`,
unit, private config and manifest. The manifest records version and detection
method, date, service user, paths, interpreter and enabled/active state.
The older recovery point is replaced only after the new archive is validated.

The saved installer works offline and needs no download or apt operations.
Because the saved copy is root-private, use the actual service user in the
privileged command printed after a successful upgrade, for example:

```sh
sudo bash /var/backups/rpi-tmon-mqtt/install.sh --rollback --service-user example-user
```

Alternatively, a regular user can run `bash install.sh --rollback` from a
reviewed readable copy; its privileged steps access the protected backup.
The installer displays the current version, target and backup date and requires
typing `rollback`. Cancellation changes nothing. No previous version reports
`nothing to roll back`; an already-restored version is left unchanged.

Archive paths, manifest and unit are checked before replacement. The previous
application/environment, unit and config are restored, verified with one start,
and returned to their recorded enabled/active state. A previously inactive
service is started for verification and stopped again. Failed restoration
attempts recover the current installation and report both outcomes; the recovery
archive and saved installer remain intact even after successful rollback.
Run the reviewed v2.3.0 installer again to upgrade afterward.
If an upgrade and its automatic rollback both fail, exit 6 reports the version
actually installed, the resulting service state and any retained moved
application directories. Fallback verification uses that current release's
interpreter and version method, not the pre-upgrade manifest. A recovered new
release is never described as a successful restoration of the old one.
Fallback recovery returns to the pre-upgrade enabled/active state, not the
temporary inactive state caused by a failed new start. A previously active
producer remains running; a previously inactive service returns to inactive
after verification. Manual rollback captures its current enabled/active state
at the start and uses it if it must recover the current release.

Rollback **cannot repair data already written to InfluxDB** and does not remove
apt packages. Find the snapshot boundary in the manifest's `created_at`, then
correlate it with the matching version/PID startup records to establish the
actual cutover time; the snapshot time is not itself proof of a first new write:

```sh
sudo journalctl -t rpi-tmon-mqtt -g " starting " --no-pager
```

Assess affected data separately with the owner. Do not delete or replay data
as an installation rollback step.

## Release notes

### v2.3.0

- Add a guided, release-pinned installer with dry-run and local-source modes.
- Keep one self-sufficient recovery point and support delayed offline rollback.
- Require Python 3.12 or an extraction-filter backport; stage only program tests.
- Make cutover and recovery interruption-safe, including terminal-output loss;
  use tmux or screen over SSH.
- Isolate critical/recovery children from group-wide terminal signals, refresh
  sudo credentials in the foreground and prohibit interactive child prompts.
- Preserve pre-upgrade enabled/active state even after a double failure, cancel
  pre-cutover signals with exit 3, and report errors safely before terminal setup.
- Require explicit SSH confirmation outside tmux/screen, except for help/dry-run.
- Correct the v1.1.0 rollback note: it had no previous systemd unit to edit.
- Change producer version metadata only; payload, schema, topic semantics,
  cadence, MQTT lifecycle, lock and Node-RED adapter are unchanged.

The repository tests use only fake roots and stubbed system commands. Real
acceptance remains separate: first Debian 13 aarch64 without a thermal sensor
(do not claim sensor validation there), then the v2.2.0 to v2.3.0 upgrade on the
production Raspberry Pi. Neither live stage is performed by repository tests.

### v2.2.0

- Log one INFO startup line with the script, Python and Paho MQTT versions and
  absolute configuration path, before configuration validation and locking.
  Configuration values and credentials are never included.
- Add `--version`, printing `RPi-TMon-MQTT 2.2.0` and exiting successfully before
  architecture checks, configuration loading, locking or MQTT activity.
- Set `SyslogIdentifier=rpi-tmon-mqtt` in the systemd template so journal lines
  identify `rpi-tmon-mqtt[PID]` rather than `python3[PID]`.
- Correct the informational producer PID list: include only other Python
  processes with the script path as an argument, excluding the current process
  and every ancestor, not timeout/sudo/shell wrappers or name-search tools.
  Lock decisions remain based only on `flock`; legacy-producer warnings remain.
- Keep the JSON payload, topic, `schema_version` and all MQTT behavior unchanged.

### Upgrading from v2.1.0

Follow [Update to another reviewed release](#update-to-another-reviewed-release)
for backups, staging and single-producer cutover checks (or its linked
single-user update procedure). While stopped, replace the code files with the
reviewed v2.2.0 release; preserve private configuration and any `.venv`.
In a staging copy of the installed unit, add
`SyslogIdentifier=rpi-tmon-mqtt` under `[Service]`, keeping existing paths and
settings. Set `Description=Raspberry Pi host metrics over MQTT v2.2.0` under
`[Unit]` in that staging copy to match the release being installed.
Run `sudo systemd-analyze verify "$STAGING_DIR/rpi-tmon-mqtt.service"`
on that filled staging copy and resolve errors before installing it.
Install the verified unit, run `sudo systemctl daemon-reload`, then
`sudo systemctl restart rpi-tmon-mqtt.service` once.
Verify both the `--version` command and the new startup line in the journal
using [Check the installed version](#check-the-installed-version), then complete
the existing process and data-delivery checks. No MQTT or Node-RED route changes
are required.

### v2.1.0

- Add a single-instance guard using a nonblocking `flock` lock file. An occupied
  lock exits with status 75; `RestartPreventExitStatus=75` prevents systemd
  restart loops. Other lock errors exit with status 1. See
  [Single-instance guard](#single-instance-guard) for lock lifetime and overrides.
- Read CPU temperature directly from `/sys/class/thermal/thermal_zone0/temp`,
  converting `float(content.strip()) / 1000` without additional rounding.
- Remove the previous temperature-library dependency; only Paho MQTT is needed.
- Keep the JSON payload, topic and `schema_version` unchanged.

### Upgrading from v2.0.0

The installed unit no longer needs `Environment=GPIOZERO_PIN_FACTORY=native`;
remove that line from the unit or any drop-in. With system packages, the first
`ExecStart` argument must be `/usr/bin/python3`; keep the script and private
configuration paths unchanged. `python3-gpiozero` is no longer required by this
project, but other software may still use it.

Add `RestartPreventExitStatus=75` under `[Service]` in the installed unit.
In the staging copy, set the description under `[Unit]` to the version being
installed, e.g. `Description=Raspberry Pi host metrics over MQTT v2.3.0`.
After editing, run `systemd-analyze verify` on the staging unit, resolve any
errors, then install it, run `systemctl daemon-reload` and restart the service
once. Follow [Update to another reviewed release](#update-to-another-reviewed-release)
for staging, cutover checks and verification.

## Prerequisites and environment

- Raspberry Pi host with a 64-bit OS reporting `aarch64`; the executable checks
  this architecture. Other platforms/architectures are not claimed supported.
- Read access to `/sys/class/thermal/thermal_zone0/temp`, and to the
  **host's** `/proc/stat` and `/proc/meminfo`. Container metrics are not evidence
  of Raspberry Pi host measurements.
- Python 3. The verified production host uses Raspberry Pi OS / Debian 13
  (trixie) with Python 3.13. Pip and `venv` are needed only for the alternative
  virtual-environment installation.
- Network access and publish permissions for the configured MQTT broker/topic.
  The script uses plain TCP MQTT; TLS is not configured.

The only pin in [requirements.txt](./requirements.txt) is `paho-mqtt==2.1.0`.

Choose one dependency mode below. The
[manual installation guide](#manual-installation-alternative) supports both modes
with a separate release directory.
It also supports a [single-user home-directory layout](#single-user-layout-home-directory)
with private configuration outside the code directory.
Do not overwrite the source or environment used by a running producer.

### System packages (recommended on Raspberry Pi OS / Debian)

Install the distribution-managed libraries and use `/usr/bin/python3`:

```sh
sudo apt install python3-paho-mqtt
```

On the verified production trixie host, `python3-paho-mqtt` is `2.1.0-1`:
its upstream version matches the `2.1.0` pin above.
Check the installed and candidate versions on
your host and compare their upstream versions with
[requirements.txt](./requirements.txt); Debian revision suffixes are not Python
upstream versions:

```sh
apt-cache policy python3-paho-mqtt
```

The minimum Paho API requirement is `paho-mqtt >= 2.0` for
`CallbackAPIVersion.VERSION2`; this minimum alone does not prove compatibility
with every newer version. Review differences and run the
[offline tests](#offline-tests) before activation.

Libraries receive distribution security fixes through normal host updates:

```sh
sudo apt update && sudo apt upgrade
```

Within a stable Debian release, normal security updates backport fixes rather
than introducing new upstream versions, keeping APIs stable. Upstream version
jumps are expected at the Debian release upgrade, when the tests must be rerun
with the new system Python and libraries; review any exceptional package change
too.

On the verified host, `needrestart` in its default interactive mode proposes
restarting `rpi-tmon-mqtt.service` after an upgrade: confirm that restart so the
process uses the updated libraries. If a library update does not prompt for this
service, restart it explicitly and perform the
[daily operational checks](#status-logs-and-restart-limits).
Do not enable `$nrconf{restart}='a'` just for this producer: automatic restart
policy affects all services on the host, including Docker, not only this unit.

### Virtual environment (other systems or pinned versions)

Use the existing per-installation `.venv` method below when distribution packages
are unsuitable or exact upstream versions are required. Library updates are
manual, not inherited from apt; while the producer is stopped, run from the
installation directory, then run the [offline tests](#offline-tests):

```sh
.venv/bin/pip install -U -r requirements.txt
```

The exact pin still constrains Paho; `-U` does not select newer versions outside
that pin. Adopting a different pin requires review and tests.
Recreate the `.venv` and reinstall dependencies at every Python minor-version
change (for example, 3.13 to 3.14); do not reuse the old environment.

## Private configuration

[config.example.json](./config.example.json) contains only placeholder values.
Use the [private service configuration procedure](#private-service-configuration)
below to copy it without overwriting an existing file and give the service
account exclusive unprivileged read access. Root administrators necessarily
retain privileged access. Fill in settings privately on the approved host.
Never put private configuration in Git, documentation or logs.
`/config.json` remains ignored by Git; the example is intentionally trackable.
Both the dedicated-account `/var/lib` layout and the
[single-user `~/.config` layout](#single-user-layout-home-directory) keep private
settings outside the code directory.

### Parameters and validation

| Key | Meaning / validation | Default |
| --- | --- | --- |
| `username`, `password` | MQTT credential strings | Required |
| `server` | Nonempty broker address, not the measured host ID | Required |
| `port` | JSON integer, 1..65535 | Required |
| `timeout` | MQTT keepalive seconds, JSON integer, **0..65535**; 0 disables keepalive | Required |
| `topic` | One nonempty MQTT publication topic, 1..65535 UTF-8 bytes, no wildcards/NUL | Required |
| `host_id` | Measured host identifier, 1..255 UTF-8 bytes, no whitespace/control characters | Required |
| `sample_interval_seconds` | Finite JSON number, 0.1..3600 | 2 |
| `mqtt_connect_timeout_seconds` | Finite JSON number, 0.1..120 | 5 |
| `mqtt_reconnect_min_seconds` | JSON integer, 1..3600 | 1 |
| `mqtt_reconnect_max_seconds` | JSON integer, 1..3600, at least the minimum | 60 |
| `mqtt_max_pending_messages` | JSON integer, 1..1024 | 4 |
| `mqtt_shutdown_timeout_seconds` | Finite JSON number, 0.1..30; normal-disconnect grace | 2 |
| `log_level` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL` | INFO |

Booleans are not accepted as numbers. Unknown settings, including the obsolete
`host_metrics_interval_seconds`, are rejected. There is only one cadence
and one topic. Optional operational parameters take the defaults shown above;
the supplied example specifies all of them explicitly.

For the planned Pi cutover, privately set `host_id` to `thereds-dev` and `topic`
to `thereds-dev/host-metrics/v1`. Neither value is a producer constant.
Keep broker `server` separate from measured `host_id`. The former six-key
configuration must be reviewed and extended with `host_id`; it must not be
silently reused with the old CPU-Temp topic.

### Configuration path

Without `--config`, the script reads `config.json` beside
[RPi-TMon-MQTT.py](./RPi-TMon-MQTT.py). An absolute `--config` path is used
as given. A relative one is resolved against the script's directory, **not**
the current working directory. There are no fixed installation paths in source.
There is no configuration search order or automatic lookup in `~/.config`,
`$XDG_CONFIG_HOME`, `/var/lib` or `/home`. Select an external configuration with
an explicit absolute `--config` path; systemd unit paths must not use `~`.

Examples using placeholder paths; complete the migration checks before starting:

```sh
/ABSOLUTE/PROJECT/.venv/bin/python /ABSOLUTE/PROJECT/RPi-TMon-MQTT.py
/ABSOLUTE/PROJECT/.venv/bin/python /ABSOLUTE/PROJECT/RPi-TMon-MQTT.py --config private/settings.json
/ABSOLUTE/PROJECT/.venv/bin/python /ABSOLUTE/PROJECT/RPi-TMon-MQTT.py --config /ABSOLUTE/PRIVATE/settings.json
```

Missing, unreadable or invalid configuration causes an error and nonzero exit
before any client starts. No JSON is created automatically. Error messages show
only fixed validation reasons/field names, not values or credentials.
As soon as logging is configured, before configuration validation or locking,
one INFO line identifies the version and absolute configuration path:

```text
RPi-TMon-MQTT v2.3.0 starting (Python <installed-version>, paho-mqtt <installed-version>, config /home/example-user/.config/rpi-tmon-mqtt/config.json)
```

The Python and Paho versions reflect the installed runtime; the path reflects
the selected configuration. This line also appears before a second instance's
lock error. It contains no configuration values or credentials, even when
configuration validation fails. `--version` prints only
`RPi-TMon-MQTT 2.3.0` and exits 0 before architecture checks, configuration
loading, locking or MQTT activity.
Before activation, verify configuration paths and service-user permissions on
the target host without disclosing credentials.

### Single-instance guard

After argument parsing and configuration validation, before creating or
connecting any MQTT client, the producer takes an exclusive nonblocking
`fcntl.flock` on `/run/lock/rpi-tmon-mqtt.lock`. This default location is on
tmpfs and cleared at boot. Use `--lock-file /ABSOLUTE/PATH/TO/producer.lock`
to override it; there is no corresponding `config.json` key. All v2 instances
on a host must use the same lock path to prevent duplicate publications.

The file is opened read-only with creation mode `0644` (subject to umask),
without truncation or following a final symlink. An existing readable file can
be locked by a different user. Ensure the parent directory permits creation
and the resulting file is readable by every intended producer account.
The descriptor remains open throughout execution. Closing it or terminating
the process, including a crash or SIGKILL, releases the kernel lock. Never
delete a lock file to bypass contention; no stale-file cleanup is needed.

An occupied lock logs an ERROR with its path and, when visible in `/proc`,
other producer PIDs, then exits with **75** (`EXIT_INSTANCE_RUNNING`) without
contacting the broker. Open/create/acquisition errors, including permissions,
a missing parent or a symlink, log an explicit ERROR and exit with **1**;
the producer never starts without its lock. The systemd template includes
`RestartPreventExitStatus=75`, preventing `Restart=on-failure` from repeatedly
restarting a blocked instance. Stop the lock holder before starting again.

The informational list includes only processes whose `argv[0]` basename starts
with `python` and whose remaining arguments contain a path with basename
`RPi-TMon-MQTT.py`. The current process and every ancestor in its parent chain
are excluded, as are timeout/sudo/shell wrappers, editors and grep/pgrep tools
that merely mention the script. Only `flock` decides whether startup is allowed.

After acquiring the lock, matching other Python producers are reported with PID and command line at
WARNING level, but do not block startup. Legacy producers such as v1.1.0 do not
use this lock; v1 and v2 may intentionally coexist on different topics during
migration. This warning does not replace checking that only one route writes
historical temperature.

## Complete JSON contract

QoS **0**, retain **false**, on the single `topic` from configuration.
Exactly these ten keys are sent; this example is entirely synthetic:

### Schema version and script version

The `v1` in the MQTT topic (for example `my-raspberry-pi/host-metrics/v1`) and in
the InfluxDB measurement `host_metrics_v1` is the version of the message schema,
published in the JSON as `schema_version`. It is independent of the script
version (currently v2.3.0). A new script release that keeps the same JSON contract
keeps publishing on `.../v1`, so the Node-RED flow and the InfluxDB mapping need no
change. The schema version changes only with an incompatible change to the JSON
contract, which would require a new topic, a new measurement and a planned
migration.

```json
{
  "schema_version": 1,
  "host": "my-raspberry-pi",
  "sampled_at": "2026-12-12T02:00:02.123Z",
  "cpu_temp_c": 47.2,
  "cpu_busy_pct": 70.0,
  "cpu_iowait_pct": 10.0,
  "ram_used_pct": 75.0,
  "ram_total_bytes": 1024000,
  "ram_available_bytes": 256000,
  "ram_used_bytes": 768000
}
```

- `host` comes from `host_id`. `sampled_at` is the UTC **measurement** time,
  `YYYY-MM-DDTHH:MM:SS.mmmZ`, not transmission or ingestion time.
- `cpu_temp_c` is a finite numeric temperature in degrees Celsius, read directly
  from `/sys/class/thermal/thermal_zone0/temp` as millidegrees and divided by
  1000, without additional rounding.
- CPU uses delta counters from the aggregate `cpu` row in `/proc/stat`.
  Sum only user, nice, system, idle, iowait, irq, softirq and steal for the
  denominator: guest/guest_nice are already included in user/nice. Busy excludes
  **idle and iowait**; I/O wait is reported separately. Both are normalized
  across all cores to 0..100%, not summed per-core percentages.
- The first CPU read is baseline only, so normally the first JSON is sent after
  2 seconds, not immediately. Counter regression/layout change or no advancement
  skips that sample and uses the current counters as the next baseline.
  A failed/malformed CPU read clears the baseline and requires two valid reads.
- RAM uses `MemTotal` and `MemAvailable`. Linux `kB` is converted to bytes by
  multiplying by 1024; used = total - available, with total > 0 and
  0 <= available <= total. Byte quantities are integers; percentages are
  rounded to three decimals.
- Any invalid CPU, RAM, temperature or timestamp discards the **whole** sample.
  There are no fictitious zeros or partial payloads. A RAM/temperature failure
  still leaves a valid CPU reading available as the next CPU baseline.

The cadence uses a monotonic clock, independent of UTC adjustments. Missed ticks
are skipped without catch-up bursts. Collection continues during MQTT outages,
but non-sendable samples are discarded, never backfilled.

## MQTT lifecycle and shutdown

The Paho v2 background loop connects asynchronously with the configured socket
timeout and exponential reconnect backoff. `Collection:` and `MQTT:` logs
distinguish measurement failures from connection/publication failures.

Only accepted, incomplete publish handles are retained in memory, bounded by
`mqtt_max_pending_messages`. This explicitly covers QoS 0, unlike Paho's own
QoS > 0 queue setting alone. If disconnected, rejected or saturated, a new
sample is dropped with a log; no measurements are saved on disk, no recovery
queue is maintained, and no application replay or timestamp refresh occurs.
Already-in-flight data can be delayed or lost: QoS 0 does not acknowledge broker
receipt. Paho clears unsent QoS 0 packets on reconnect. Lost handles,
including `is_published()` errors, are logged and removed without terminating
the monitor.

SIGINT/Ctrl+C and SIGTERM stop collection and request normal MQTT disconnect.
The producer waits up to `mqtt_shutdown_timeout_seconds` for the disconnect
callback. Only if that fails/expires does it shut down an existing transport
socket, then stop the network loop; a blocked outgoing queue must not be
drained indefinitely. No samples are replayed during shutdown.

OS DNS resolution can exceed the socket timeout and delay the Paho thread's
termination before a socket exists. Real Pi shutdown timing remains unverified:
check it before activation, including blocked transport and DNS delays. Review
the existing supervisor's stop deadline rather than assuming a hard real-time
guarantee.

## Manual installation (alternative)

All commands in this section are **instructions for an authorized installer**.
Complete the checks before activating the service. Automatic startup is
documented only through systemd. Identify the current launcher first; never
run two producers.

Use the existing [unit template](./integrations/systemd/rpi-tmon-mqtt.service);
edit a separate installation copy, not the repository's example.

### Prepare a separate release

Use a Debian/Raspberry Pi host running systemd as its service manager, with
administrator privileges for installation. The producer must run as a non-root
account with access to its sensor, host `/proc`, private settings and interpreter.
Python 3 and Git are required; an administrator can install the Debian packages
if missing, then select one of the [dependency modes](#prerequisites-and-environment):

```sh
sudo apt-get update
sudo apt-get install python3 git
```

From a trusted source checkout, choose an **existing reviewed release tag**
containing the script, requirements, configuration example and unit template.
Do not use the running installation's source directory for these preparations.
The following Bash example exports that tag into a new directory:

```bash
RELEASE_TAG="REPLACE_WITH_REVIEWED_TAG"
INSTALL_DIR="/opt/rpi-tmon-mqtt/releases/$RELEASE_TAG"
(
  set -e
  set -o pipefail
  git rev-parse --verify "${RELEASE_TAG}^{commit}"
  sudo install -d -m 0755 /opt/rpi-tmon-mqtt/releases
  sudo mkdir -m 0755 -- "$INSTALL_DIR"
  git archive "$RELEASE_TAG" | sudo tar -x -C "$INSTALL_DIR"
)
```

Stop on any error. `mkdir` deliberately fails if the release directory exists;
do not continue by extracting over it. Record the tag and resolved commit, and
keep the prior release and any `.venv` intact. Treat all paths above as generic
installation examples, not paths from a particular Raspberry Pi.

For the recommended system-package mode, install and verify the apt packages
using [System packages](#system-packages-recommended-on-raspberry-pi-os--debian);
no `.venv` or pip installation is needed. For the alternative mode, install the
environment tooling and dependencies in the new release only:

```sh
sudo apt-get install python3-venv python3-pip &&
sudo python3 -m venv "$INSTALL_DIR/.venv" &&
sudo "$INSTALL_DIR/.venv/bin/python" -m pip install -r "$INSTALL_DIR/requirements.txt"
```

Use an existing suitable non-root account or have an administrator create one.
For example, **only if this account does not already exist**:

```sh
sudo adduser --system --group --home /var/lib/rpi-tmon-mqtt --no-create-home rpimon
```

The service account needs read/traverse access to the release and any `.venv`, not
write access to application code. Review any sensor/group permissions on the
actual host; do not switch to root as a workaround.

### Private service configuration

The following example assumes `INSTALL_DIR` from the previous step and the
example account/group `rpimon`. Substitute your chosen non-root account and
private paths consistently:

```bash
SERVICE_USER="rpimon"
SERVICE_GROUP="rpimon"
CONFIG_DIR="/var/lib/rpi-tmon-mqtt"
CONFIG_FILE="$CONFIG_DIR/config.json"
if ! sudo test -d "$CONFIG_DIR"; then
  sudo install -d -o "$SERVICE_USER" -g "$SERVICE_GROUP" -m 0700 "$CONFIG_DIR"
fi
sudo -u "$SERVICE_USER" bash -c '
  umask 077
  set -C
  cat "$1" > "$2"
' _ "$INSTALL_DIR/config.example.json" "$CONFIG_FILE"
```

Noclobber (`set -C`) refuses to overwrite an existing configuration. A new file
belongs to the service user with mode `0600`; the private directory is `0700`.
Edit it privately as that account. Do not put credentials in the unit, shell
arguments, Git, documentation or logs. Keeping this file outside the source
directory also keeps it outside Git; `/config.json` remains ignored for the
default beside-script location.

If the file/directory already exists, preserve its contents and permissions
until ownership and migration have been reviewed. Do not blindly change them
while the previous launcher may still need access. Before starting the service,
verify that the intended account owns the file, its mode is `600`, its parent
is private, and the account can read it:

```sh
sudo stat -c '%a %U %G' "$CONFIG_FILE"
sudo -u "$SERVICE_USER" test -r "$CONFIG_FILE"
sudo -u "$SERVICE_USER" test -x /usr/bin/python3
sudo -u "$SERVICE_USER" test -r "$INSTALL_DIR/RPi-TMon-MQTT.py"
```

For virtual-environment mode, substitute `"$INSTALL_DIR/.venv/bin/python"` in
the interpreter check. These checks expose metadata only, not JSON contents.
Complete any deliberate permission migration after stopping the old producer.

### Single-user layout (home directory)

As a supported alternative to the dedicated `rpimon` account, releases in
`/opt` and configuration in `/var/lib`, the production Raspberry Pi layout uses
`/home/pi/RPi-TMon-MQTT` with a service running as `pi`. Use the recommended
[system packages](#system-packages-recommended-on-raspberry-pi-os--debian) and
`/usr/bin/python3`, or the alternative per-installation `.venv`.
Prepare a reviewed code version there while no producer is using it. Only for a
new virtual-environment installation, run as `pi`:

```sh
cd /home/pi/RPi-TMon-MQTT &&
python3 -m venv .venv &&
.venv/bin/pip install -r requirements.txt
```

Keep the private configuration at
`/home/pi/.config/rpi-tmon-mqtt/config.json`, outside the code directory and
therefore outside this repository's Git tracking and untouched by code updates.
The `rpi-tmon-mqtt` directory must have mode `0700` and the file mode `0600`,
both owned by the service user `pi`. For a new configuration only, run as `pi`:

```bash
INSTALL_DIR="/home/pi/RPi-TMon-MQTT"
CONFIG_DIR="/home/pi/.config/rpi-tmon-mqtt"
CONFIG_FILE="$CONFIG_DIR/config.json"
(
  set -e
  umask 077
  if ! test -d "$CONFIG_DIR"; then
    install -d -m 0700 "$CONFIG_DIR"
  fi
  set -C
  cat "$INSTALL_DIR/config.example.json" > "$CONFIG_FILE"
)
```

Noclobber refuses to overwrite existing settings. Fill in the new file privately
as `pi`; if it already exists, preserve it and review ownership and permissions
before any deliberate migration. Apply the metadata/readability checks in
[Private service configuration](#private-service-configuration) with
`SERVICE_USER="pi"` and the paths above.

In the staging unit copy, use these three literal lines:

```ini
User=pi
WorkingDirectory=/home/pi/RPi-TMon-MQTT
ExecStart=/usr/bin/python3 /home/pi/RPi-TMon-MQTT/RPi-TMon-MQTT.py --config /home/pi/.config/rpi-tmon-mqtt/config.json
```

Also set `Description=Raspberry Pi host metrics over MQTT v2.3.0` under `[Unit]`
in that staging copy to match the version being installed, before verification,
installation, daemon reload and startup.

For virtual-environment mode, replace only the first `ExecStart` argument with
`/home/pi/RPi-TMon-MQTT/.venv/bin/python`; keep the script and private config paths.

Calculate the stop deadline in seconds as
`TimeoutStopSec = max(15, ceil(mqtt_shutdown_timeout_seconds + mqtt_connect_timeout_seconds + 5))`.
With defaults, `2 + 5 + 5 = 12`, so use `TimeoutStopSec=15s`. This is a starting
budget, not a measured guarantee: increase it if Pi/DNS or network-thread delays
require more time. Keep the other template settings and follow
[Prepare and verify the unit](#prepare-and-verify-the-unit), migration checks and
[Install, start, verify, then enable boot startup](#install-start-verify-then-enable-boot-startup).

This layout is simpler to maintain as the interactive user, but the service
has `pi`'s permissions and access, rather than a separate service identity.
Private mode bits do not isolate settings from other processes running as `pi`,
and that user can modify the code. The dedicated-account layout remains the
better choice for separation and release-by-release rollback.

#### Update the single-user installation

Record the installed reviewed tag/commit and preserve a rollback copy of the
code outside the active directory, plus private unit/configuration backups.
Review release, schema and dependency compatibility and complete the same
single-producer/Node-RED route checks as in
[Update to another reviewed release](#update-to-another-reviewed-release).
Stop the service and verify its producer has exited before replacing code:

```sh
sudo systemctl stop rpi-tmon-mqtt.service
```

Replace only the code files in `/home/pi/RPi-TMon-MQTT` with the reviewed release,
including removal of obsolete code files as appropriate. Preserve any `.venv` and
`/home/pi/.config/rpi-tmon-mqtt/config.json` (`~/.config` as `pi`); never copy
example settings over the private JSON. With system packages, review the new
release's requirements against the installed apt versions; no pip step is needed.
Only for virtual-environment mode, update dependencies as `pi` and run the
[offline tests](#offline-tests) before restarting:

```sh
cd /home/pi/RPi-TMon-MQTT &&
.venv/bin/pip install -U -r requirements.txt
```

Stop on errors. At every upgrade, stage the installed unit and set its
description under `[Unit]` to the version being installed, e.g.
`Description=Raspberry Pi host metrics over MQTT v2.3.0`. Verify that staging copy
with `sudo systemd-analyze verify "$STAGING_DIR/rpi-tmon-mqtt.service"` before
installation and run `sudo systemctl daemon-reload`. After successful dependency
installation and route checks:

```sh
sudo systemctl restart rpi-tmon-mqtt.service
sudo systemctl status rpi-tmon-mqtt.service --no-pager
sudo journalctl -u rpi-tmon-mqtt.service -b -n 100 --no-pager
```

Verify one producer, complete JSON delivery and no duplicate historical writes
as for the dedicated layout. To change dependency mode, follow
[Switch from .venv to system packages](#switch-from-venv-to-system-packages).
Keeping `.venv` does not keep its dependencies
unchanged: rollback may require reinstalling the previous reviewed requirements
while stopped, as well as restoring the previous code and approved route.

### Prepare and verify the unit

Create a staging copy in a fresh directory:

```sh
STAGING_DIR="$(mktemp -d)"
cp "$INSTALL_DIR/integrations/systemd/rpi-tmon-mqtt.service" "$STAGING_DIR/rpi-tmon-mqtt.service"
```

Fill every placeholder in that copy:

| Template setting | Replace with |
| --- | --- |
| `User=REPLACE_WITH_NON_ROOT_USER` | Your non-root service account, e.g. `rpimon` |
| `WorkingDirectory=/ABSOLUTE/PATH/TO/PROJECT` | The absolute release directory |
| First `ExecStart` argument | Keep the template's `/usr/bin/python3` for system packages; replace only this argument with absolute `INSTALL_DIR/.venv/bin/python` for a virtual environment |
| Second `ExecStart` argument | Absolute `INSTALL_DIR/RPi-TMon-MQTT.py` path |
| Path after `--config` | Absolute private configuration path |

For example, these three lines would use generic paths:

```ini
User=rpimon
WorkingDirectory=/opt/rpi-tmon-mqtt/releases/REPLACE_WITH_REVIEWED_TAG
ExecStart=/usr/bin/python3 /opt/rpi-tmon-mqtt/releases/REPLACE_WITH_REVIEWED_TAG/RPi-TMon-MQTT.py --config /var/lib/rpi-tmon-mqtt/config.json
```

For the alternative mode, replace only the first `ExecStart` argument,
`/usr/bin/python3`, with the release's absolute `.venv/bin/python` path.
Edit only the staging installation copy.

Set the description under `[Unit]` to the version being installed, for example:

```ini
Description=Raspberry Pi host metrics over MQTT v2.3.0
```

This is static text: update it at every upgrade, before verifying and installing
the staging copy, reloading systemd and restarting the service.
`systemctl status` shows it in the header as
`rpi-tmon-mqtt.service - Raspberry Pi host metrics over MQTT v2.3.0`;
systemd also uses it in the `Started`/`Stopped` journal lines. It does not
identify the running process's version; use the startup log as described in
[Check the installed version](#check-the-installed-version).

Replace the tag placeholder too. Write literal absolute paths, not shell
variables, into the unit. No virtual-environment activation or trailing `&` is
needed: `Type=simple` runs Python in the foreground with the selected interpreter.
Keep the template's `SyslogIdentifier=rpi-tmon-mqtt`, `Restart=on-failure`,
`RestartPreventExitStatus=75`, `RestartSec=5s`,
`StartLimitIntervalSec=60s` and `StartLimitBurst=5`.
Exit 75 means another instance holds the lock and must not trigger a restart
loop; see [Single-instance guard](#single-instance-guard).

`TimeoutStopSec=15s` is an example to review, not a measured Pi guarantee. It
must exceed `mqtt_shutdown_timeout_seconds` with margin for connection timeout,
network-thread termination and host/DNS delays. Do not set both deadlines equal;
systemd can forcibly kill a process that exceeds its stop deadline.

Verify the filled staging copy before installation:

```sh
sudo systemd-analyze verify "$STAGING_DIR/rpi-tmon-mqtt.service"
```

Resolve reported errors first. Syntax/path verification does not prove sensor
permissions, MQTT connectivity or end-to-end data delivery.

### Migrate without parallel producers

Before the first systemd start, inventory the previous launcher and its running
process. If it uses cron, disable **only** this producer's entry in the correct
user's crontab (including root if appropriate), leaving unrelated jobs intact:

```sh
sudo crontab -u PREVIOUS_LAUNCH_USER -e
```

Do not remove an entire crontab. Disable any other previous boot hook for this
producer as part of that reviewed migration. Stop a manual producer with Ctrl+C
or SIGTERM to its **verified exact PID**, and wait for it to exit.

The new Node-RED input must already be prepared and validated for the configured
JSON topic/schema. Quiesce the previous input/writes and switch to one approved
route feeding the unchanged historical temperature writer and new metrics
writer. Never leave old/new inputs writing temperature together. See the
[integration cutover and rollback guide](./integrations/README.md).

Confirm no old producer remains before `systemctl start`. Do not enable a
second service alongside the previous launcher. Returning to an older launcher
is a separate, deliberate migration, not an automatic consequence of uninstall.

### Manual foreground test before systemd

Before installing the unit, you can run the producer in the foreground to watch
its log and its MQTT messages through an approved client or Node-RED observer.
First complete the migration checks above: do not run this test alongside an
existing producer or enable a second temperature-writing route.

If this v2 service is already active, a manual test using the same lock path
exits immediately with an ERROR and status 75, without contacting MQTT.
Conversely, while the manual test holds the lock, the service cannot start and
does not automatically retry (its unit uses `RestartPreventExitStatus=75`).
Stop the manual test before explicitly starting the service again.

Run as the intended non-root service account inside a terminal multiplexer such
as `tmux`, so the test survives an SSH disconnection. An administrator can install
`tmux` if needed:

```sh
sudo apt-get install -y tmux
```

In the service account's terminal, start the session. Inside it, set `INSTALL_DIR`
to the absolute release directory prepared earlier and use the private
configuration path:

```sh
tmux new -s tmon
```

```sh
INSTALL_DIR="/opt/rpi-tmon-mqtt/releases/REPLACE_WITH_REVIEWED_TAG"
PYTHON="/usr/bin/python3"
cd "$INSTALL_DIR" && "$PYTHON" "$INSTALL_DIR/RPi-TMon-MQTT.py" --config /ABSOLUTE/PATH/TO/PRIVATE/config.json
```

For the home layout, use `INSTALL_DIR="/home/pi/RPi-TMon-MQTT"` and the private
`/home/pi/.config/rpi-tmon-mqtt/config.json` path. For virtual-environment mode,
set `PYTHON="$INSTALL_DIR/.venv/bin/python"` instead.

Detach with Ctrl+B then D, reattach as the same account with
`tmux attach -t tmon`, and stop with Ctrl+C (clean shutdown, same as SIGTERM).

If SSH drops without `tmux`, the producer may or may not have stopped. Reconnect
as the same account and find candidates by matching the script:

```sh
pgrep -af 'RPi-TMon-MQTT[.]py'
```

This lists candidates only: other releases may use the same interpreter.
For each candidate, inspect its owner, full command line and working directory.
Replace `REPLACE_WITH_VERIFIED_TEST_PID` below with the numeric PID, and confirm
that interpreter, script/release and `--config` path identify the manual test.
If anything is uncertain, do not signal it:

```sh
TEST_PID=REPLACE_WITH_VERIFIED_TEST_PID
ps -p "$TEST_PID" -o pid=,user=,args=
readlink -f "/proc/$TEST_PID/cwd"
```

Stop only that verified test PID, as its owner, after rechecking its identity:

```sh
kill -TERM "$TEST_PID"
```

Only if signaling succeeds, wait and check the same PID and candidate list:

```sh
sleep 20
ps -p "$TEST_PID" -o pid=,user=,args=
pgrep -af 'RPi-TMon-MQTT[.]py'
```

The default `mqtt_shutdown_timeout_seconds` (2 seconds) plus
`mqtt_connect_timeout_seconds` (5 seconds) totals 7 seconds, so 20 seconds leaves
margin. This is not a hard shutdown guarantee: DNS or host delays can take
longer. Review larger configured timeouts and increase the wait when necessary.
No row from `ps` normally means that PID exited; no `pgrep` matches returns status
1. Treat inspection errors separately, not as proof of shutdown. If a process
remains, recheck its identity (PIDs can be reused) and investigate; do not start
systemd until the test has definitely exited.

Never use `pkill python` or `killall python`: they could stop a previous producer
and interrupt the historical temperature series. Stop the manual test before
`systemctl start`, so only one producer runs.

### Install, start, verify, then enable boot startup

For a **first installation only**, after the migration checks above:

```sh
sudo test ! -e /etc/systemd/system/rpi-tmon-mqtt.service &&
sudo test ! -L /etc/systemd/system/rpi-tmon-mqtt.service &&
sudo install -o root -g root -m 0644 "$STAGING_DIR/rpi-tmon-mqtt.service" /etc/systemd/system/rpi-tmon-mqtt.service &&
sudo systemctl daemon-reload
```

If a unit of this name or its drop-ins already exists, preserve it and follow
the update procedure instead of overwriting it blindly. `daemon-reload` makes
systemd reread unit definitions; it does not start this producer.

Start first and inspect the result:

```sh
sudo systemctl start rpi-tmon-mqtt.service
sudo systemctl status rpi-tmon-mqtt.service --no-pager
sudo journalctl -u rpi-tmon-mqtt.service -b -n 100 --no-pager
```

Verify that only one producer is running and that the existing approved MQTT
client/Node-RED input receives complete JSON on the configured topic after the
initial CPU baseline. Check historical temperature and new metric writes once
per sample, with no duplicates. An `active` service alone is not proof of MQTT
delivery: the client can remain alive while retrying a failed connection.

**Only after successful verification**, enable startup at boot:

```sh
sudo systemctl enable rpi-tmon-mqtt.service
sudo systemctl is-enabled rpi-tmon-mqtt.service
```

`start` runs the service now; `enable` configures future boot startup and does
not replace the initial runtime/data checks.

### Status, logs and restart limits

These daily checks use the production
[Single-user layout (home directory)](#single-user-layout-home-directory):
service `rpi-tmon-mqtt.service`, code in `/home/pi/RPi-TMon-MQTT`, the selected
system or virtual-environment interpreter, and private configuration in
`/home/pi/.config/rpi-tmon-mqtt/config.json`. Never print the configuration or
broker credentials. If journal access is denied, use `sudo` for the log commands.

#### Service state

Inspect state and recent service messages; expect `Active: active (running)`.

```sh
systemctl status rpi-tmon-mqtt.service --no-pager
```

Check runtime state; expect `active` and exit status 0 while running.

```sh
systemctl is-active rpi-tmon-mqtt.service
```

Check boot startup; expect `enabled` after the verified installation has been
enabled. This does not prove the service is running now.

```sh
systemctl is-enabled rpi-tmon-mqtt.service
```

#### Recent and live logs

Read the last 50 records; expect startup/collection/MQTT messages without
repeated errors. Add `-b` to restrict records to the current boot.

```sh
journalctl -u rpi-tmon-mqtt.service -n 50 --no-pager
```

Follow new records; expect new events as they occur. Ctrl+C exits log following,
not the service; silence alone does not mean samples have stopped.

```sh
journalctl -u rpi-tmon-mqtt.service -f
```

Review the last hour; expect the recent connection, shutdown or error history.

```sh
journalctl -u rpi-tmon-mqtt.service --since "-1h" --no-pager
```

The template's `SyslogIdentifier=rpi-tmon-mqtt` makes journal lines show
`rpi-tmon-mqtt[PID]` instead of `python3[PID]`. Unit filters (`journalctl -u`)
keep working; filter by the identifier instead with:

```sh
journalctl -t rpi-tmon-mqtt -n 50 --no-pager
```

#### Check the installed version

For a quick view of the unit's static description:

```sh
systemctl status rpi-tmon-mqtt.service --no-pager
```

Expect the header
`rpi-tmon-mqtt.service - Raspberry Pi host metrics over MQTT v2.3.0`.
This description must be updated at every upgrade; it is not runtime version
detection. The authoritative version of the running process is its startup log
line (`RPi-TMon-MQTT vX.Y.Z starting ...`); `--version` checks the installed files.

For the single-user layout with system packages:

```sh
/usr/bin/python3 /home/pi/RPi-TMon-MQTT/RPi-TMon-MQTT.py --version
sudo journalctl -t rpi-tmon-mqtt -g " starting " -n 1 --no-pager
```

Expect `RPi-TMon-MQTT 2.3.0` on stdout and the latest startup line containing
`RPi-TMon-MQTT v2.3.0 starting (Python ...`, the Paho version and the absolute
private configuration path. For a virtual environment, substitute
`/home/pi/RPi-TMon-MQTT/.venv/bin/python` in the first command.
The command identifies installed code without starting a producer; the journal
identifies the version used at that startup. After updating, check that the
startup record is from the new restart, not an older invocation.

For an already installed v2.2.0 service, changing only the description does not
require a restart. Copy the installed unit to a fresh staging directory, preserving
all other settings, then edit only its description under `[Unit]` to
`Description=Raspberry Pi host metrics over MQTT v2.2.0`:

```sh
STAGING_DIR="$(mktemp -d)"
sudo cp /etc/systemd/system/rpi-tmon-mqtt.service "$STAGING_DIR/rpi-tmon-mqtt.service"
```

After editing that staging copy, verify and install it, then reload systemd:

```sh
sudo systemd-analyze verify "$STAGING_DIR/rpi-tmon-mqtt.service" &&
sudo install -o root -g root -m 0644 "$STAGING_DIR/rpi-tmon-mqtt.service" /etc/systemd/system/rpi-tmon-mqtt.service &&
sudo systemctl daemon-reload
```

Stop on any error. No service restart is needed for this description-only change;
the running process and its startup record remain unchanged.

Normal startup also includes `MQTT: connected` when the broker accepts the connection
and `Collection: initial CPU baseline; skipping host sample` for the first CPU
reading. The baseline is not an error; a later valid reading produces a sample.
An `active` service does **not** prove MQTT delivery: the client can remain alive
while retrying a connection. Check the approved Node-RED input and database too.

- `Configuration:` means missing/unreadable JSON or invalid settings; startup
  exits nonzero. Check the configured path, service-user access and schema
  privately, without dumping credentials.
- `Collection:` means sensor, RAM, CPU counters or sample-time trouble. The
  first CPU baseline is expected; invalid samples are skipped, not filled with
  zero or published partially.
- `MQTT:` identifies connection/backoff, loss, saturation/drop and disconnect
  events. Check broker reachability, ACL and topic privately. Use an appropriate
  `log_level` (normally `INFO`) when diagnosing.

#### Controlled restart, stop and start

Restart after a reviewed change; expect a clean stop followed by one running
producer. Recheck service state, logs and data delivery afterward.

```sh
sudo systemctl restart rpi-tmon-mqtt.service
```

Stop before maintenance or a foreground test; expect `inactive` and the producer
PID to have exited. systemd waits for shutdown up to `TimeoutStopSec`, then can
forcibly terminate the process. If stopping fails, investigate before proceeding.

```sh
sudo systemctl stop rpi-tmon-mqtt.service
```

Start only after confirming no other producer remains; expect `active` and one
producer, then verify MQTT/database arrival.

```sh
sudo systemctl start rpi-tmon-mqtt.service
```

#### One producer only

List producer candidates; while the service is running, expect exactly one row
with the intended interpreter, script and absolute `--config` path above.

```sh
pgrep -af "RPi-TMon-MQTT.py"
```

Read systemd's main PID; expect a nonzero PID matching that single row.
`0` means there is no current main process, not a healthy running producer.

```sh
systemctl show -p MainPID --value rpi-tmon-mqtt.service
```

Never launch a manual copy while the service is active. For a foreground test,
first use the stop command above and verify exit, then follow
[Manual foreground test before systemd](#manual-foreground-test-before-systemd).
Stop that test and verify it has exited before using the start command above.
Never use `pkill python` or `killall python`; inspect exact process identities.

#### InfluxDB 2.x data arrival

In **Data Explorer -> Script Editor**, select **View Raw Data** to inspect these
read-only Flux results. Replace `YOUR_BUCKET` with the existing bucket.
The repository does not confirm the historical temperature measurement/field:
`CPU-Temp`/`value` below is the requested example, not a new schema definition.
Use the inventoried historical identity and tag/field filters if different;
do not change the writer or Grafana query to fit the example.

Count historical temperature points per minute; expect about 30 per complete
minute at the default 2-second interval, per selected field/tag series.
Roughly twice that suggests two producers or duplicate writing routes; partial
minutes at the window edges are normal, and dropped samples can lower counts.
This query selects all fields in the measurement; if there are multiple fields
or hosts, filter to the confirmed temperature field (for example `value`) and
host tags before counting. Same-timestamp upserts can hide duplicate writes.

```flux
from(bucket: "YOUR_BUCKET")
  |> range(start: -10m)
  |> filter(fn: (r) => r._measurement == "CPU-Temp")
  |> aggregateWindow(every: 1m, fn: count, createEmpty: false)
```

Inspect the latest RAM percentage points; expect up to five recent values for
each host with millisecond sample times matching the corresponding MQTT
`sampled_at`, not ingestion or rounded window times. The string timestamp may
omit trailing fractional zeros; its instant must still match to the millisecond.
Filter to the intended `host` if the bucket contains multiple hosts.

```flux
from(bucket: "YOUR_BUCKET")
  |> range(start: -10m)
  |> filter(fn: (r) => r._measurement == "host_metrics_v1" and r._field == "ram_used_pct")
  |> map(fn: (r) => ({r with t: string(v: r._time)}))
  |> keep(columns: ["t", "_value", "host"])
  |> sort(columns: ["t"], desc: true)
  |> limit(n: 5)
```

#### Node-RED rejects and flow context

If Debug shows `Rejected host metrics`, read the reason in the message; rejected
samples must not reach either writer. After a Node-RED restart, check
**Context Data -> Flow** on the Function's tab for `host_metrics_host_id`,
`host_metrics_topic`, `legacy_temperature_topic` and
`legacy_temperature_payload_type`. Expect all four reviewed string values;
memory context may have been cleared. Follow
[Add the Function and initialize flow context](./integrations/README.md#2-add-the-function-and-initialize-flow-context)
to initialize them, rather than changing the validator or assuming persistence.

#### Symptom -> First check

| Symptom | First check |
| --- | --- |
| No data in InfluxDB | Check service/logs, approved MQTT input, Node-RED rejects and writer errors, then the bucket, measurement, field and host filters. `active` alone is insufficient. |
| Restart loop or `start-limit-hit` | Read startup errors and correct the cause; then use `reset-failed` below and the controlled restart above. |
| Double temperature rate | Compare the producer list with `MainPID` and check for two inputs/writing routes; account for partial windows and per-series counts. |
| Node-RED reject | Read the Debug reason and verify all four Flow context keys using the linked initialization procedure. |

Repeated startup failure can reach the template's five-starts-in-60-seconds
limit. **Correct the underlying cause first**, reverify/reload the unit if it
changed, then clear the failed/rate-limit state; expect the limit to be reset,
not the service to be started:

```sh
sudo systemctl reset-failed rpi-tmon-mqtt.service
```

Use the controlled restart above and recheck state, logs and data.
Do not repeatedly reset the limit to hide an unresolved startup error.

### Update to another reviewed release

The following procedure keeps separate `/opt` code releases and, when selected,
per-release virtual environments. System packages are shared across releases.
For an in-place home-directory installation, use
[Update the single-user installation](#update-the-single-user-installation).

- Record the current tag/commit, release directory, unit (including any
   drop-ins), enabled state and private configuration path/ownership/mode.
   Keep the old release and any `.venv`. Preserve unit and configuration backups
   in an administrator-controlled private location outside Git.
- Repeat release preparation with a different reviewed tag and **new** directory;
   for virtual-environment mode, create its `.venv` there, never over the active
   installation. For system packages, compare installed apt versions with the
   new release's requirements and run tests; no per-release pip step is needed.
- Review schema, topic, CLI and dependency changes and prepare the matching
   Node-RED input before cutover. Reuse existing configuration only if compatible;
   otherwise prepare a separate private versioned file with noclobber and fill
   it privately. Never copy a template over the real JSON.
- Prepare a new staging unit pointing to the new interpreter/script and
   appropriate absolute `--config`. Set its description under `[Unit]` to the
   version being installed, e.g.
   `Description=Raspberry Pi host metrics over MQTT v2.3.0`, before
   `systemd-analyze verify`, installation, daemon reload and startup.
   Preserve a known-good previous unit.
#### 1. Stop and verify producer exit

```sh
sudo systemctl stop rpi-tmon-mqtt.service
```

Manually verify that the service is inactive and the producer's verified PID
has exited. If stopping fails or any producer remains, do not proceed.

#### 2. Switch and verify the Node-RED route

Quiesce pending writes, disable the previous input and select the reviewed
input matching the new topic/schema. Manually verify that **only one route**
can write historical temperature. Do not proceed if this check fails.

#### 3. Install the unit and start

Only after both manual checks succeed:

```sh
sudo install -o root -g root -m 0644 "$STAGING_DIR/rpi-tmon-mqtt.service" /etc/systemd/system/rpi-tmon-mqtt.service &&
sudo systemctl daemon-reload &&
sudo systemctl start rpi-tmon-mqtt.service
```

An error stops this chain. Only after it succeeds, inspect status and logs:

```sh
sudo systemctl status rpi-tmon-mqtt.service --no-pager
sudo journalctl -u rpi-tmon-mqtt.service -b -n 100 --no-pager
```

Verify single-process operation, configured-topic arrival, schema, historical
temperature identity/type, new point times and absence of duplicate writes.
Do not delete the previous release, unit backup or private settings until the
update has been accepted.

#### Switch from .venv to system packages

For an existing installation, first install the apt packages and compare their
upstream versions with the reviewed release's requirements:

```sh
sudo apt install python3-paho-mqtt &&
apt-cache policy python3-paho-mqtt
```

Stop on installation errors or incompatible versions. Run the offline tests with
`/usr/bin/python3`, not the old `.venv`. Preserve a known-good unit and environment
for rollback. Prepare and verify a staging unit as above, changing the first
`ExecStart` argument to `/usr/bin/python3`; keep `User`, `WorkingDirectory`, script
and private `--config` unchanged. For the home layout, the resulting line is the
one in [Single-user layout](#single-user-layout-home-directory).
Set the staging copy's description under `[Unit]` to the version being installed,
e.g. `Description=Raspberry Pi host metrics over MQTT v2.3.0`, before verification,
installation, daemon reload and restart.

After installing that verified unit copy (and reviewing any interpreter override
in drop-ins), reload and restart:

```sh
sudo systemctl daemon-reload &&
sudo systemctl restart rpi-tmon-mqtt.service
```

Perform the [operational checks](#status-logs-and-restart-limits), including
`MainPID`/command-line verification that the service uses `/usr/bin/python3`,
complete MQTT delivery and single historical writes. Only after successful
verification and acceptance, remove the old installation's `.venv` if no other
launcher needs it; never remove private configuration or code with it.

### Roll back

For a previous systemd installation, prepare the saved unit with paths to the
retained previous release, any `.venv` and private configuration. System-package
updates are host-wide: restoring old code does not restore old libraries, so
verify compatibility with the installed packages before restarting. Set
`PREVIOUS_UNIT_FILE` to its absolute location and check the old version's
CLI/configuration behavior rather than assuming it supports new flags.
In the saved staging unit, set the description under `[Unit]` to the version
being restored (e.g. `Description=Raspberry Pi host metrics over MQTT v2.2.0`
when restoring v2.2.0), then run `systemd-analyze verify` on that filled copy
and resolve errors before installation, daemon reload and startup.

#### 1. Stop and verify producer exit

```sh
sudo systemctl stop rpi-tmon-mqtt.service
```

Manually verify that the service is inactive and the producer's verified PID
has exited. If stopping fails or any producer remains, do not proceed.

#### 2. Restore and verify the Node-RED route

Quiesce pending writes, disable the new input and restore the previous input
matching the old topic/schema. Manually verify that **only one route** can
write historical temperature. Do not proceed if this check fails.

#### 3. Restore the unit and start

After both manual checks succeed, restore any changed private configuration
from its backup with original ownership/mode while stopped; never use
documentation placeholders. Restore reviewed previous drop-ins separately
before reloading systemd. Then run:

```sh
sudo install -o root -g root -m 0644 "$PREVIOUS_UNIT_FILE" /etc/systemd/system/rpi-tmon-mqtt.service &&
sudo systemctl daemon-reload &&
sudo systemctl start rpi-tmon-mqtt.service
```

An error stops this chain. Only after it succeeds, inspect status and logs:

```sh
sudo systemctl status rpi-tmon-mqtt.service --no-pager
sudo journalctl -u rpi-tmon-mqtt.service -b -n 100 --no-pager
```

Verify data arrival and original series identity;
do not delete historical data or perform an InfluxDB migration.

If there was no previous systemd unit, restoration of the old launcher follows
the [migration procedure](#migrate-without-parallel-producers), in reverse, only
after the new service has been stopped/disabled. Never reactivate it in parallel.

### Uninstall only the service

```sh
sudo systemctl disable --now rpi-tmon-mqtt.service &&
sudo rm -- /etc/systemd/system/rpi-tmon-mqtt.service &&
sudo systemctl daemon-reload
```

If `disable --now` fails, the unit is not removed and reloading is not attempted.
Correct the failure before continuing. `disable --now` stops the service and
removes its boot enablement. Remove only
this custom unit file: do **not** automatically delete configuration, source
releases, `.venv`, backups or historical database data. Inventory any packaged
unit/drop-ins beforehand; removing an override must not unintentionally expose
another launcher. Do not remove other units or directories as cleanup.

Uninstalling the service does not authorize or automatically restore an older
startup method. Any such return requires a separate reviewed migration with
the matching Node-RED input and no second producer.

## Integration checks before activation

The integration instructions describe a proposed configuration, not a verified
live installation. Before activation, confirm sensor access, host CPU/RAM
collection and shutdown timing on the Raspberry Pi, then check the database
mapping and timestamp precision below.

### Node-RED before and after

**Before: scalar temperature on the legacy topic**

```mermaid
flowchart LR
    P0["Previous scalar-temperature producer"] --> B0["Existing MQTT broker"]
    B0 --> M0["Existing MQTT In: legacy topic"]
    M0 --> T0["Existing scalar-temperature chain"]
    T0 --> W0["Existing InfluxDB temperature writer: historical series"]
```

Text connections: previous producer -> existing broker -> legacy MQTT In ->
first scalar-temperature node -> remaining unchanged chain -> historical writer.

**After: one complete JSON input, two Function outputs**

```mermaid
flowchart LR
    P1["New complete-JSON producer"] --> B1["Same MQTT broker"]
    B1 --> M1["New MQTT In: configured JSON topic"]
    M1 --> F["New validation Function: two outputs"]
    F -->|"Output 1: JSON cpu_temp_c to scalar"| T1["Same scalar entry and conversions: original topic/type"]
    T1 --> W1["Same InfluxDB temperature writer: same series/type"]
    F -->|"Output 2: CPU and RAM with sampled_at"| I1["New influxdb batch: host_metrics_v1 without cpu_temp_c"]
    F -.->|"node.error event"| C1["Dedicated Catch"]
    C1 --> D1["Rejected-message Debug"]
    OLD["Old MQTT In retained for rollback: no writer connection"]
```

Text connections: new producer -> same broker -> new MQTT In -> validation
Function. **Temperature mapping:** JSON `cpu_temp_c` -> scalar in the confirmed
entry-node type -> the existing scalar/conversion chain -> existing InfluxDB
writer. Bucket, measurement, field, tag keys/values and stored value type remain
unchanged. Output 2 -> a new `influxdb batch` node using the
existing InfluxDB connection and the original `sampled_at` point time.
Do **not** add `cpu_temp_c` to `host_metrics_v1`: temperature stays exclusively
in its historical series.
The Function's error event goes to a scoped Catch -> Debug; this is **not**
a third Function output.

The old MQTT In is kept, but disabled or with its temperature-chain wire removed
after cutover. Never connect both old and new routes to that chain at once.
No historical bucket, measurement, field, tag or field type is changed.

Follow the [manual editor instructions](./integrations/README.md#recreate-the-flow-manually-in-the-editor)
to add nodes individually, initialize the four flow-context values, reuse the
broker/database configuration nodes, inspect rejects and check millisecond
timestamps. Do not import a template or replace the complete existing flow.

Acceptance requires new temperature points to appear with the **current Grafana
temperature query unchanged**, in the same series and without double writes.
The real mapping remains unverified: **confirm it on the target installation
before activation**.
See the [acceptance checks](./integrations/README.md#acceptance-checks-before-deployment).

The [integration guide](./integrations/README.md) covers the two-output Node-RED
adapter, historical temperature writer, host-metrics mapping, Flux queries and
cutover/rollback without duplicate writes. Historical temperature measurement,
field, tags and type must be inventoried before activation.
The Node-RED adapter fails closed until its legacy route and scalar type are
explicitly configured. It does not invent a temperature measurement or move
temperature into the new host measurement.

Before activation, verify the installed InfluxDB node's API/precision and the
end-to-end millisecond timestamp mapping using an approved isolated test
destination. This real integration remains unverified; synthetic tests are not
evidence of database delivery.
No InfluxDB migration or Telegraf installation is involved.

## Offline tests

From the project directory, with the selected dependencies installed, test using
the same interpreter as the service. For system packages:

```sh
/usr/bin/python3 -m unittest discover -s tests -v
```

For virtual-environment mode:

```sh
.venv/bin/python -m unittest discover -s tests -v
```

In either mode, also run:

```sh
node --test tests/test_node_red.cjs
git diff --check
```

Python tests use synthetic snapshots, clocks, configuration files, temporary
temperature files and mock MQTT clients. They do not start the producer, open
the real Pi JSON, contact a broker or read container `/proc` as host evidence. They cover one
complete publish per valid sample, default/custom cadence, first sample/reset,
invalid reads, zero keepalive, paths from another directory, bounded in-flight
messages, loss/reconnect without replay, and normal/forced shutdown.
Single-instance tests use temporary lock paths and mocked process listings;
a helper subprocess verifies kernel lock release on termination. They cover
contention before MQTT client creation, descriptor lifetime, symlink/unopenable
paths, and nonblocking warnings for legacy producers.
PID-list cases include timeout/sudo/bash wrappers, editors and grep/pgrep
searches, other Python producers, the current PID and its full ancestor chain.
Version tests check the source header and README title against the single
version constant, `--version` output/early exit, and the startup line before
configuration validation or lock refusal without exposing configuration values.
Temperature tests cover integer/decimal millidegrees, surrounding whitespace,
missing/unreadable files and non-numeric content, including log/drop/continue
behavior and CPU baseline preservation. The unreadable-file case is skipped
with a reason if the test account can bypass file permissions.

Installer tests launch Bash only with `RPI_TMON_TEST_ROOT` pointing at an
isolated temporary tree. All system paths are prefixed with that root; sudo
privileged steps run directly against stub commands. Stubs record arguments
outside the fake-root tree and simulate service/process/journal/package state.
The broker result is scripted only under this test root; there is no network or
live service activity. Real Bash, tar and the selected Python interpreter are
used. Staging-selection tests include the real program modules and a deliberately
failing installer module that must be excluded. Parent-only and group-wide
SIGINT/SIGHUP/SIGTERM tests use an installer process group isolated from the test
runner and record child process groups and I/O. EIO/EPIPE, double-failure state,
pre-cutover cancellation, early reporting and SSH confirmation/input-consumption
tests exercise recovery without touching live services or real SSH details.
Never set the test-root variable for an actual installation.

Node.js tests use its built-in runner (18+; 22 exercised). They check exact
schema, retained/invalid input rejection, both routes, synthetic legacy type/
mapping preservation and millisecond `Date` output. They do not verify a running
InfluxDB node, actual legacy series or database write. Before activation, verify
real Pi behavior, Flux/Grafana integration and the timestamp round-trip; these
remain unverified by the offline tests.

## License

Copyright (C) 2022 Alessio Rossini alessior@live.com.
Distributed under the GNU General Public License, version 3 or later, as
stated in the script. See [LICENSE](./LICENSE).
