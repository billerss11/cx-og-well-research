# Gulf well indicators and history

## Compare a population

Use `wells indicator-options` for metric names, completion types, operators and cost scenarios. `wells indicators` uses Gulf wells with valid wellhead positions. With no selection it evaluates the entire eligible Gulf population. Results include the population, matched count, number known and unknown, distribution, depth vs. months since production and paginated well records.

```text
wells indicators --field AC857 --metric monthly_oil_bbl --cutoff-month 2026-09 --sort desc
wells indicators --segment 14134 --corridor-m 500 --geometry trajectory --metric max_inclination_deg
wells indicators --block GC640 --location bottom --metric abandonment_cost_usd --scenario p90
wells indicators --h2s measured --gas-unit ppm --metric h2s_value --sort desc
wells indicator-evidence --api 177194053300 --cutoff-month 2017-03
```

- `--api` repeats. `--field` uses the field code. `--location` selects the block basis and the default position for shape filters. `--geometry surface|bottom|trajectory` overrides the position for bounds, radius, polygon or corridor matches. Depth and slope still refer to the wellhead. See [spatial.md](spatial.md).
- `--cutoff-month` includes that month. The default uses the latest reported production month. Dated evidence follows the cutoff. Current operator, borehole status, equipment, terrain and undated survey metrics retain the published values. Distinguish an unknown report from recorded zero production or injection. Gaps interrupt the consecutive zero-month count.
- `--terrain auto|boem|gebco|bluetopo|bluetopo_auto` adds local terrain samples. Use `--depth-source terrain` to filter or compare estimated depths in metres. The default comparison uses reported water depth converted from feet. Missing values remain unknown. Slope limits use degrees.
- For H₂S, separate application answers from measured gas. Keep sample context, analyte, unit and qualifier. Except for `h2s_history`, `indicator-evidence` returns declarations, gas evidence and cost estimates that can include records outside the cutoff. Check `as_of_applicable` before using a record. Check the selected scenario and effective date for costs.
- `--sort asc|desc` ranks the selected metric, placing missing values last. `--page` and `--page-size` affect the returned rows. Use population statistics and matched counts for the full selection.

## H₂S history

```text
well h2s 608114057300 --cutoff-month 2010-11
wells indicators --block GC640 --metric h2s_history --h2s-focus war
wells indicator-evidence --block GC640 --metric h2s_history --h2s-focus war
```

Use `well h2s` for all dated records for one exact API. Use `wells indicators --metric h2s_history` for regional counts or a saved API selection. `h2s_counts` counts distinct wells for each source across the original selection. The counts overlap and stay the same when you narrow the wells with `--h2s-focus known|yes|war|narrative|chemistry`. Use the same focus and cutoff with `indicator-evidence` to page through dated records from every available H₂S source for the matching wells.

For WAR evidence, select `kind=war` in `data.rows` (regional) or `data.records` (single well). Check `text` and pass `id` to `well war-record <api> <id>`. Keep any minus sign in the ID. The history date is the report end date. An individual entry can describe an earlier event.

The cutoff includes the whole month and defaults to the latest reported production month. APD drilling permit classifications use the permit status date and retain positive activation plan TVD in feet. APM well modification answers and procedure narratives use the application submission date, falling back to the status date. WAR remarks use the report end date. Chemistry uses the stated test date when present and the source date otherwise. It excludes observations whose source report is dated after the cutoff.

`h2s_both` means a `Known` APD classification and an explicit APM `Yes` occurred by the cutoff. `h2s_known` and `h2s_yes` mark either of those records alone. The remaining classes describe text or chemistry records (`h2s_text`) and other APD classifications or an explicit APM response (`h2s_filing`). Undated records fall outside this history. Check `warnings` for missing sources. A text match may describe a drill or precaution, and a measurement may describe worksite air. Read the original wording and fluid context before interpreting a value. A missing record or an APM `No` cannot rule out H₂S.

## Compare history

