# Engineering reports

Run `engineering list` to see the 32 report topics, row counts, definition versions, and publication status. `engineering describe <topic>` (also `options`) gives column types, units, filter operators, low-cardinality choices, the default sort, and the desktop preset. Use the hyphenated topic name shown by `list`. Search by title, group, or key column with `engineering list --query permeability` or `engineering list --query 渗透率`. Use `engineering describe logging-runs --query 井斜` to find matching column labels. Report discovery counts include unavailable topics, with availability shown separately.

Use `--metric` on a report query to add `data.metric`. Its rows refer to source rows by zero-based index. The conversion table gives each source column, output name, factor, unit and any additive offset. Report rows, filters and totals use source units. Metric values include applicable depths, areas, volumes, rates, pressures, temperatures and gradients. Water cut also appears as a percentage. Pressure Control equipment ratings remain in psi.

The CLI verifies the configured pipeline and app-ready manifests, the report definition, and file integrity. It uses the published well lookup for well names and field aliases. A report with unavailable coverage can reflect a missing file, a stale release, an unsupported definition, or a missing geology source. Read `coverage`, `warnings`, and `source_releases` before drawing conclusions. A retained geology release describes the copy used to build the report. The CLI can still read version 1 Well Tests and Sands when the current manifest publishes them. Use version 2 for comparison with the current desktop reports.

## Filter and read a report

```text
engineering well-tests --api 177154058300 --interval S01
engineering sands --field WC045 --interval S05 --preset
engineering pressure-control --api 608114079600 --phase drilling
engineering logging-runs --filter method:eq:WIRELINE --filter max_inclination_deg:gte:60 --filter coverage:eq:surveyed_interval
engineering operations --api 608114035501 --api 608114035502 --filter suboperation_code:eq:CASING
engineering sand-pressure --pair 177070047900 177074001900 --filter gap_psi:gte:1000
engineering suggestions history "Example field"
engineering describe sand-periods
engineering annual discovery --filter discovery_date:gte:2000-01-01
engineering series drilling --api 608114035501
```

- Use `--query` for keyword search or a whole list of up to 100 exact APIs. You can also repeat `--api`. API lists preserve leading zeros, and `matching_apis` and `not_returned_apis` refer to the full filtered report. Operations recalculates the application counts and dates from the selected wells' application records.
- `--pair` takes two distinct APIs for `sand-pressure` or `sand-water`. Compare both members with `--pair` or search for either member with `--api`. Use the individual columns from `describe` for pair-specific criteria such as `lease_a` on `sand-pressure`.
- Combine up to 12 rules with repeatable `--filter column:operator:value`. Use `eq` for exact text, dates, numbers or booleans, `contains` for text, `gte` and `lte` for dates and numbers, and `empty` or `filled` for null checks such as `completion_date:filled:`. Text rules ignore case. Use `YYYY-MM-DD` for dates and `true` or `false` for booleans. `--preset` adds the desktop screening rules shown by `describe`.
- `--sort <column>` changes the sort, and `--ascending` reverses the default descending direction. `--page-size` accepts 1–200. `total_count`, `summary`, and `annual` cover all matching report records. `annual` gives year and quantity at the report's defined grain. For example, the discovery report counts distinct fields and reconciliation counts months marked different.
- Drilling, Mud, and Pressure return numerical series for small well sets. With a larger set, repeat `--series-api` for up to six wells. It scopes the series while leaving the full filtered table and counts intact. In Pressure Control, a set with one matched well includes a phase summary of filed records, WAR tests, bore size, ratings, and reported test maxima.

## Interpret the evidence

- **Well Tests.** Cite the BSEE 5140/5142 file, page, row, date, test duration, and units. Distinguish measured test volumes from reported daily rates and monthly production. Check `quality_flags` and `gravity_status`. Use Atlas properties for `atlas_status=matched`.
- **Sands, Sand Revisions, and Sand Periods.** Check the edition and date. The Sands API filter selects completion wells, and `discovery_api` identifies the discovery well. Check `match_status`, `interval_sand_count`, and completion timing before attributing a sand to an interval. Several completions can share an Atlas assessment. `row_details` lists prior and current assessment values for Sand Revisions. Sand Periods reports assignment and field conflicts at the dated completion and production-period grain.
- **Pressure & Production.** Use the version 2 report for screened BHP survey readings. Pressure at comparison depth and shut-in tubing pressure are separate absolute measurements in psia. Pressure changes are differences in psi. Shut-in time is in hours. With `--metric`, absolute pressure uses kPa(a) and pressure differences use kPa.
- **Sand Pressure and Sand Water.** Compare the paired records at the stated test dates and depths, or compare water cuts for the same lease and month using the recorded sand and completion links. Sand Water rows store fractions. `row_details` gives percentage water cuts and identifies the higher-cut sand for each well. A pairing or reversal is a comparison of reported observations under the report's criteria.
- **Chemistry.** For numeric comparisons, specify an exact analyte and unit, such as `engineering chemistry --analyte H2S --unit ppm --filter value:gte:10`. `threshold_counts` gives definite matches and indeterminate records. Add `--chemistry-review` for the indeterminate rows. Preserve the fluid, sampling point, unit, qualifier, range, evidence class, date basis, and uncertainty. Cite the source ID and read `evidence_text`. For the linked original record, pass the row's API and `row_details.timeline_event_id` to `well timeline-detail`. WAR `-205711`, for example, describes 7 ppm at the high-pressure separator and 18 ppm at the low-pressure separator. Each figure applies to its stated sample.
- **Logging Runs.** Use `max_inclination_deg` for observed stations inside the inclusive run MD interval. The whole-well maximum can occur elsewhere. The preset includes partial surveys with at least one qualifying station. Add `--filter coverage:eq:surveyed_interval` for fully covered runs. Tool codes describe the run and do not give the depth of each tool.
- **Pressure Control.** Separate APD or APM equipment ratings from WAR test records. Check the original test record when a returned row or single-well phase maximum exceeds 15,000 psi for ram tests or 10,000 psi for annular tests. These are WAR data-dictionary limits.
- **Workovers and Incidents.** `row_details` gives before and after values and computes change as `100 × (after − before) / before` when both figures exist and the baseline is positive. Check the reported window, producing-day coverage, and match status before comparing volumes or rates. These reports identify timing and overlap.

## BHP survey records

Use `well raw <api> bhp_surveys` for the reported fields. Each entry in `data.bhp_units` describes the source row at the same index. `well wellbore` puts the same metadata in `source_units` on each BHP record. The BHP source section of `well timeline-detail` includes `bhp_units`, and the BHP dossier sample includes `sample_units`.

`BHTST_PRESSURE` is pressure at the survey station. `BHTST_SI_PRSS` is shut-in tubing pressure at the wellhead. BOEM-0140 specifies psia for both, °F for temperature and hours for shut-in time. Use the record's units when a remark establishes a different pressure basis. `suspect` marks a value that needs review, and `unverified` marks unresolved units or a conflict with the remark. Cite the reported value and remark when either flag appears.

Add `--metric` to the raw query for `data.bhp_metric`. It gives values and units by source field and row, with psia converted to kPa(a), psig to kPa(g), °F to °C, and ft to m. Shut-in time stays in the source row. Flagged readings have no metric equivalent. Pressure and Sand Pressure version 2 use screened absolute readings for pressure comparisons. Gulf pressure and temperature indicators apply the same screening before selecting the latest usable reading.
