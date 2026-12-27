# Lease and Ownership

Commands: `well ownership <api> --page 1 --page-size 200`; `well dossier <api> --sections relationships,ownership`; `well lease-activity <api> <lease>`; `fields leases <field>`; `flow <lease>`; `tables describe lease_owner`; `tables rank lease_owner assignment_pct`.

Ownership returns full lease summaries/current owners, original auction context, and a page of assignment history per lease. Use `assignment_history_total_counts` to decide which later pages are needed; a page contains up to the requested size for each lease, not that size across all leases.

Auction context reports sale/date, original bid amount and participants, bid per source area unit, and royalty as reported. Company names are chosen using participant/name effective dates. Historical bid participants are not evidence of current interests. Use the supplied unit metadata; do not guess the source representation of royalty or area.

Sources: boreholes link surface/bottom lease-area-block; lease data supplies status/dates/royalty/production; designated-operator rows supply current percentages; owner/remark rows supply assignment and interest history; company data resolves names/numbers.

State surface vs bottom relationship. Use current-owner rows for present interests and assignment rows for history. Compare percentages within owner groups; do not sum parallel groups. Current/terminated status does not prove buyer/seller roles. Missing ownership data means partial coverage.

## Field and lease context

Use `fields lease-context AC857` for unique field, lease, area and block relationships. Appendix A controls a field when listed. Otherwise the CLI checks registered borehole bottom locations. It reports the source used. An active lease match gives status, effective date, expiration date and current area in acres. Without an active lease match, a block is a location substitute only. It cannot establish a lease or ownership.

Check `counts` for relationships, distinct matched leases, fallback blocks, unmatched records and unknown matches due to unavailable inventories. One lease can appear in several relationships. Use `fields leases` to count wells by borehole links separately. The optional inventories live under `unzipped` in `appendadelimit/appendadelimit.txt`, `ActiveLeasePolygons.gdb` and `BlockPolygons.gdb`.
