# Field reserves and sand injection

## Annual reserves

```powershell
conda run -n cxstreamlit --no-capture-output python $script fields reserves MC778
```

Use an exact field code. Read the BOEM `HIST - 2024` worksheet through the verified local `engineering_bulk/field_reserves` publication. Each row carries its effective date and worksheet row number. Oil is in barrels, gas in Mcf, and equivalent volume in BOE.

Compare original reserves, cumulative production, and remaining reserves with the preceding calendar year. The change in original reserves is the revision. Subtract the change in cumulative production from the revision to get the implied change in remaining reserves. `difference` is the reported remaining change minus that implied change. A missing year or source value makes the affected comparison unknown. Keep `publication_missing_years` with the result.

`no_records` means the verified publication has no entries for the field code. `source_unavailable` means the local publication is missing or could not be verified.

## Injection and production by sand

```powershell
conda run -n cxstreamlit --no-capture-output python $script fields injection sands VK786
conda run -n cxstreamlit --no-capture-output python $script fields injection series VK786 $sandId 2025-01 2025-12 --version $version
```

Set `$sandId` and `$version` from the first result. The reported date range in `sands` applies to the field. Choose up to 240 consecutive months for one sand. Use `--injector API` or `--producer API` to narrow `monthly` and `lagged_changes`. The `reports`, `wells` and `distances` arrays retain the whole sand series for those dates. Match the exact 12-digit APIs, including leading zeros, before citing a pair's distance.

The dated 2024 BOEM Sands Atlas links the sand to a completion. The query checks each OGOR-A report against BSEE completion history by API, lease, production interval code, and overlapping dates. It returns `reports` with the monthly OGOR-A row number, Atlas cross-references, completion record IDs, and assignment status. Use these records to check exclusions. Status 04 denotes water injection. Disposal, service activity, duplicate reports, competing completions, other sands, and reports whose days exceed a partial completion period stay out of the totals. Blank legacy status qualifies as production only with a reported oil or gas product code, positive oil or gas, and valid reported days.

Read `monthly` for matched injected water, oil, and produced water in surface barrels, with counts of distinct wells and included and excluded records. A total is null when no report qualifies or a contributing report lacks that volume. Reported zeros stay zero. A missing month carries null totals. Calendar-day rates divide these volumes by days in the month. For a single matched report, `rate_denominator_days` gives the valid reported operating days where available.

`lagged_changes` compares the change in injection from the previous month with the change in production after the specified lag. Use `--lag-months 0..12` (default 1) and `--basis volume|calendar_rate` (default volume). Each change requires the same reporting completions in its two months. Inspect `reports` for coverage changes before drawing conclusions, and use independent evidence to establish reservoir communication.

`distances` gives horizontal WGS84 metres between injector and producer bottomhole positions for matched wells across the requested dates. Use the last survey station when it reaches total measured depth within 0.5 ft. The filed bottomhole position supplies the fallback. The distance is null when either position is unavailable. These records give borehole separation and cannot establish the distance between completion intervals.
