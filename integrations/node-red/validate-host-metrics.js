// Draft two-output Function: unchanged legacy temperature writer, then host metrics batch.
try {
    const expectedHost = flow.get("host_metrics_host_id");
    const expectedTopic = flow.get("host_metrics_topic");
    const legacyTopic = flow.get("legacy_temperature_topic");
    const legacyType = flow.get("legacy_temperature_payload_type");
    if (![expectedHost, expectedTopic, legacyTopic].every(
        value => typeof value === "string" && value.length > 0
    ) || !["number", "string"].includes(legacyType)) {
        throw new Error("configure expected host/topic and confirmed legacy temperature routing/type");
    }
    if (msg.retain === true) {
        throw new Error("retained messages are not live samples");
    }
    if (msg.retain !== undefined && typeof msg.retain !== "boolean") {
        throw new Error("invalid retain metadata");
    }
    if (msg.topic !== expectedTopic) {
        throw new Error("unexpected topic");
    }
    let sample = msg.payload;
    if (Buffer.isBuffer(sample)) {
        sample = sample.toString("utf8");
    }
    if (typeof sample === "string") {
        try {
            sample = JSON.parse(sample);
        } catch (error) {
            throw new Error("invalid JSON");
        }
    }
    if (sample === null || typeof sample !== "object" || Array.isArray(sample)) {
        throw new Error("payload must be an object");
    }
    const numericFields = [
        "cpu_busy_pct", "cpu_iowait_pct", "ram_total_bytes",
        "ram_available_bytes", "ram_used_bytes", "ram_used_pct"
    ];
    const keys = ["schema_version", "host", "sampled_at", "cpu_temp_c", ...numericFields];
    if (Object.keys(sample).length !== keys.length ||
        !keys.every(key => Object.prototype.hasOwnProperty.call(sample, key))) {
        throw new Error("unexpected or missing schema fields");
    }
    if (sample.schema_version !== 1 || sample.host !== expectedHost) {
        throw new Error("unsupported schema version or host");
    }
    for (const key of ["cpu_temp_c", ...numericFields]) {
        if (typeof sample[key] !== "number" || !Number.isFinite(sample[key])) {
            throw new Error(key + " must be a finite number");
        }
    }
    for (const key of ["cpu_busy_pct", "cpu_iowait_pct", "ram_used_pct"]) {
        if (sample[key] < 0 || sample[key] > 100) {
            throw new Error(key + " is outside 0..100");
        }
    }
    if (sample.cpu_busy_pct + sample.cpu_iowait_pct > 100.002) {
        throw new Error("CPU busy plus iowait exceeds 100%");
    }
    for (const key of ["ram_total_bytes", "ram_available_bytes", "ram_used_bytes"]) {
        if (!Number.isSafeInteger(sample[key]) || sample[key] < 0) {
            throw new Error(key + " must be a nonnegative safe integer");
        }
    }
    if (sample.ram_total_bytes === 0 ||
        sample.ram_available_bytes > sample.ram_total_bytes ||
        sample.ram_used_bytes !== sample.ram_total_bytes - sample.ram_available_bytes ||
        Math.abs(sample.ram_used_pct -
            100 * sample.ram_used_bytes / sample.ram_total_bytes) > 0.002) {
        throw new Error("inconsistent RAM values");
    }
    if (typeof sample.sampled_at !== "string" ||
        !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/.test(sample.sampled_at)) {
        throw new Error("sampled_at must be UTC with exactly three millisecond digits");
    }
    const timestamp = new Date(sample.sampled_at);
    if (!Number.isFinite(timestamp.getTime()) || timestamp.toISOString() !== sample.sampled_at) {
        throw new Error("invalid calendar timestamp");
    }
    const fields = {};
    for (const key of numericFields) {
        fields[key] = sample[key];
    }
    const temperatureMessage = {
        ...msg,
        topic: legacyTopic,
        payload: legacyType === "number" ? sample.cpu_temp_c : String(sample.cpu_temp_c)
    };
    const metricsMessage = {...msg, payload: [{
        measurement: "host_metrics_v1",
        tags: {host: sample.host},
        fields: fields,
        timestamp: timestamp
    }]};
    return [temperatureMessage, metricsMessage];
} catch (error) {
    node.error("Host metrics rejected: " + error.message, msg);
    return null;
}
