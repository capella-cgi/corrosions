"""Read Testbox KMZ points without extracting archive members to disk."""

import math
import warnings
from pathlib import Path
from zipfile import BadZipFile, ZipFile
from collections import Counter
from html.parser import HTMLParser
from xml.etree import ElementTree as ET

import pandas as pd

from corrosions.utils.path_utils import resolve_output_dir


class _Description(HTMLParser):
    """Collect attribute assignments and two-cell HTML table rows."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.rows: list[list[str]] = []
        self.row: list[str] = []
        self.cell: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row = []
        if tag in {"td", "th"}:
            self.cell = []
        if tag in {"br", "tr", "p", "div"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"td", "th"} and self.cell is not None:
            self.row.append("".join(self.cell).strip())
            self.cell = None
        if tag == "tr" and len(self.row) == 2:
            self.rows.append(self.row)
        if tag in {"tr", "p", "div"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)
        else:
            self.parts.append(data)

    def attributes(self) -> dict[str, str | None]:
        result = {}
        for line in "".join(self.parts).splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
            else:
                continue
            if key.strip():
                result[key.strip()] = value.strip() or None
        for key, value in self.rows:
            if key:
                result[key] = value or None
        return result


class Testbox:
    """Inspect and export all placemarks in a KMZ file or recursive directory.

    Args:
        path: KMZ file or directory containing KMZ files.

    Inspection reports invalid records; extraction and export reject them.
    Duplicate IDs and coordinate pairs are retained in source order.
    """

    __test__ = False
    FIELDS = {
        "id_tag": "IDTag",
        "id_subwil": "IDSubWilay",
        "location_description": "LocationDe",
        "tahun_pasang": "TahunPasan",
        "jenis_anoda": "JenisAnoda",
        "jenis_protection": "JenisProte",
        "id_wilayah": "IDWilayah",
        "id_cluster": "IDCluster",
    }
    REQUIRED = ["id_tag", "latitude", "longitude"]
    GEOMETRIES = {
        "Point",
        "LineString",
        "LinearRing",
        "Polygon",
        "MultiGeometry",
        "Model",
        "Track",
        "MultiTrack",
    }

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._records: list[dict] = []
        self._attributes: list[dict[str, str | None]] = []
        self._issues: list[str] = []
        self._files: dict[str, int] = {}
        self._geometry: Counter = Counter()
        self._load()

    @staticmethod
    def _tag(element: ET.Element) -> str:
        return element.tag.rsplit("}", 1)[-1]

    def _load(self) -> None:
        if self.path.is_dir():
            files = sorted(
                (
                    p
                    for p in self.path.rglob("*")
                    if p.is_file() and p.suffix.lower() == ".kmz"
                ),
                key=lambda p: (
                    p.relative_to(self.path).as_posix().casefold(),
                    p.as_posix(),
                ),
            )
        elif self.path.is_file() and self.path.suffix.lower() == ".kmz":
            files = [self.path]
        else:
            raise ValueError(f"{self.path}: expected a KMZ file or directory")
        if not files:
            raise ValueError(f"{self.path}: no KMZ files found")
        for path in files:
            source = (
                path.relative_to(self.path).as_posix()
                if self.path.is_dir()
                else path.name
            )
            self._files[source] = 0
            try:
                with ZipFile(path) as archive:
                    members = [
                        m
                        for m in archive.infolist()
                        if not m.is_dir() and m.filename.lower().endswith(".kml")
                    ]
                    if not members:
                        raise ValueError(f"{source}: archive contains no KML documents")
                    for member in members:
                        label = f"{source}:{member.filename}"
                        try:
                            root = ET.fromstring(archive.read(member))
                        except (ET.ParseError, ValueError) as exc:
                            raise ValueError(f"{label}: malformed KML: {exc}") from exc
                        # Support namespaced and unqualified KML alike.
                        placemarks = [
                            e for e in root.iter() if self._tag(e) == "Placemark"
                        ]
                        for index, placemark in enumerate(placemarks, 1):
                            self._read_placemark(
                                placemark, source, f"{label}:placemark {index}"
                            )
            except (BadZipFile, OSError, RuntimeError, NotImplementedError) as exc:
                raise ValueError(f"{source}: cannot read KMZ: {exc}") from exc
            if not self._files[source]:
                raise ValueError(f"{source}: no placemarks found")

    def _read_placemark(self, placemark: ET.Element, source: str, label: str) -> None:
        parser = _Description()
        description = next(
            (e for e in placemark if self._tag(e) == "description"), None
        )
        if description is not None:
            parser.feed("".join(description.itertext()))
        attrs = parser.attributes()
        for extended in placemark:
            if self._tag(extended) != "ExtendedData":
                continue
            for element in extended.iter():
                tag = self._tag(element)
                name = element.get("name")
                if name and tag in {"Data", "SimpleData"}:
                    value = (
                        element
                        if tag == "SimpleData"
                        else next((e for e in element if self._tag(e) == "value"), None)
                    )
                    attrs[name.strip()] = (
                        ("".join(value.itertext()).strip() or None)
                        if value is not None
                        else None
                    )
        geometries = [e for e in placemark.iter() if self._tag(e) in self.GEOMETRIES]
        for geometry in geometries:
            self._geometry[self._tag(geometry)] += 1
        if not geometries:
            self._geometry["missing"] += 1
        latitude = longitude = None
        try:
            if len(geometries) != 1 or self._tag(geometries[0]) != "Point":
                raise ValueError("expected exactly one Point geometry")
            coordinates = [e for e in geometries[0] if self._tag(e) == "coordinates"]
            if len(coordinates) != 1:
                raise ValueError("expected exactly one Point coordinate")
            tuples = (coordinates[0].text or "").split()
            if len(tuples) != 1:
                raise ValueError("expected exactly one Point coordinate")
            parts = tuples[0].split(",")
            if len(parts) not in {2, 3}:
                raise ValueError("expected longitude,latitude[,altitude]")
            lon, lat = float(parts[0]), float(parts[1])
            if (
                not math.isfinite(lon)
                or not math.isfinite(lat)
                or not (-180 <= lon <= 180 and -90 <= lat <= 90)
            ):
                raise ValueError("coordinate outside valid longitude/latitude ranges")
            if len(parts) == 3 and not math.isfinite(float(parts[2])):
                raise ValueError("invalid altitude")
            longitude, latitude = lon, lat
        except ValueError as exc:
            self._issues.append(f"{label}: invalid Point: {exc}")
        if not attrs.get("IDTag"):
            self._issues.append(f"{label}: missing required IDTag")
        self._attributes.append(attrs)
        self._records.append(
            {
                "id_tag": attrs.get("IDTag"),
                "latitude": latitude,
                "longitude": longitude,
                "source_file": source,
            }
        )
        self._files[source] += 1

    def inspect(self) -> dict:
        """Return file, geometry, attribute, required-value and duplicate counts."""
        ids = Counter(r["id_tag"] for r in self._records if r["id_tag"])
        coordinates = Counter(
            (r["latitude"], r["longitude"])
            for r in self._records
            if r["latitude"] is not None
        )
        names = sorted({key for attrs in self._attributes for key in attrs})
        return {
            "file_count": len(self._files),
            "record_count": len(self._records),
            "files": self._files.copy(),
            "geometry_types": dict(self._geometry),
            "attributes": {
                name: sum(bool(a.get(name)) for a in self._attributes) for name in names
            },
            "required_value_issues": self._issues.copy(),
            "duplicate_id_tags": {
                key: count for key, count in ids.items() if count > 1
            },
            "duplicate_coordinate_pairs": sum(
                count > 1 for count in coordinates.values()
            ),
            "extra_coordinate_records": sum(
                count - 1 for count in coordinates.values()
            ),
        }

    def to_dataframe(self, fields: list[str] | None = None) -> pd.DataFrame:
        """Extract selected optional fields, retaining required and source columns.

        Args:
            fields: Optional output aliases or exact discovered attribute names.
                None selects all default fields; an empty list selects none.

        Raises:
            ValueError: A record is invalid or a selected field is unknown.
        """
        if self._issues:
            raise ValueError("\n".join(self._issues))
        selected = list(self.FIELDS)[1:] if fields is None else fields
        discovered = {key for attrs in self._attributes for key in attrs}
        columns = self.REQUIRED.copy()
        for field in selected:
            if field not in {*self.REQUIRED, "source_file", *self.FIELDS, *discovered}:
                raise ValueError(f"{self.path}: unknown selected field {field!r}")
            if field not in columns and field != "source_file":
                columns.append(field)
        columns.append("source_file")
        records = []
        for base, attrs in zip(self._records, self._attributes, strict=True):
            record = {
                column: attrs.get(self.FIELDS.get(column, column)) for column in columns
            }
            record.update(base)
            records.append(record)
        report = self.inspect()
        if report["duplicate_id_tags"] or report["duplicate_coordinate_pairs"]:
            warnings.warn(
                f"{self.path}: duplicate IDs {report['duplicate_id_tags']}; {report['duplicate_coordinate_pairs']} shared coordinate pairs; all records retained",
                UserWarning,
                stacklevel=2,
            )
        return pd.DataFrame(records, columns=columns)

    def export(
        self,
        output_dir: str | None = None,
        format: str = "csv",
        fields: list[str] | None = None,
    ) -> Path:
        """Write the selected table and a CSV of all rows with duplicated IDs.

        Args:
            output_dir: Output root, resolved through resolve_output_dir.
            format: csv (UTF-8 BOM), excel (one sheet), or json (record array).
            fields: Optional columns accepted by to_dataframe.

        Returns:
            Path of the exported table.
        """
        extensions = {"csv": "csv", "excel": "xlsx", "json": "json"}
        if format not in extensions:
            raise ValueError(f"Unknown export format: {format}")
        frame = self.to_dataframe(fields)
        target = Path(resolve_output_dir(output_dir)) / f"testbox.{extensions[format]}"
        if format == "csv":
            frame.to_csv(target, index=False, encoding="utf-8-sig")
        elif format == "excel":
            with pd.ExcelWriter(
                target,
                engine="xlsxwriter",
                engine_kwargs={
                    "options": {"strings_to_formulas": False, "strings_to_urls": False}
                },
            ) as writer:
                frame.to_excel(writer, sheet_name="Testbox", index=False)
        else:
            target.write_text(
                frame.to_json(
                    orient="records", force_ascii=False, indent=2, double_precision=15
                ),
                encoding="utf-8",
            )
        duplicates = frame.loc[frame["id_tag"].duplicated(keep=False)]
        duplicates.to_csv(
            target.with_name("testbox-duplicate.csv"), index=False, encoding="utf-8-sig"
        )
        return target
