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
- For H₂S, separate application answers from measured gas. Keep sample context, analyte, unit and qualifier. `indicator-evidence` returns the underlying declarations, gas evidence and cost estimates, including records outside the cutoff. Check `as_of_applicable` before using a record. Check the selected scenario and effective date for costs.
- `--sort asc|desc` ranks the selected metric, placing missing values last. `--page` and `--page-size` affect the returned rows. Use population statistics and matched counts for the full selection.

## Compare history

```text
history period drilling 2007 --field AC857
history cumulative subsea 2020-12
history compare production 2025-09 2026-09 --field AC857
history active 2026 --layer both
history compare platforms 2000 2020
```

Use `drilling`, `production`, `platforms`, `subsea`, `temporary` or `permanent` for a month or year. Cumulative queries include all available dates through the end of that period. Compare also accepts `active`. Apply the same field, exact API list or WGS84 bounds to both periods. A field filter selects by registered well or platform field. Development history instead uses production field codes for its denominator.

Spuds, completion status, abandonment status, platform installations and removals are dated events. A single API or structure can have several events. Production totals include available monthly volumes matched to one unambiguous wellhead per API. Check reporting months and publication coverage. A null comparison or a missing side has no computable change. A zero baseline has no percentage change.

An active producer has positive oil or gas in the chosen month. A platform in place has a recorded installation by the cutoff and no removal on or before it. That count uses structures, not complexes. It does not measure equipment operation. Annual snapshots use December or the latest reported month in that year when earlier. Always cite the actual snapshot date.