```text
history period drilling 2007 --field AC857
history cumulative subsea 2020-12
history compare production 2025-09 2026-09 --field AC857
history batch production 2026-07 2026-08 2026-09 --field AC857
history active 2026 --layer both
history compare platforms 2000 2020
```

Use `drilling`, `production`, `platforms`, `subsea`, `temporary` or `permanent` for a month or year. Cumulative queries include all available dates through the end of that period. Compare also accepts `active`. Apply the same field, exact API list or WGS84 bounds to both periods. A field filter selects by registered well or platform field. Development history instead uses production field codes for its denominator.

Use `history batch` for up to 12 consecutive months or four consecutive years, oldest first. Each frame reports its own time window, counts and paginated rows. The frames share one source version and coverage window. Add `--cumulative` to include earlier records in each frame, starting with all available records through the first period.

Spuds, completion status, abandonment status, platform installations and removals are dated events. A single API or structure can have several events. Production totals include available monthly volumes matched to one unambiguous wellhead per API. Check reporting months and publication coverage. A null comparison or a missing side has no computable change. A zero baseline has no percentage change.

An active producer has positive oil or gas in the chosen month. A platform in place has a recorded installation by the cutoff and no removal on or before it. That count uses structures, not complexes. It does not measure equipment operation. Annual snapshots use December or the latest reported month in that year when earlier. Always cite the actual snapshot date.

For screened bottomhole surveys, add `--bhp-metric` to `wells indicators`. The engineering rows retain the source fields and add kPa(a), °C and test depths in metres. With `--metric pressure_psi` or `--metric temperature_f`, the selected values, statistics and grid results then use the converted unit.

## Aggregate by equal-area cell or heatmap weight

```text
wells indicators --field AC857 --metric water_depth_ft --grid-km 5 --statistic median
wells indicators --block GC640 --metric abandonment_cost_usd --scenario p90 --heatmap
history batch production 2026-07 2026-08 2026-09 --grid-km 10 --product gas_mcf
history period drilling 2007 --heatmap
```

Use `--grid-km 5|10|25` with `wells indicators` or with `history period`, `cumulative`, `active` and `batch`. The WGS84 Lambert azimuthal equal-area grid is centered at 27° N, 90° W. Column and row indices increase east and north. Cells include their west and south edges. Wells contribute at their wellheads, even when you select by the bottom hole or survey path. Cells at the boundary of a selection include just the selected records.

- `count` includes each matching well or dated event. Volume, workover and abandonment cost metrics support `sum` in their reported units. The cost sum adds individual well estimates under the selected scenario.
- Depth and other continuous measurements support `mean`, `min`, `max` and `median`. Gas concentrations support `max` and `median` in the selected unit. The H₂S answer `percent` uses explicit yes and no responses. All grid metrics support `count`. The separate `h2s_history` query excludes grids and heatmaps.
- `--minimum-known` above 1 hides cells with fewer contributors. At the default of 1, a cell with no known values has a null result. A reported zero remains zero.
- `--scale quantile` uses quintile boundaries from the observed cell values. `linear` uses equal intervals across the observed range. History defaults to `fixed`, with shared bounds for periods of the same duration. The `band` index is zero-based and each edge is an inclusive upper bound. `--product` selects `oil_bbl`, `gas_mcf` or `water_bbl` for production history. Oil is the default.
- Use `--heatmap` for per-record input weights. Counts use a constant weight per record. With `sum`, only positive values contribute. History volumes use a fixed reference for each product and duration, reported as `reference`. Indicator sums use the sorted positive value at zero-based index `floor(0.9 × count)`. Divide each contributing value by the reference to get its weight. Displayed heatmap density also depends on the renderer’s settings.

Match each source row’s `grid_cell_id` to the cell `id` to verify its contributors. Each heatmap weight includes its own WGS84 longitude and latitude. The `grid` and `heatmap` totals use all matching records. `--page` and `--page-size` control the returned cells or weights alongside the regular result rows. A cell’s `records` count includes all rows in that cell. Its `known` count covers the rows that contributed to the statistic.
