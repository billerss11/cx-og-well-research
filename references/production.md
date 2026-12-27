# Production retrieval and interpretation

`well production <api>` returns complete monthly whole-well rows and streams keyed by completion + production interval + product. Select nested streams with `--completion`, `--interval`, or `--product`; the top-level rows and summary still describe the whole well. Use each selected stream's own summary for a stream-specific answer.

`production compare <apis...> --group-by well|completion|product|interval` returns complete grouped monthly histories. Both commands support inclusive `--date-from YYYY-MM-DD`, `--date-to YYYY-MM-DD`, and `--trim-inactive` (remove inactive leading/trailing observations, retaining internal zero periods).

The selected-period `summary`/`totals` and `full_range_summary`/`full_range_totals` have different scopes. Missing reported months are not invented as zero observations. Use reported dates and row counts when describing coverage.

If a contributing stream lacks a product volume, the combined volume and rate for that product and month are unknown. Totals sum complete months for each product. A series with observations but no complete month for a product has a null total for that product. Comparison totals use whole-well months even when the display groups streams by completion, interval or product.

Check warnings for counts of incomplete months before quoting totals. The dossier sums `Days On Prod` across source rows. Concurrent streams can count the same day more than once.

Whole-well and comparison rates divide monthly volume by calendar days. Individual stream rates divide by reported producing days only when those days are present, consistent, positive, and no greater than the month length. Invalid reported days leave rates null and preserve volumes; inspect `rate_status`. Do not average differently based daily rates or equate production completion names with regulatory EOR completion IDs.

Units: oil/water bbl, gas Mcf, daily oil/water bbl/day, daily gas Mcf/day. Rates are not interchangeable with monthly volumes.

Describe these as reported OGOR-A volumes. A volume ranking alone does not establish ordinary marketed/sold production or operating performance; review product codes and unusual well/operation context before that interpretation. Preserve undecoded codes rather than inventing meanings.

For large full histories use `--output <result.json>` before the command. Explicit `--sample-limit` on a comparison gives the earliest bounded preview, with truncation metadata; it does not limit the complete selected-period totals.

## Selected series and units

`production compare` returns all grouped series. With `--series-key`, pass a `series_key` from a previous result with the same grouping. Repeat the flag to select more than one series. Read `display.selected_series`, `nonempty_series`, `empty_series` and `display.totals`. The default includes all series. Unknown keys produce an error.

Each `display_summary` uses the full requested date window before sampling. With `--trim-inactive`, it starts and ends at nonzero oil, gas or water. The evidence rows retain incomplete observations. The display can therefore show a different total from `totals`, which uses complete whole-well months. For example, one completion may report oil in a month when another omits it.

Both production commands accept `--metric` to include m³ and m³/day alongside the original measurements. Conversion uses 0.158987294928 m³/bbl and 28.316846592 m³/Mcf at the source reporting conditions.
