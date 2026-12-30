# Output Contract

Successful JSON keys: `schema_version`, `command`, `query`, `data`, `provenance`, `coverage`, `warnings`.

Exit codes: `0` success/empty search; `1` unexpected failure; `2` invalid input; `3` required data unavailable.

Answer with the result first, then material limits. Preserve IDs, dates, units, counts, ordering, provenance, warnings, and scalar latitude/longitude fields. Say “no matching records” only with available required data; otherwise say coverage is partial. Confirm fuzzy IDs. Keep APD/WAR casing, production/EOR completion IDs, ownership/legal-party claims, and exact/unresolved links distinct. For scans and attachments, return metadata and keep local paths private. WAR evidence can include full activity text. Exclude rendered maps, geometry, GeoJSON, rendered terrain layers and map-only coordinate systems.

Base conclusions on complete relevant records, not just a preview. Explicitly label the time window, denominator, population, and reported versus calculated values. Keep unknown/null distinct from zero. Source coverage reports availability; it does not certify accuracy or establish legal liability. A missing published relationship does not prove that no real-world relationship exists.

Envelope `coverage.record_count` generally counts the whole source file. Use the query's `data.total_count`, `group_counts`, or per-series counts for the matched result. Seven-category counts combine source rows and can include several records describing the same event; they are not counts of distinct real-world events.

Production and numerical trajectory queries return full records by default. Explicit `--sample-limit` requests can truncate comparison/analysis/asset detail; totals may still describe the complete selected period. Dossiers intentionally contain representative samples. Never compute a full-period sum from truncated rows when a full summary or retrievable complete result exists.

Use `--page-size` for paginated/history rows and `--sample-limit` for samples. Put durable-output flags before the command:

```powershell
conda run -n cxstreamlit --no-capture-output python $script --output <result.json> <command...>
```

Check the exit code before reading a saved result. An event, WAR or scan command can report a data error on standard output before it writes a result. Save research results separately from event, WAR and scan publications.
