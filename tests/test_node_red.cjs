const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const source = fs.readFileSync(
    path.join(__dirname, "../integrations/node-red/validate-host-metrics.js"), "utf8"
);
const validate = new Function("msg", "node", "Buffer", "flow", source);
const context = {
    host_metrics_host_id: "test-host",
    host_metrics_topic: "test-host/host-metrics/v1",
    legacy_temperature_topic: "old-host/CPU-Temp",
    legacy_temperature_payload_type: "number"
};
const sample = {
    schema_version: 1,
    host: "test-host",
    sampled_at: "2026-12-12T02:00:10.123Z",
    cpu_temp_c: 47.2,
    cpu_busy_pct: 70,
    cpu_iowait_pct: 10,
    ram_total_bytes: 1024000,
    ram_available_bytes: 256000,
    ram_used_bytes: 768000,
    ram_used_pct: 75
};

function run(payload, extra = {}, routing = context) {
    const errors = [];
    const result = validate(
        {topic: routing.host_metrics_topic, retain: false, payload, ...extra},
        {error: message => errors.push(message)},
        Buffer,
        {get: key => routing[key]}
    );
    return {result, errors};
}

test("complete JSON routes temperature and six metrics separately with original milliseconds", () => {
    for (const payload of [sample, JSON.stringify(sample), Buffer.from(JSON.stringify(sample))]) {
        const {result, errors} = run(payload);
        assert.deepEqual(errors, []);
        const [temperature, metrics] = result;
        assert.equal(temperature.topic, context.legacy_temperature_topic);
        assert.equal(temperature.payload, sample.cpu_temp_c);
        const [point] = metrics.payload;
        assert.equal(point.measurement, "host_metrics_v1");
        assert.deepEqual(point.tags, {host: "test-host"});
        const {schema_version, host, sampled_at, cpu_temp_c, ...fields} = sample;
        assert.deepEqual(point.fields, fields);
        assert.ok(point.timestamp instanceof Date);
        assert.equal(point.timestamp.getTime(), Date.parse(sample.sampled_at));
        assert.equal(point.timestamp.toISOString(), sample.sampled_at);
        assert.ok(!("sampled_at" in point.tags));
        assert.ok(!("cpu_temp_c" in point.fields));
    }
});

test("retained messages, wrong topics and invalid metadata are rejected visibly", () => {
    for (const extra of [{retain: true}, {retain: "true"}, {topic: "unexpected"}]) {
        const {result, errors} = run(sample, extra);
        assert.equal(result, null);
        assert.equal(errors.length, 1);
        assert.match(errors[0], /^Host metrics rejected:/);
    }
});

test("wrong schema, host, keys and malformed payloads are rejected", () => {
    for (const payload of [
        null, [], "not JSON", {schema_version: 1}, {...sample, extra: 1},
        {...sample, schema_version: 2}, {...sample, schema_version: true},
        {...sample, host: "another-host"}, {...sample, cpu_temp_c: undefined}
    ]) {
        const {result, errors} = run(payload);
        assert.equal(result, null);
        assert.equal(errors.length, 1);
    }
});

test("numeric types, finite values, ranges and RAM consistency are enforced", () => {
    for (const change of [
        {cpu_temp_c: "47.2"}, {cpu_temp_c: null}, {cpu_temp_c: NaN},
        {cpu_temp_c: true}, {cpu_temp_c: Infinity},
        {cpu_busy_pct: "70"}, {cpu_busy_pct: true}, {cpu_busy_pct: NaN},
        {cpu_iowait_pct: Infinity}, {cpu_busy_pct: -1}, {cpu_busy_pct: 101},
        {cpu_busy_pct: 95}, {ram_total_bytes: 0}, {ram_total_bytes: -1},
        {ram_total_bytes: Number.MAX_SAFE_INTEGER + 1}, {ram_available_bytes: 1.5},
        {ram_available_bytes: 2048000}, {ram_used_bytes: 768001},
        {ram_used_pct: 101}, {ram_used_pct: 0}
    ]) {
        const {result, errors} = run({...sample, ...change});
        assert.equal(result, null, JSON.stringify(change));
        assert.equal(errors.length, 1);
    }
});

test("legacy measurement, field, tags and payload type remain owned by the unchanged writer", () => {
    for (const legacyType of ["number", "string"]) {
        const routing = {...context, legacy_temperature_payload_type: legacyType};
        const {result, errors} = run(sample, {}, routing);
        assert.deepEqual(errors, []);
        const [temperature] = result;
        const oldPayload = legacyType === "number" ? 47.2 : "47.2";
        // Synthetic existing chain; these are not claimed to be the Pi's actual mapping.
        const existingWriter = msg => ({
            measurement: "synthetic_legacy_temperature",
            fields: {synthetic_value: msg.payload},
            tags: {synthetic_source: msg.topic},
            type: typeof msg.payload
        });
        assert.deepEqual(existingWriter(temperature), existingWriter({
            topic: routing.legacy_temperature_topic, payload: oldPayload
        }));
        assert.ok(!("measurement" in temperature));
        assert.ok(!("sampled_at" in temperature));
    }
});

test("missing or unconfirmed legacy routing rejects both outputs before writing anything", () => {
    for (const change of [
        {host_metrics_host_id: undefined}, {host_metrics_topic: ""},
        {legacy_temperature_topic: undefined}, {legacy_temperature_payload_type: undefined},
        {legacy_temperature_payload_type: "integer"}
    ]) {
        const {result, errors} = run(sample, {}, {...context, ...change});
        assert.equal(result, null);
        assert.equal(errors.length, 1);
    }
});

test("topic and measured host are configuration, not fixed producer identifiers", () => {
    const routing = {
        ...context, host_metrics_host_id: "another-pi",
        host_metrics_topic: "custom/metrics", legacy_temperature_topic: "custom/legacy"
    };
    const {result, errors} = run({...sample, host: "another-pi"}, {}, routing);
    assert.deepEqual(errors, []);
    assert.equal(result[0].topic, "custom/legacy");
    assert.deepEqual(result[1].payload[0].tags, {host: "another-pi"});
});

test("timestamps require real UTC calendar dates and millisecond precision", () => {
    for (const sampled_at of [
        null, 1797040810123, "2026-12-12T02:00:10Z", "2026-12-12T02:00:10.1234Z",
        "2026-12-12T03:00:10.123+01:00", "2026-02-30T02:00:10.123Z",
        "2026-13-12T02:00:10.123Z", "2026-12-12T25:00:10.123Z"
    ]) {
        const {result, errors} = run({...sample, sampled_at});
        assert.equal(result, null);
        assert.equal(errors.length, 1);
    }
});
