# Production retrieval and interpretation

`well production <api>` returns complete monthly whole-well rows and streams keyed by completion + production interval + product. Select nested streams with `--completion`, `--interval`, or `--product`; the top-level rows and summary still describe the whole well. Use each selected stream's own summary for a stream-specific answer.

`production compare <apis...> --group-by well|completion|product|interval` returns complete grouped monthly histories. Both commands support inclusive `--date-from YYYY-MM-DD`, `--date-to YYYY-MM-DD`, and `--trim-inactive` (remove inactive leading/trailing observations, retaining internal zero periods).

The selected-period `summary`/`totals` and `full_range_summary`/`full_range_totals` have different scopes. Missing reported months are not invented as zero observations. Use reported dates and row counts when describing coverage.

Whole-well and comparison rates divide monthly volume by calendar days. Individual stream rates divide by reported producing days only when those days are present, consistent, positive, and no greater than the month length. Invalid reported days leave rates null and preserve volumes; inspect `rate_status`. Do not average differently based daily rates or equate production completion names with regulatory EOR completion IDs.

Units: oil/water bbl, gas Mcf, daily oil/water bbl/day, daily gas Mcf/day. Rates are not interchangeable with monthly volumes.

Describe these as reported OGOR-A volumes. A volume ranking alone does not establish ordinary marketed/sold production or operating performance; review product codes and unusual well/operation context before that interpretation. Preserve undecoded codes rather than inventing meanings.

For large full histories use `--output <result.json>` before the command. Explicit `--sample-limit` on a comparison gives the earliest bounded preview, with truncation metadata; it does not limit the complete selected-period totals.
