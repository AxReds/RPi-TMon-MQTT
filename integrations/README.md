# Integration and service drafts (not activated)

These files change no live Node-RED, InfluxDB, Grafana, Docker, cron or Pi service.
No credentials are included. No InfluxDB migration is part of the cutover.

## One MQTT input, two database routes

The producer sends only complete JSON on its configured `topic`. On the Pi the
planned input is `thereds-dev/host-metrics/v1`, with measured `host_id=thereds-dev`.
The producer does not publish to `thereds-dev/CPU-Temp` as well.

The `v1` suffix is the message schema version (`schema_version`), not the script version; see [Schema version and script version](../README.md#schema-version-and-script-version).

See the [before/after diagrams and text connections](../README.md#node-red-before-and-after).

## Recreate the flow manually in the editor

These are instructions for a later authorized operator, not changes performed
on the live editor by this preparation task. **Do not import/export a template,
replace the whole flow or export credentials.** Add nodes individually beside
the existing temperature chain, on the same flow tab where ordinary wires can
reach its entry node. Keep new writer connections detached during preparation;
do not disable or replace the whole existing tab.

First privately inventory the old MQTT input, its broker configuration, the
first chain node accepting a scalar, and the writer's bucket, measurement,
field, tag keys/values and type. Preserve the old input node and its settings.
If the chain entry or old scalar type is uncertain, stop and review with Scout.

### Nodes to add or reuse

| Node | Add or reuse | Editor connection |
| --- | --- | --- |
| JSON-topic `MQTT In` | Add; select the existing broker configuration | MQTT In -> new Function |
| Validation `Function` | Add with two outputs; reuse the repository's Function body | Output 1 -> existing scalar entry at cutover; output 2 -> new batch node |
| Context-initialization `Inject` | Add; trigger only, no metrics | Inject -> context Change |
| Context `Change` | Add with four flow-context rules | No connection to the Function or writers; it sets shared flow context |
| Temperature chain and writer | Reuse unchanged, beginning at its first scalar-accepting node | Function output 1 -> that entry, not a rebuilt writer |
| `influxdb batch` | Add; select the existing compatible InfluxDB configuration | Function output 2 -> batch |
| Validation `Catch` | Add, scoped only to the new Function | Catch -> rejection Debug |
| `Debug` nodes | Add separate scalar, batch and rejection observers | During preparation: output 1 -> scalar Debug, output 2 -> batch Debug; Catch -> rejection Debug |
| Legacy `MQTT In` | Keep for rollback; reuse its original broker/topic settings | After cutover: disabled or no outgoing temperature-chain wire |

Do not edit a shared broker/database configuration to change credentials or the
historical writer's destination. Reusing a configuration means selecting it in
the new node's dropdown, not adding a duplicate or exporting its contents.

### 1. Add the MQTT input

Drag `MQTT In` from the palette. Select the **existing broker** in its Server/
Broker dropdown without editing that shared configuration. Enter the producer's
configured new `topic` (planned Pi value `thereds-dev/host-metrics/v1`) and QoS 0.
Use UTF-8 string output where available so malformed JSON reaches the Function's
validation/Catch rather than being silently lost upstream. The Function also
accepts Buffers or already-parsed objects.

Preserve `msg.topic` and `msg.retain`; do not strip retained metadata before
validation. Wire this node only to the new Function. Initially keep Function
outputs on Debug observers, not database writers.

### 2. Add the Function and initialize flow context

Drag a `Function` node. In its properties set **Outputs = 2** (the Setup tab
on versions that place it there). Open
[validate-host-metrics.js](./node-red/validate-host-metrics.js) in the repository
and paste its complete existing body into the Function/On Message editor.
Do not add `module.exports`, change its return shape or invent another output.

The Function reads four **flow**, not `msg` or global, context properties.
To set them without changing its code:

1. On the **same tab as the Function**, add an Inject named `Initialize host metrics`.
2. Add a Change named `Host metrics context`, wired from that Inject.
3. Add four **Set** rules. Choose `flow` as the target scope and the property
   names below; choose **string** as the value type for every rule.
4. Do not wire this Change to the Function or either writer: the Inject's
   timestamp is only a trigger, not a valid metrics payload.
5. After an authorized save of only the modified nodes, click the Inject button
   before enabling the new writing route. Inspect the sidebar's Context Data
   flow view to confirm all four properties; the sidebar is for inspection,
   not the setup mechanism.

Set these non-secret values after inventory:

| Flow key | Value |
| --- | --- |
| `host_metrics_host_id` | Expected producer `host_id`; planned Pi value `thereds-dev` |
| `host_metrics_topic` | Expected configured topic; planned Pi value `thereds-dev/host-metrics/v1` |
| `legacy_temperature_topic` | Exact former topic used by the historical temperature chain |
| `legacy_temperature_payload_type` | Confirmed scalar type at the selected existing entry: the string `number` or `string` |

For example, the Change rules set `flow.host_metrics_host_id` to a string such
as `thereds-dev`, and `flow.legacy_temperature_payload_type` to the **literal
string** `number`, not a numeric value. Match host/topic to the producer's
settings privately; these IDs/topics are not broker credentials.

Memory flow context may be cleared by a Node-RED restart. Configure the Inject's
**inject once after a short startup delay** option if desired, and still click it
manually before cutover. Early messages arriving before initialization are
rejected visibly, not replayed. Do not change global context-storage settings or
assume the values survived a restart. Avoid a full-flow replacement/restart;
any editor deployment is a separate authorized operation.

The Function fails closed if any route/type setting is missing. It validates
the exact ten-key JSON, schema version 1, expected host/topic, finite numeric
temperature/metrics, 0..100 percentages, CPU sum, safe-integer nonnegative bytes,
RAM consistency and a real UTC calendar timestamp with exactly three millisecond
digits. Buffers, JSON text and already-parsed objects are accepted.

### 3. Reuse the scalar temperature entry and writer

The mapping is **JSON `cpu_temp_c` -> value scalar -> existing scalar/conversion
chain -> existing InfluxDB writer**. It does not create a new temperature
measurement, field or writer.

Output 1 is a scalar `cpu_temp_c` converted to the **confirmed entry-node type**.
Its internal `msg.topic` is restored to `legacy_temperature_topic`, so legacy
topic-derived tags/fields see the same value as before. This is internal routing,
not a second MQTT publication. Do not add an MQTT output to the old topic.

Do not change the historical writer's measurement, field names, tag keys/values,
numeric conversion, field type, bucket, or existing timestamp behavior. No new
temperature field is added to `host_metrics_v1`. Do not rename a historical
measurement or reingest past temperature values.

Trace the old input's wire to the **first existing node that accepts the scalar**,
including any existing conversion before the writer. During authorized cutover,
remove the old input's connection and attach Function output 1 to that same
entry. Leave all subsequent wires/nodes intact. Do not bypass a needed converter,
connect JSON directly to the writer, or rebuild the writer with guessed fields.

**Historical mapping is not present in this repository. Check with Scout:**
record the actual measurement, field, tags and field type, plus the old MQTT
input's parsing/conversion and any `msg.topic` dependencies. Confirm scalar
output compatibility before wiring to that unchanged chain. Tests use a synthetic
legacy writer to prove adapter preservation; they cannot verify the Pi's real
schema. If the chain has additional metadata requirements, adapt only the
isolated adapter after that inventory, not the live writer by guesswork.
**Scout must confirm this real mapping before deployment is authorized.**

### 4. Add the batch writer and dedicated rejection observer

Drag an `influxdb batch` node from the installed palette, not an ordinary
`influxdb out` node. Select the **existing compatible InfluxDB configuration**
without changing its credentials/protocol or the historical writer. For the
reviewed InfluxDB 2.x proposal, select bucket `ax_multipurpose_db` on the new
node where its installed version supports this, and wire Function output 2 to it
only after validation and authorization.

If the batch node is unavailable, the shared connection is incompatible, or
selecting its destination would alter the historical bucket, stop for review
with the owner/Scout. Do not install/upgrade nodes or modify a shared connection
on the live instance as part of these instructions.

Add a Catch named `Host metrics rejects`. In its error scope select **only the
new validation Function**, then wire Catch to a dedicated Debug named
`Rejected host metrics`. Show `msg.error` and, when needed, the complete synthetic
message to inspect its topic/source. The Function calls `node.error(..., msg)`
and returns `null` for bad input: neither normal output fires.

Use an isolated Inject with synthetic metrics to try `schema_version=2`,
a mismatched host/topic, or `msg.retain=true`. Expect one Catch diagnostic and
no writer output. Never paste credentials into test payloads or export Debug
records containing private data. Observe MQTT/batch node status as well; their
connection/write errors are not automatically covered by this Function-scoped
Catch and need separate scoped diagnostics if troubleshooting them.

Output 2 proposes this batch-node point:

```js
[{
    measurement: "host_metrics_v1",
    tags: {host: "thereds-dev"},
    fields: {
        cpu_busy_pct: 70,
        cpu_iowait_pct: 10,
        ram_total_bytes: 1024000,
        ram_available_bytes: 256000,
        ram_used_bytes: 768000,
        ram_used_pct: 75
    },
    timestamp: new Date("2026-12-12T02:00:02.123Z")
}]
```

Only `host` is a tag; the six metrics are numeric fields. Neither `sampled_at`
nor `schema_version` is a tag or field. `sampled_at` supplies the point time,
never `Date.now()` or ingestion time.
Do **not** add `cpu_temp_c` to `host_metrics_v1`; only output 1 may write
temperature, through the unchanged historical chain.

**End-to-end precision is NOT confirmed; pass to Scout:** identify the installed
`node-red-contrib-influxdb` version, batch-node API and InfluxDB 2.x precision
setting. The candidate timestamp is a JavaScript `Date` (epoch milliseconds).
Confirm whether that version expects a `Date` or epoch-ms number and configure
millisecond write precision where supported. Write a synthetic sample to an
approved isolated test destination and read it back: `_time` must equal
`2026-12-12T02:00:02.123Z` exactly. Never use production infrastructure for this
preparation test. JavaScript tests verify `Date.getTime()` only, not a database.

### Verify millisecond timestamps without historical test writes

1. Use an already-approved isolated test destination through a compatible
   existing InfluxDB connection. Select the test bucket on the new batch node
   without changing the shared configuration or historical writer. If this is
   impossible, stop for Scout/owner review rather than writing test data to the
   production bucket.
2. Add a temporary Inject named `Synthetic millisecond sample`. Set `msg.payload`
   to a complete JSON object based on the
   [contract example](../README.md#complete-json-contract), with `host` matching
   `host_metrics_host_id` and `sampled_at` equal to
   `2026-12-12T02:00:02.123Z`. Set `msg.topic` to `host_metrics_topic` as a string
   and `msg.retain` to boolean `false`. Use a test instant within the destination's
   retention; adjust the query range below if using another instant.
3. Wire this Inject to the validation Function. Keep output 1 on scalar Debug
   **only**, disconnected from the historical writer. Output 2 goes to batch
   Debug and the approved test batch destination. No synthetic temperature
   value may enter the real historical series.
4. Inspect output 2's point and original millisecond `Date` value. Check the
   installed batch-node API/precision with Scout; select millisecond precision
   where supported, never substitute ingestion time or an ambiguously scaled
   epoch value.
5. Read back raw points, without `aggregateWindow` or timestamp rewriting:

```flux
from(bucket: "REPLACE_WITH_APPROVED_TEST_BUCKET")
  |> range(start: 2026-12-12T02:00:02Z, stop: 2026-12-12T02:00:03Z)
  |> filter(fn: (r) =>
    r._measurement == "host_metrics_v1" and
    r.host == "REPLACE_WITH_EXPECTED_HOST")
  |> keep(columns: ["_time", "_field", "_value", "host"])
```

Every numeric field must have `_time` equal to the original
`2026-12-12T02:00:02.123Z`. A display of `.123000000Z` is the same instant;
`.000Z`, a seconds/microseconds scaling error or arrival time is not acceptable.
This end-to-end check is **not performed or confirmed by this documentation**.
Remove/disable the temporary test Inject and detach the test write route before
cutover; never replay its messages into production.

### 5. Switch inputs and roll back without double writing

**Before switching:** initialize context, validate both Debug outputs and rejects,
confirm the real historical mapping and timestamp behavior with Scout, and
prepare the new input for the producer's topic. Keep the old input/chain intact
until the maintenance window. Nothing in this guide authorizes a live deployment.

**Authorized cutover:**

1. Stop the old producer and manually verify its exit using the
   [service cutover procedure](../README.md#update-to-another-reviewed-release).
   Quiesce pending writes before changing input routes.
2. Keep the old MQTT In node and its broker/topic/parsing settings for rollback,
   but disable it or remove **all direct/indirect paths** from it to the
   temperature chain. Do not delete the chain or writer.
3. Connect Function output 1 to the recorded first scalar-accepting entry.
   Connect output 2 to the new batch writer with its reviewed destination.
   Debug observers may remain as passive branches; they must not forward another
   copy to either writer.
4. Inspect all paths, including any Link nodes: exactly one authorized path may
   feed historical temperature. The old MQTT In must not be attached to that
   writer after cutover. Apply only the reviewed modified nodes when authorized,
   not an imported replacement/full-flow restart, and initialize context again
   if needed.
5. Only after that manual route check, start the matching producer. Verify one
   scalar forwarding and one host batch point per valid JSON sample.

**Rollback:**

1. Stop the new producer and verify exit. Disconnect/disable the new MQTT In
   and both Function writing routes; quiesce pending writes before reconnecting
   anything. Keep the new nodes for investigation, without writer access.
2. Reconnect the preserved old MQTT In to its original scalar entry, leaving the
   historical chain, bucket, measurement, field, tags and stored type unchanged.
   Verify only that old route can write temperature; the new batch route stays
   inactive. Review old retained-message behavior and do not replay captured data.
3. Only after that manual check, restore/start the previous producer/version and
   configuration using the [service rollback procedure](../README.md#roll-back).
   Confirm the old input receives fresh scalar values and the unchanged Grafana
   query still returns the historical series. Never enable both inputs together.

### Acceptance checks before deployment

**Pre-deployment gate:** Scout must confirm the actual scalar entry/type and
historical bucket, measurement, field, tag keys/values and stored value type.
The repository has no confirmed real mapping; synthetic adapter tests are not
enough to authorize deployment. Confirm the new point timestamp separately with
the isolated millisecond test above.

**Acceptance after a separately authorized cutover:**

- Open the existing Grafana temperature panel and use its **current query
  unchanged**, selecting a time range covering the cutover. New live temperature
  points must appear in that same historical series. Do not change its bucket,
  measurement/field filters, tag selection, type conversion or query to make a
  new series appear compatible. The draft temperature Flux file is not a
  replacement acceptance query.
- Compare new timestamps/values with the scalar output entering the existing
  chain. Preserve the recorded historical writer identity/type and check that
  one valid JSON sample causes only one temperature forwarding/write.
- Inspect the old input's disconnected state and all writer paths. A normal
  graph alone cannot prove no double writing: aggregation or same-point upserts
  can hide duplicates. Use passive Debug/write diagnostics to count forwarding,
  without adding another writing route.
- Verify host points contain the six CPU/RAM fields, `host` as the only tag,
  correct sample times, and **no `cpu_temp_c`**. Observe dedicated Catch errors;
  rejected samples must not reach either writer.

If a check fails, stop and review/roll back; do not modify the historical query
or writer to hide a mapping mismatch. These acceptance checks have not been
run against the Pi, Grafana or InfluxDB in this task.

## Flux / Grafana drafts

- [cpu-iowait.flux](./queries/cpu-iowait.flux): CPU busy/I/O wait, 0..100%.
- [ram.flux](./queries/ram.flux): total/available/used GiB and used percent.
- [temperature.flux](./queries/temperature.flux): placeholders for the
  **existing** temperature bucket/measurement/field; retain its actual tag filters
  and field type, do not switch to a new temperature series.

New host queries use the existing bucket proposal `ax_multipurpose_db`,
measurement `host_metrics_v1`, host `thereds-dev` and 2-second windows.
Adjust the host filter to the reviewed `host_id` if different. For Grafana
replace the last-hour range with `v.timeRangeStart`/`v.timeRangeStop` and use
`v.windowPeriod` as appropriate. Do not fill dropped/invalid samples with zero.
The temperature query cannot be finalized until the historical schema inventory.
Flux availability, retention, types and panel units are not verified.
For Scout's precision check, query raw points before `aggregateWindow`:
windowed chart timestamps are deliberately aligned to windows and cannot prove
the original sample's millisecond precision.

## systemd example, not installed

[rpi-tmon-mqtt.service](./systemd/rpi-tmon-mqtt.service) is a template, not proof
of the current launcher. Replace the non-root user, script path and private
`--config` path. The template defaults to `/usr/bin/python3` for system packages;
for the alternative virtual-environment
[dependency mode](../README.md#prerequisites-and-environment), replace only the
first `ExecStart` argument with the installation's absolute `.venv/bin/python`.
In a staging copy, set the description under `[Unit]` to the version being
installed, e.g. `Description=Raspberry Pi host metrics over MQTT v2.3.0`, on first
installation and at every upgrade, including the single-user layout. Do this
before `systemd-analyze verify`, installation, `systemctl daemon-reload` and
startup/restart; follow [Prepare and verify the unit](../README.md#prepare-and-verify-the-unit).
The description is static text, shown in the `systemctl status` header as
`rpi-tmon-mqtt.service - Raspberry Pi host metrics over MQTT v2.3.0` and in
systemd's `Started`/`Stopped` journal lines; it must be updated at every upgrade.
The authoritative running-process version is the startup log line
(`RPi-TMon-MQTT vX.Y.Z starting ...`), for example:

```sh
sudo journalctl -t rpi-tmon-mqtt -g " starting " -n 1 --no-pager
```

Use `--version` to check the installed files. For an already installed v2.2.0 unit,
changing only the description needs a verified staging copy, installation and
`sudo systemctl daemon-reload`, without restarting the service; see
[Check the installed version](../README.md#check-the-installed-version).

No background `&` is used. The main guide supports both the dedicated-account `/opt` and
`/var/lib` layout and the
[single-user home-directory layout](../README.md#single-user-layout-home-directory)
with `User=pi` and an explicit absolute `--config` in `/home/pi/.config`.
That subsection covers private permissions, stop-deadline sizing and in-place
updates. The example specifies:

- `Restart=on-failure`, `RestartSec=5s`;
- `RestartPreventExitStatus=75` prevents restart loops when another instance
  holds the producer lock;
- at most 5 starts within 60 seconds;
- `TimeoutStopSec=15s` as a **reviewable example**, not a measured guarantee.

The producer first waits for its configured normal MQTT-disconnect grace and
only then aborts a stalled transport. Size the supervisor's stop deadline for
configured connection/grace timeouts and measured Pi/DNS behavior. Ensure the
non-root account can read the private configuration, sensor and host `/proc`.
No systemd installation, enablement, daemon reload or start is done here.

### Single-instance guard

The producer locks `/run/lock/rpi-tmon-mqtt.lock` (tmpfs, cleared at boot)
after configuration validation and before creating or connecting MQTT.
Override it only with `--lock-file /ABSOLUTE/PATH/TO/producer.lock`, not a new
configuration key. All v2 producers on a host must share the same lock path.
The file is opened read-only, without truncation or following a final symlink;
ensure creation permissions and read access for all intended accounts.
The open descriptor holds an exclusive nonblocking `fcntl.flock` for the
process lifetime. Exit, crash or SIGKILL releases it; do not delete the file.

Contention logs ERROR, includes other producer PIDs when visible in `/proc`,
and exits with **75** (`EXIT_INSTANCE_RUNNING`) before contacting the broker.
The template's `RestartPreventExitStatus=75` suppresses `Restart=on-failure`
retries in this case. Other lock errors log ERROR and exit with **1**, never
starting unprotected.
Older producers without locks (for example v1.1.0) found in `/proc` are only
reported at WARNING level with PID and command line after successful
acquisition; they do not block intentional v1/v2 migration on different topics.
Still verify that only one route writes historical temperature.
This informational PID list includes only Python executables with an exact
`RPi-TMon-MQTT.py` path argument, excluding the current process and all ancestors.
Timeout/sudo/shell wrappers and editors/grep/pgrep mentioning the script are not
producers. This filtering does not change the `flock` decision or legacy warnings.

A manual foreground test while this v2 service holds the same lock immediately
exits with ERROR/status 75. Conversely, the service cannot start until the
manual test stops; start it explicitly afterward. See
[Manual foreground test before systemd](../README.md#manual-foreground-test-before-systemd).

For a later authorized operation, with the **actual inventoried unit name**:

```sh
systemctl status VERIFIED_UNIT_NAME.service --no-pager
journalctl -u VERIFIED_UNIT_NAME.service -n 100 --no-pager
```

The template sets `SyslogIdentifier=rpi-tmon-mqtt`, so journal lines show
`rpi-tmon-mqtt[PID]` instead of `python3[PID]`; the unit filter above still works.
For units installed with this identifier, also use:

```sh
journalctl -t rpi-tmon-mqtt -n 100 --no-pager
```

Before configuration validation or locking, the producer logs one INFO startup
line with its v2.3.0 script version, installed Python/Paho versions and absolute
configuration path, never configuration values or credentials. A refused second
instance logs it before the lock error too. Use `--version` to identify installed
code without starting a producer; see
[Check the installed version](../README.md#check-the-installed-version).

Check a single producer process, restart counts, configuration failures,
collection errors, drops and reconnect logs. Do not guess that this template's
filename is the active service.

## Reviewed cutover (not executed)

1. Identify the current launcher, deployed revision, interpreter, user, paths
   and stop/restart/log behavior. Do not create/enable a second service.
2. Privately record the old configuration and historical temperature mapping.
   Preserve credentials and permissions; do not copy the Pi JSON to this worktree.
3. Review the new configuration/template: one topic, host ID, 2-second cadence,
   backoff/in-flight/shutdown limits, zero-keepalive implications and broker ACL.
4. Test on an approved isolated Raspberry Pi host: actual sensor, host `/proc`,
   signals, blocked transport and recovery. Complete Scout's legacy-schema and
   timestamp round-trip checks. Review Flux/Grafana without migrating InfluxDB.
5. After a separate deployment authorization, stop the **existing** producer.
   Quiesce/disable the old scalar MQTT input's route to the temperature writer.
   Confirm it has no buffered/in-flight writes before switching inputs.
6. Configure the reviewed JSON adapter's output 1 to that same unchanged writer
   and output 2 to the new host writer. Only the new input may feed the
   temperature writer; do not leave old/new subscriptions or replay tools active
   together. Keep retained rejection and visible diagnostics.
7. Stage the reviewed Python script and `host_metrics.py` with its pinned
   environment; update only the identified existing launcher if approved.
   For systemd, set the staging unit's description to the version being installed,
   e.g. `Description=Raspberry Pi host metrics over MQTT v2.3.0`, then run
   `systemd-analyze verify` and resolve errors before installation, daemon reload
   and startup.
   Start that one producer with the privately reviewed configuration.
8. Verify no old-topic publications, one JSON per valid 2-second sample after
   baseline, one historical temperature write and one host point per routed
   sample, unchanged temperature series identity/type and exact host point time.
   This verification is required, not claimed already performed.

## Reviewed rollback (not executed)

1. Stop that same producer and disable **both** new JSON adapter outputs/input.
   Quiesce pending writes before restoring the old route; never run both inputs.
2. Restore the recorded previous executable/environment, launcher target and
   private configuration. For v1.1.0 the reference is
   `a95288ebce6ba7b9909b2796af42525bdfb07038`. Preserve the original scalar
   topic/credentials; do not replace private settings with placeholders or use
   destructive Git commands on the mounted live checkout.
   Only when restoring a previous systemd installation, set the saved staging
   unit's description to the version being
   restored (e.g. `Description=Raspberry Pi host metrics over MQTT v2.2.0`
   when restoring v2.2.0), verify it with `systemd-analyze verify` and resolve
   errors before installation, daemon reload and restart.
   The v1.1.0 installation did not use systemd: restore its inventoried original
   launcher instead, without editing, installing or reloading a previous unit.
   Keep the new producer stopped and its writing routes disabled throughout.
3. Restore only the old scalar input to its unchanged historical writer, then
   restart only the identified original producer after approval.
4. Confirm scalar temperature resumes with its original series/type and the
   new JSON route remains inactive. Review old retained-message behavior rather
   than intentionally replaying stored values.
5. Leave historical points and the bucket intact. Disable only new consumer/
   panel drafts if needed; do not delete data or run an InfluxDB migration.
