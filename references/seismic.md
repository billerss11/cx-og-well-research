# Local seismic sections

`seismic volumes` lists volumes verified against the version 1 indexes under
`<data_dir>/seismic/volumes`. Use the volume ID for a section. `--survey ID`
filters by public survey ID. For public survey discovery, see [spatial.md](spatial.md).
An empty inventory can mean the local index is missing, unreadable or stale.
The skill reads existing indexes and SEG-Y files. It performs no downloads or indexing.

```powershell
conda run -n cxstreamlit --no-capture-output python $script seismic volumes
conda run -n cxstreamlit --no-capture-output python $script seismic section <volume-id> inline --number <inline>
conda run -n cxstreamlit --no-capture-output python $script seismic section <volume-id> crossline --number <crossline> --api <12-digit-api>
conda run -n cxstreamlit --no-capture-output python $script seismic section <volume-id> trace --number <trace-number> --sample-number <sample-number>
conda run -n cxstreamlit --no-capture-output python $script seismic section <volume-id> transect --start <longitude> <latitude> --end <longitude> <latitude>
```

Use `line` for a whole 2D line. Trace and sample numbers start at 1. Inline and
crossline labels follow the index. Transects project WGS84 endpoints into the
survey grid and sample along the geodesic. The same live trace can serve more
than one transect position. `section_distance_m` follows the transect or the
sequence of section positions with known coordinates.

The result counts section positions with live, missing and non-live traces.
Amplitude statistics use evenly selected positions and samples, with defaults
of 320 positions and 400 samples per live trace. Use `--max-traces` up to 640 and
`--max-samples` up to 800. `--sample-number` reads one exact sample at each
selected live trace. Min, max, mean and RMS use finite stored amplitudes. Check
`sampling`, `finite_sample_count` and `nonfinite_sample_count` before comparing
results. Report the sample domain, unit, datum and time reference from `vertical`.

Repeat `--api` for up to 40 exact APIs or pass a complete `--selection` before
`seismic`. The wellhead result gives the distance to the nearest live section
trace with coordinates. The tie tolerance is 1.5 times indexed trace spacing,
with a minimum of 15 m and a maximum of 100 m. The tie checks all section
positions, including those omitted from the amplitude summary.

Vertical ties require a documented mean sea level datum and a directional
survey that passes the strict MSL screen. Time ties also require an explicit
one-way or two-way time reference and a single dated, monotonic velocity survey
that starts at zero time and zero depth. Time conversion stays within that
survey and screens interpolation intervals for length and implied velocity.
Where the inputs agree, `points` can include directional survey stations,
automatically selected Paleo picks, reported WAR casing shoes and EOR
perforation endpoints. Preserve the source IDs and velocity survey date. A
calculated tie is a proximity and datum check. Reflector identification needs
separate evidence.
