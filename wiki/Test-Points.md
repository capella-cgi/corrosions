# Test Points

`corrosions.data.testpoint.TestPoint` merges the soil / test point workbooks
(`data/SOIL DAN TP/*.xlsx`, one sheet per segment) into one table and links
every test point to its nearest testbox from `testbox.csv`
([Testbox KMZ](Testbox-KMZ.md)).

```bash
uv run main.py testbox Testbox     # once: writes output/testbox.csv
uv run main.py testpoint           # data/SOIL DAN TP + output/testbox.csv
uv run main.py testpoint "data/SOIL DAN TP" --testbox output/testbox.csv -o output
```

```python
from corrosions.data.testpoint import TestPoint

tp = TestPoint("data/SOIL DAN TP").load().merge().match_testbox("output/testbox.csv")
tp.save()  # -> dict of written paths
```

## Output

| File | Content |
| --- | --- |
| `merged_testpoint.xlsx` | One sheet `testpoint`: every row of every sheet that has data and a coordinate. Column order: `Source File`, `Source Sheet`, `No`, `Kode Test Point`, `Testbox name`, `Testbox distance (m)`, `Kode Test Point = Testbox`, `Segmen`, `Lokasi`, `Latitude`, `Longitude`, `Latitude (source)`, `Longitude (source)`, `Coordinate Note`, then the measurement columns and `Unparsed Values`. |
| `testpoint-assessment.xlsx` | `summary` (files, sheets, rows read, empty rows dropped, rows without coordinates dropped (missing / invalid), coordinates repaired, rows kept), `sheets` (header layout `Lnn`, rows read / empty / no-coordinate rows dropped / kept, `Has Latitude/Longitude`), `headers` (every source header, its position and merged name), `columns` (per merged column: sheets with it, header variants, value types, placeholders, text in numeric/date columns), `coordinates` (repaired coordinates with Excel row), `no coordinate` (dropped rows with Excel row and reason), `testbox excluded`. |
| `testbox-cleaned.csv` | The testbox reference actually used. |

## Rules

- **Headers.** `canonical_column` strips whitespace, writes `1,5m` as `1.5m`
  and names a blank or ` No` header `No`. A headerless `Unnamed: N` column is
  `Keterangan` when the sheet has none. Columns with different units
  (`DC Current (mA)` vs `DC Current (microA)`, `A DC`) or depths (`3m`) stay
  separate; sheets without a column get empty cells.
- **Empty rows.** A row with nothing but `No` filled is dropped (blank, `-`,
  `N/A` and `#REF!` count as empty).
- **Types.** Measurement columns become numbers (`3.66K` -> 3660). A value that
  is not one number (`N/A`, two readings such as `1. -1133 2. -699`) is left
  empty and kept as `<column>=<text>` in `Unparsed Values`. `Tanggal Survey`
  accepts Excel dates and `dd/mm/yyyy` text. Text columns are whitespace-trimmed.
- **Coordinates.** `fix_coordinate` reads the digits (latitude `5`-`9`,
  longitude `105`-`115`): it un-swaps latitude/longitude, restores a lost
  decimal point (`-613297` -> `-6.13297`) and a missing latitude minus sign.
  The raw values stay in `Latitude (source)` / `Longitude (source)` and the
  repair in `Coordinate Note`. A row still without a usable latitude and
  longitude (missing, or invalid after repair) is dropped; it is listed in
  `no_coordinate_rows` / the `no coordinate` sheet and counted in `summary`.
- **Testbox.** `load_testbox` drops every row whose `id_tag` occurs more than
  once. `Testbox name` is the nearest `id_tag` (haversine), `Testbox distance
  (m)` the distance; a tie prefers the testbox named by the point's code.
  `Kode Test Point = Testbox` says whether the code names that testbox
  (`same_code`: exact first; `0188` = `00188` only when the exact code is not
  itself a testbox ID, because some areas have both forms).
