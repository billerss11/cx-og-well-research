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
