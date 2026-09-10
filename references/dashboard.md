# Gulf-wide numerical research

Use `dashboard [all|overview|wells|production|pipelines|platforms|applications|decommissioning]` for text/JSON statistics. This command does not render a dashboard or chart.

The aggregates cover spuds/status/depth/trajectory mix; annual production, producing-well counts and operator rankings; pipeline lengths/composition; platform installations/removals; application history; and decommissioning inventory/cost ranges. Read `snapshot`, `provenance`, and `warnings` with the selected aggregate.

Key definitions: Gulf boreholes have REGION_CODE G; deepwater is at least 1,000 ft; producing wells have positive oil, gas, or water; pipeline lengths count distinct physical segment identifiers. Pipeline source row count and unique segment count differ. Operator names are as reported, without parent-company consolidation.

Compare complete periods. Partial/current years and missing years are explicitly identified; missing years are not zeros. Production rankings distinguish latest complete year from all-time totals. Cost ranges are planning estimates, not legal liability or financial-assurance determinations.

The command uses the same eight source datasets for its snapshot and calculations even when only one aggregate family is returned. Use asset/well detail commands for supporting records behind a conclusion.
