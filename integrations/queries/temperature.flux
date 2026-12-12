// Keep the existing temperature measurement/field and add its unchanged tag filters.
// Replace these placeholders only after inventorying the historical series.
from(bucket: "REPLACE_WITH_EXISTING_TEMPERATURE_BUCKET")
  |> range(start: -1h)
  |> filter(fn: (r) =>
    r._measurement == "REPLACE_WITH_EXISTING_TEMPERATURE_MEASUREMENT" and
    r._field == "REPLACE_WITH_EXISTING_TEMPERATURE_FIELD")
  |> aggregateWindow(every: 2s, fn: mean, createEmpty: false)
  |> yield(name: "existing_temperature_c")
