// Draft: replace the example time range with Grafana v.timeRangeStart/Stop.
from(bucket: "ax_multipurpose_db")
  |> range(start: -1h)
  |> filter(fn: (r) =>
    r._measurement == "host_metrics_v1" and
    r.host == "thereds-dev" and
    (r._field == "cpu_busy_pct" or r._field == "cpu_iowait_pct"))
  |> aggregateWindow(every: 2s, fn: mean, createEmpty: false)
  |> yield(name: "cpu_percent")
