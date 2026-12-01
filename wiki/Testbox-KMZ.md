# Testbox KMZ

Inspect and export Testbox point records independently of the CIPS/PCM/ACVG
pipeline. The reader uses the existing pandas and Excel dependencies and Python's
standard-library ZIP, XML and HTML parsers.

## Command line

```powershell
uv run main.py testbox Testbox --inspect
uv run main.py testbox Testbox
uv run main.py testbox "Testbox/Testbox Bekasi.kmz" --format excel
uv run main.py testbox Testbox --format json
uv run main.py testbox Testbox --fields id_subwil jenis_anoda
uv run main.py testbox Testbox --fields id_cluster OBJECTID --output-dir output/testbox
```

One positional input accepts a KMZ file or a directory. Directories are scanned
recursively for `.kmz`, ignoring extension case, and sorted by relative path
ignoring case, with a case-sensitive tie break. Each archive's KML documents are
read in archive order, then placemarks in document order. Archive members are
read in memory; their paths are never extracted to disk.

| Option | Default | Effect |
| --- | --- | --- |
| `--inspect` | off | Print assessment as JSON without writing an export. Invalid records are reported and the command exits unsuccessfully. |
| `--format csv\|excel\|json` | `csv` | Write `testbox.csv`, `testbox.xlsx`, or `testbox.json`. |
| `--fields [FIELD ...]` | all default optional columns | Select columns, keeping `id_tag`, `latitude`, `longitude` first and `source_file` last. With no field values, only those four columns remain. |
| `-o`, `--output-dir` | `<cwd>/output` | Output root, resolved through the shared output helper. |

## Fields and values

The default column order is the order below. Optional fields can be selected by
output alias; additional discovered attributes can be selected by exact source
name and retain that name as their column header. Required columns always remain.

| Output column | Source | Required |
| --- | --- | --- |
| `id_tag` | `IDTag` | yes |
| `latitude` | Point latitude | yes |
| `longitude` | Point longitude | yes |
| `id_subwil` | `IDSubWilay` | no |
| `location_description` | `LocationDe` | no |
| `tahun_pasang` | `TahunPasan` | no |
| `jenis_anoda` | `JenisAnoda` | no |
| `jenis_protection` | `JenisProte` | no |
| `id_wilayah` | `IDWilayah` | no |
| `id_cluster` | `IDCluster` | no |
| `source_file` | Relative path for directory inputs; filename for single inputs | generated |

HTML descriptions support `attribute = value` lines (including bold labels and
`BR` separators) and two-cell table rows. Structured KML `Data/value` and
`SchemaData/SimpleData` attributes override description values, including empty
structured values. Surrounding whitespace is trimmed, HTML entities are decoded,
and all attributes remain text, including identifiers with leading zeroes.

Coordinates come only from Point geometry in KML longitude,latitude[,altitude]
order. Longitude must be finite and between -180 and 180, latitude finite and
between -90 and 90. A supplied altitude must be finite and is omitted from the
table. Zero coordinates are valid.

Missing optional values become blank CSV/Excel cells or JSON `null`. CSV uses
UTF-8 with BOM. Excel has one `Testbox` worksheet and stores attributes as text,
including strings beginning with `=`. JSON is an array of objects.

## Validation and assessment

Every placemark requires a nonempty ID tag and exactly one Point geometry with
exactly one coordinate tuple. Missing geometry, other geometry types, multiple
points, malformed archives/KML, empty inputs and unknown selected fields fail
with a source-specific diagnostic. Record diagnostics include the archive,
KML member and placemark number. Validation happens before writing any export,
so an existing export remains intact when input validation fails.

`--inspect` reports the number of files and records, counts per file, geometry
type counts, each discovered attribute's nonempty count, required-value issues,
duplicated ID tags with their occurrence counts, the count of shared coordinate
pairs, and extra coordinate records beyond the first occurrence. Inspection
reports invalid records before exiting unsuccessfully. The Python `inspect()`
method returns these issues for callers to review.

All duplicates are retained. Export and DataFrame extraction issue a warning
when IDs or coordinate pairs are duplicated. Selecting fields only chooses
columns; it never filters records.

Every export format also writes `testbox-duplicate.csv` in the output directory.
This UTF-8 BOM CSV contains every row whose `id_tag` occurs more than once,
including the first occurrence, with the same selected columns and source order
as the main table. Shared coordinates alone do not qualify a row. When all IDs
are unique, the duplicate CSV contains headers only; inspection writes no files.

The nine local Testbox KMZ files were verified to contain 5,004 points and 53
attributes. There are six duplicated ID tags and 201 shared coordinate pairs
(210 records beyond the first occurrence). `JenisProte` and `IDWilayah` have
5,004 nonempty values; `IDCluster` has 4,958, leaving 46 null output values.

## Python API

```python
from corrosions.data.testbox import Testbox

testbox = Testbox("Testbox")
report = testbox.inspect()
frame = testbox.to_dataframe()
subset = testbox.to_dataframe(fields=["id_subwil", "jenis_anoda", "OBJECTID"])
path = testbox.export(output_dir="output", format="json", fields=["id_cluster"])
```

See [API Reference](API-Reference.md#corrosionsdatatestbox) for signatures and
[Required Columns](Required-Columns.md) for the survey pipeline's separate input
contracts.
