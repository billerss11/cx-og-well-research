# Platforms and Pipelines

Commands: `platforms search [filters]`; `platforms detail <complex> <structure>`; `pipelines search [--status code] [--product code] [--company text]`; `pipelines detail <segment> --history-page N --history-page-size N`.

Use `platforms search --query 24080:1` for a structure or `--query complex:24080` for the whole complex.

Platform detail covers attributes, approvals, removal history, authority history (federal/state lease, ROW, RUE), and INC/inspection history. Keep returned incident-row count separate from the independently reported INC count. Missing source data is not zero incidents.

Use `data.lifecycle` in platform detail for installation and removal dates. When a GIS date is missing, the CLI checks the structure register for the same complex and structure number. Status follows the recorded removal date.

Structure-specific approvals require a unique normalized lease/location/name match or unique location/name fallback. Ambiguous matches are excluded; inspect matching warnings and methods before attribution. Complex-level regulatory approvals remain separate.

Pipeline detail covers latest permit, permit/submittal history, exact endpoint connections, matched platforms, approvals, and reported endpoint-lease production-flow context. `--product OIL --product GAS` searches either product. See `flow.md` for the limits of flow associations.

Read `data.installation_burial` for the Pipeline Masters installation flag `BUR_DSGN_FL`. Y means buried, N means not buried, S means self-burial and W means waiver. Preserve unrecognized codes and distinguish blank flags, unmatched segments and unavailable data. This flag gives no measured depth or current cover.

For engineering/regulatory questions inspect `segment` and `permit_history.rows`. Preserve `cathodic_code`, MAOP, water depth, ROW/authority/bidirectional codes, lifecycle dates, endpoints, status, size, product, and operator. Cathodic code is raw: null = “not reported”; never infer/decode without an authoritative source.

Report `maop_psi` as the permit's maximum allowable operating pressure in psi. The permit may store it as text. A blank value means unreported. Preserve a reported zero. If several approvals share the latest date, the desktop and CLI show the first source row. Check `permit_history.rows` for the other entries.

Preserve exact complex/structure/segment IDs. Keep complex-level approvals separate from structure matches. If source and latest-permit statuses differ, report both with provenance. Missing enrichment means partial coverage. Use the asset commands for attributes and `spatial nearest|wells|profile|section` for numerical spatial relationships. Exclude rendered maps and geometry payloads.


When a current published pipeline inventory is available, `pipelines search` returns GIS length totals in feet and miles over every matching segment, independent of pagination. Check `summary.source`. Keep GIS attribute lengths separate from permit lengths and the geodesic length calculated by `spatial distance --segment <number>`.
