from(bucket: "ax_multipurpose_db")
  |> range(start: -1h)
  |> filter(fn: (r) =>
    r._measurement == "host_metrics_v1" and
    r.host == "thereds-dev" and
    (r._field == "ram_total_bytes" or r._field == "ram_available_bytes" or
     r._field == "ram_used_bytes"))
  |> map(fn: (r) => ({r with _value: float(v: r._value) / 1073741824.0}))
  |> aggregateWindow(every: 2s, fn: mean, createEmpty: false)
  |> yield(name: "ram_gib")

from(bucket: "ax_multipurpose_db")
  |> range(start: -1h)
  |> filter(fn: (r) =>
    r._measurement == "host_metrics_v1" and
    r.host == "thereds-dev" and r._field == "ram_used_pct")
  |> aggregateWindow(every: 2s, fn: mean, createEmpty: false)
  |> yield(name: "ram_percent")
