@AGENTS.md

## Independent Testbox command

`uv run main.py testbox <KMZ-or-directory>` dispatches before the survey pipeline
and does not load `FileIndex`. `corrosions.data.testbox.Testbox` reads every KML
member in archive order without extraction, parses HTML descriptions with
`HTMLParser`, and gives structured `ExtendedData` precedence. It provides
`inspect()`, `to_dataframe(fields=None)` and
`export(output_dir=None, format="csv", fields=None)`.

Each placemark requires a nonempty `IDTag` and exactly one valid Point. All
records and duplicates remain in source order; extraction warns about duplicate
IDs and coordinates. Optional attributes remain text; empty values are null.
Export validates the complete input and selected fields before resolving the
output directory through `resolve_output_dir`. CSV uses UTF-8 BOM, Excel has one
sheet with text attributes, and JSON is an array of records. The `--inspect`
path prints the assessment without creating an output directory. See
`wiki/Testbox-KMZ.md` and `tests/test_testbox.py`.

Every Testbox export also writes `testbox-duplicate.csv` beside the main table:
filter `id_tag` with `duplicated(keep=False)` to retain every occurrence in source
order and the selected columns. Use UTF-8 BOM and write headers even with no matches.
