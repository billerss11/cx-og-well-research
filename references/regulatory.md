# Regulatory Evidence

Commands: `evidence search <phrase>`; `evidence detail <api> --incident stuck-pipe`; `well dossier <api> --sections timeline,applications,permits,documents,approvals`; `approvals options`; `approvals search --asset-type well --asset-identifier <api>`.

For timeline research, run `well timeline <api>` first and pass the chosen `event_id` to `well timeline-detail <api> <event-id>`. Detail output contains the exact event, its narrative, and source-specific linked sections such as APD/APM questions and responses, procedural narratives, verbal communications, resubmittals, casing, WAR text, EOR records, approvals, and attachments when available.

- Keep APD and APM separate; preserve IDs, dates, status, operator, and document counts.
- Call approval links exact only when normalized asset type/ID match; preserve grouped, name-based, or unresolved labels.
- Documents are metadata. Return source identifiers, reported links, and availability; do not discover or return local document paths.
- For FRS entries, `document_date_basis` identifies the creation date or the fallback inventory run date. Use operational records to date well activity.
- Include relevant timeline warnings about malformed, undated, pre-1900 or future observed events. A future planned work date describes a plan.
- Missing optional event/attachment data means partial coverage, not no activity.
- Incident presets are broad. Say “evidence” until individual WAR text confirms the event.
- Preserve raw status, product, and enforcement codes unless a source-backed definition is available. A code label should not be guessed from its letter or nearby records.
- Use `--page-size` for pages; `--sample-limit` for dossier samples.


## Matching and rig records

Use `wells search` for well and platform metadata. Use `evidence search` or `evidence detail` for WAR remarks and attachment names. Both accept up to 30 distinct terms separated by commas or line breaks. Exact evidence searches match whole words and phrases, so `fire` excludes `fired` and `fire_report`. Fuzzy searches score the full candidate set. A 12-digit API list in well search selects exact IDs even in fuzzy mode.

`well applications` keeps the filing rows and returns a separate `rig_register` keyed by each APM rig ID on the page. Some releases store an ID as `47935.0` in the application and `47935` in the register. The separate lookup accepts a zero-only decimal suffix and requires one matching register record. A missing register gives null coverage. Do not infer that a current certificate applied on the filing date.

Unresolved approvals still count as approval records. A blank or placeholder asset identifier contributes no linked asset to the count.

## Scanned documents

`scans list` checks the local catalogues. `scans search` takes one of `--well`, `--lease`, `--plan`, `--segment`, `--company` or `--series`. Use `--query` to narrow by number, file label, description or reference. A complete label such as `scans search --query DIRSURV_129890.pdf` selects its series automatically. Page with `--page` and `--page-size`.

```text
scans search --well 177190106102
scans search --plan S-8072
scans search --segment 14134
scans search --series DIRSURV --query 80752
```

Cite series and document ID together. An unresolved approval can have a null asset identifier. Never cite its internal group ID as an asset number. Read `date_basis` before describing a test date, receipt, filing or archive entry. WELL, WPT and DIRSURV can use published Parquet data. Other catalogues use the local scan inventories under `unzipped/ScannedDocsRawData`. Missing catalogues give partial coverage. Catalogue entries do not establish that a PDF is available.

`well documents` and `well data-coverage` include separate public scan counts. They leave the original attachment totals and seven-category coverage unchanged. Use `engineering scans` for reported vs. matched API and lease status.
