"""Merge the multi-sheet soil / test point workbooks and link them to testboxes.

Test point workbooks (``data/SOIL DAN TP/*.xlsx``) hold one sheet per segment,
and the sheets do not share one header layout. ``TestPoint`` reads every sheet,
aligns header names that mean the same thing (whitespace, ``1,5m`` vs
``1.5m``, a blank ``No`` header), records every header variant
(``header_report``) and every column's value types (``column_report``), merges
all sheets into one table, repairs coordinates that are clearly mistyped, and
gives each test point its nearest testbox (``Testbox name`` = ``id_tag``) and
the distance to it.
"""

import math
import re
from pathlib import Path
from typing import Self

import numpy as np
import pandas as pd

from corrosions.utils.geo_utils import calculate_distance, parse_coordinate
from corrosions.utils.path_utils import resolve_output_dir


DEFAULT_DATA_DIR = "data/SOIL DAN TP"

# Survey area (Jakarta, Banten, West Java): south of the equator.
LATITUDE_RANGE: tuple[float, float] = (-9.0, -5.0)
LONGITUDE_RANGE: tuple[float, float] = (105.0, 115.0)

TEXT_COLUMNS: tuple[str, ...] = (
    "Kode Test Point",
    "Segmen",
    "Lokasi",
    "Sistem Proteksi",
    "Jenis Permukaan",
    "Keterangan",
)
DATE_COLUMNS: tuple[str, ...] = ("Tanggal Survey",)
COORDINATE_COLUMNS: tuple[str, ...] = ("Latitude", "Longitude")

SOURCE_COLUMNS: tuple[str, ...] = ("Source File", "Source Sheet")
TESTBOX_COLUMNS: tuple[str, ...] = (
    "Testbox name",
    "Testbox distance (m)",
    "Kode Test Point = Testbox",
)
COORDINATE_NOTE_COLUMNS: tuple[str, ...] = (
    "Latitude (source)",
    "Longitude (source)",
    "Coordinate Note",
)
# Testbox link right of the test point code, coordinate repair right of the
# coordinates.
LEADING_COLUMNS: tuple[str, ...] = (
    *SOURCE_COLUMNS,
    "No",
    "Kode Test Point",
    *TESTBOX_COLUMNS,
    "Segmen",
    "Lokasi",
    "Latitude",
    "Longitude",
    *COORDINATE_NOTE_COLUMNS,
)
UNPARSED_COLUMN = "Unparsed Values"

# Text that only means "no value".
MISSING_TEXT = {"", "-", "n/a", "na", "#ref!", "#n/a", "#value!", "nan", "none"}

_THOUSANDS = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*[kK]\s*$")
_TESTBOX_CODE = re.compile(r"^(\d{5})-TBX-(\d+)$", re.IGNORECASE)


def canonical_column(name: object) -> str:
    """Return the merged column name for a source header.

    Strips whitespace, writes ``1,5m`` as ``1.5m``, and names a blank header
    ``No`` (the row counter in the first column).

    Args:
        name: Header cell as read by pandas.

    Returns:
        str: Canonical column name.
    """
    text = re.sub(r"\s+", " ", str(name)).strip()
    if text in ("", "No"):
        return "No"
    return text.replace("1,5m", "1.5m")


def parse_number(value) -> float | None:
    """Return a measurement as a float, or ``None``.

    Accepts numbers, numeric text and a ``k`` suffix (``3.66K`` -> 3660).
    Anything else (``N/A``, ``#REF!``, two readings such as ``-714 / -587``)
    gives ``None``.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, np.number)):
        return None if pd.isna(value) else float(value)
    text = str(value).strip().replace(",", ".")
    try:
        return float(text)
    except ValueError:
        pass
    match = _THOUSANDS.match(text)
    return float(match.group(1)) * 1000 if match else None


def is_missing(value) -> bool:
    """Return whether a cell holds no value (NaN, blank or placeholder text)."""
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip().lower() in MISSING_TEXT
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def normalize_code(value) -> str | None:
    """Return a test point code in the testbox ``id_tag`` form.

    Removes whitespace and pads the serial to five digits
    (``42186-TBX-0018`` -> ``42186-TBX-00018``). Codes that are not testbox
    codes (``TP 12``) are returned stripped.
    """
    if is_missing(value):
        return None
    text = re.sub(r"\s+", "", str(value))
    match = _TESTBOX_CODE.match(text)
    if match is None:
        return re.sub(r"\s+", " ", str(value)).strip()
    return f"{match.group(1)}-TBX-{int(match.group(2)):05d}"


def same_code(code, id_tag, known: set[str] | frozenset[str] = frozenset()) -> bool:
    """Return whether a test point code names the testbox ``id_tag``.

    The exact code (whitespace removed) is compared first. Only a code that
    is not itself a known ``id_tag`` is compared in padded form
    (``15710-TBX-0188`` vs ``15710-TBX-00188``), because some areas have both
    forms as different testboxes.

    Args:
        code: Raw ``Kode Test Point``.
        id_tag: Testbox ``id_tag``.
        known: Every ``id_tag`` of the reference.
    """
    if is_missing(code) or is_missing(id_tag):
        return False
    exact = re.sub(r"\s+", "", str(code))
    if exact == str(id_tag).strip():
        return True
    return exact not in known and normalize_code(code) == normalize_code(id_tag)


def _mantissa(value: float) -> float | None:
    """Return ``|value|`` with its decimal point after the first digit."""
    if value == 0 or not np.isfinite(value):
        return None
    return abs(value) / 10 ** math.floor(math.log10(abs(value)))


def _latitude_like(mantissa: float | None) -> bool:
    return mantissa is not None and -LATITUDE_RANGE[1] <= mantissa <= -LATITUDE_RANGE[0]


def _longitude_like(mantissa: float | None) -> bool:
    return mantissa is not None and (
        LONGITUDE_RANGE[0] / 100 <= mantissa <= LONGITUDE_RANGE[1] / 100
    )


def fix_coordinate(lat, lon) -> tuple[float | None, float | None, str]:
    """Return a repaired ``(latitude, longitude, note)`` for one test point.

    The digits decide: a latitude reads ``5``-``9`` (``-6.2``), a longitude
    ``105``-``115``. Repairs latitude and longitude swapped, a lost decimal
    point (``-613297`` -> ``-6.13297``) and a missing minus sign on the
    latitude (the survey area is south of the equator). A pair whose digits
    fit neither gives ``None`` coordinates and an ``invalid`` note.

    Args:
        lat: Raw latitude cell.
        lon: Raw longitude cell.

    Returns:
        tuple: Latitude, longitude and a note (empty when nothing changed).
    """
    latitude, longitude = parse_coordinate(lat), parse_coordinate(lon)
    if latitude is None or longitude is None:
        return None, None, "missing coordinate"
    notes = []
    lat_digits, lon_digits = _mantissa(latitude), _mantissa(longitude)
    if _longitude_like(lat_digits) and _latitude_like(lon_digits):
        latitude, longitude = longitude, latitude
        lat_digits, lon_digits = lon_digits, lat_digits
        notes.append("swapped latitude/longitude")
    if (
        lat_digits is None
        or lon_digits is None
        or not (_latitude_like(lat_digits) and _longitude_like(lon_digits))
    ):
        return None, None, "invalid coordinate"
    fixed_lat, fixed_lon = -lat_digits, lon_digits * 100
    if latitude > 0:
        notes.append("added minus sign to latitude")
    if not math.isclose(abs(latitude), lat_digits):
        notes.append("moved latitude decimal point")
    if longitude < 0:
        notes.append("removed minus sign from longitude")
    if not math.isclose(abs(longitude), fixed_lon):
        notes.append("moved longitude decimal point")
    return fixed_lat, fixed_lon, "; ".join(notes)


def load_testbox(filepath: str | Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return the testbox reference without ambiguous IDs, and the dropped rows.

    Every row whose ``id_tag`` occurs more than once is dropped (the same ID
    at different places cannot name one location), as are rows without a
    usable coordinate.

    Args:
        filepath: ``testbox.csv`` written by ``Testbox.export``.

    Returns:
        tuple: ``(reference, excluded)``; ``excluded`` has a ``reason`` column.
    """
    frame = pd.read_csv(filepath, encoding="utf-8-sig", dtype={"id_tag": str})
    frame["id_tag"] = frame["id_tag"].str.strip()
    frame["latitude"] = pd.to_numeric(frame["latitude"], errors="coerce")
    frame["longitude"] = pd.to_numeric(frame["longitude"], errors="coerce")
    duplicated = frame["id_tag"].duplicated(keep=False)
    no_point = frame["latitude"].isna() | frame["longitude"].isna()
    excluded = frame.loc[duplicated | no_point].copy()
    excluded["reason"] = np.where(
        duplicated[excluded.index], "duplicate id_tag", "missing coordinate"
    )
    return frame.loc[~(duplicated | no_point)].reset_index(drop=True), excluded


def nearest_testbox(
    latitude: pd.Series,
    longitude: pd.Series,
    testbox: pd.DataFrame,
    codes: pd.Series | None = None,
) -> pd.DataFrame:
    """Return the nearest testbox ``id_tag`` and its distance for each point.

    When several testboxes share the nearest position, the one whose
    ``id_tag`` equals the point's code is preferred.

    Args:
        latitude: Test point latitudes (NaN gives no match).
        longitude: Test point longitudes.
        testbox: Reference with ``id_tag``, ``latitude``, ``longitude``.
        codes: Optional raw test point codes (``Kode Test Point``), same index.

    Returns:
        pd.DataFrame: ``Testbox name`` and ``Testbox distance (m)``, same index.
    """
    result = pd.DataFrame(
        {"Testbox name": pd.Series(dtype=object), "Testbox distance (m)": np.nan},
        index=latitude.index,
    )
    valid = latitude.notna() & longitude.notna()
    if not valid.any() or testbox.empty:
        return result
    distances = np.asarray(
        calculate_distance(
            latitude[valid].to_numpy(float)[:, None],
            longitude[valid].to_numpy(float)[:, None],
            testbox["latitude"].to_numpy(float)[None, :],
            testbox["longitude"].to_numpy(float)[None, :],
        )
    )
    ids = testbox["id_tag"].to_numpy()
    known = set(ids)
    names, best = [], distances.min(axis=1)
    for row, label in enumerate(latitude[valid].index):
        tied = np.flatnonzero(np.isclose(distances[row], best[row], rtol=0, atol=1e-6))
        code = None if codes is None else codes.get(label)
        own = [i for i in tied if same_code(code, ids[i], known)]
        names.append(ids[own[0] if own else tied[0]])
    result.loc[valid, "Testbox name"] = names
    result.loc[valid, "Testbox distance (m)"] = np.round(best, 2)
    return result


class TestPoint:
    """Merge every sheet of the test point workbooks into one table.

    Example:
        >>> tp = TestPoint("data/SOIL DAN TP").load().merge()
        >>> tp.match_testbox("output/testbox.csv").save()
    """

    __test__ = False  # not a pytest test class

    def __init__(self, data_dir: str | Path = DEFAULT_DATA_DIR) -> None:
        self.data_dir = Path(data_dir)
        if not self.data_dir.is_dir():
            raise FileNotFoundError(f"Test point directory not found: {data_dir}")
        self.files = sorted(
            p
            for p in self.data_dir.glob("*.xlsx")
            if not p.name.startswith(("~$", "merged_"))
        )
        if not self.files:
            raise FileNotFoundError(f"No .xlsx files in {data_dir}")
        self.sheets: list[pd.DataFrame] = []
        self.header_report = pd.DataFrame()
        self.sheet_report = pd.DataFrame()
        self.column_report = pd.DataFrame()
        self.df = pd.DataFrame()
        self.testbox = pd.DataFrame()
        self.testbox_excluded = pd.DataFrame()
        self.no_coordinate_rows = pd.DataFrame()
        self.summary: dict[str, int] = {}
        self.loaded = False
        self.merged = False

    def load(self) -> Self:
        """Read every sheet, align header names and record every header.

        A headerless column (``Unnamed: N``) with values is named
        ``Keterangan`` when the sheet has no ``Keterangan`` column.
        """
        headers, sheets, summary = [], [], []
        for path in self.files:
            for sheet, frame in pd.read_excel(
                path, sheet_name=None, dtype=object
            ).items():
                renamed = {}
                canonical = [canonical_column(c) for c in frame.columns]
                for position, (source, name) in enumerate(
                    zip(frame.columns, canonical)
                ):
                    if name.startswith("Unnamed:") and "Keterangan" not in canonical:
                        name = "Keterangan"
                    renamed[source] = name
                    headers.append(
                        {
                            "Source File": path.name,
                            "Source Sheet": sheet,
                            "Position": position + 1,
                            "Source Header": str(source),
                            "Merged Column": name,
                            "Renamed": str(source) != name,
                            "Non-empty Cells": int(
                                frame[source].map(lambda v: not is_missing(v)).sum()
                            ),
                        }
                    )
                frame = frame.rename(columns=renamed)
                frame.insert(0, "Source Sheet", sheet)
                frame.insert(0, "Source File", path.name)
                frame["_excel_row"] = frame.index + 2
                sheets.append(frame)
                summary.append(
                    {
                        "Source File": path.name,
                        "Source Sheet": sheet,
                        "Columns": len(frame.columns) - 3,
                        "Header": " | ".join(str(c) for c in renamed),
                        "Rows Read": len(frame),
                        "Has Latitude/Longitude": {"Latitude", "Longitude"}
                        <= set(renamed.values()),
                    }
                )
        self.sheets = sheets
        self.header_report = pd.DataFrame(headers)
        sheet_report = pd.DataFrame(summary)
        sheet_report["Header Layout"] = (
            sheet_report.groupby("Header", sort=False).ngroup() + 1
        ).map(lambda n: f"L{n:02d}")
        self.sheet_report = sheet_report
        self.loaded = True
        return self

    def merge(self) -> Self:
        """Merge the loaded sheets, drop empty rows and coerce value types.

        A row is empty when nothing but ``No`` is filled. A row without a
        usable coordinate (missing, or invalid after ``fix_coordinate``) is
        dropped too and kept in ``no_coordinate_rows``; ``summary`` counts both. Measurement columns
        become numbers; a value that is not one number (``N/A``, two readings)
        is left empty there and kept as text in ``Unparsed Values``. Dates
        accept Excel dates and ``dd/mm/yyyy`` text.
        """
        if not self.loaded:
            self.load()
        merged = pd.concat(self.sheets, ignore_index=True, sort=False)
        data_columns = [
            c for c in merged.columns if c not in (*SOURCE_COLUMNS, "No", "_excel_row")
        ]
        empty = merged[data_columns].map(is_missing).all(axis=1)
        dropped = merged.loc[empty].groupby(["Source File", "Source Sheet"]).size()
        self.sheet_report["Empty Rows Dropped"] = [
            int(dropped.get((f, s), 0))
            for f, s in zip(
                self.sheet_report["Source File"], self.sheet_report["Source Sheet"]
            )
        ]
        merged = merged.loc[~empty].reset_index(drop=True)

        self.column_report = self._column_report(merged)

        unparsed = [[] for _ in range(len(merged))]
        numeric = [
            c
            for c in merged.columns
            if c
            not in (
                *SOURCE_COLUMNS,
                *TEXT_COLUMNS,
                *DATE_COLUMNS,
                *COORDINATE_COLUMNS,
                "_excel_row",
            )
        ]
        for column in numeric:
            values = []
            for position, value in enumerate(merged[column]):
                number = parse_number(value)
                if number is None and not is_missing(value):
                    unparsed[position].append(f"{column}={str(value).strip()}")
                values.append(number)
            merged[column] = pd.to_numeric(pd.Series(values, dtype=float))
        merged["No"] = merged["No"].astype("Int64")
        for column in TEXT_COLUMNS:
            if column in merged:
                merged[column] = merged[column].map(
                    lambda v: (
                        None if is_missing(v) else re.sub(r"\s+", " ", str(v)).strip()
                    )
                )
        for column in DATE_COLUMNS:
            if column in merged:
                merged[column] = merged[column].map(_parse_date)

        fixed = [
            fix_coordinate(a, b)
            for a, b in zip(merged["Latitude"], merged["Longitude"])
        ]
        merged["Latitude (source)"] = merged["Latitude"]
        merged["Longitude (source)"] = merged["Longitude"]
        merged["Latitude"] = pd.Series([f[0] for f in fixed], dtype=float)
        merged["Longitude"] = pd.Series([f[1] for f in fixed], dtype=float)
        merged["Coordinate Note"] = [f[2] or None for f in fixed]
        merged[UNPARSED_COLUMN] = ["; ".join(u) or None for u in unparsed]

        no_point = merged["Latitude"].isna() | merged["Longitude"].isna()
        self.no_coordinate_rows = (
            merged.loc[
                no_point,
                [
                    *SOURCE_COLUMNS,
                    "_excel_row",
                    "No",
                    "Kode Test Point",
                    "Lokasi",
                    "Latitude (source)",
                    "Longitude (source)",
                    "Coordinate Note",
                ],
            ]
            .rename(columns={"_excel_row": "Excel Row", "Coordinate Note": "Reason"})
            .reset_index(drop=True)
        )
        merged = merged.loc[~no_point].reset_index(drop=True)
        keys = list(
            zip(self.sheet_report["Source File"], self.sheet_report["Source Sheet"])
        )
        no_point_counts = self.no_coordinate_rows.groupby(
            ["Source File", "Source Sheet"]
        ).size()
        kept = merged.groupby(["Source File", "Source Sheet"]).size()
        self.sheet_report["No Coordinate Rows Dropped"] = [
            int(no_point_counts.get(k, 0)) for k in keys
        ]
        self.sheet_report["Rows Kept"] = [int(kept.get(k, 0)) for k in keys]
        reasons = self.no_coordinate_rows["Reason"]
        self.summary = {
            "files": len(self.files),
            "sheets": len(self.sheet_report),
            "rows_read": int(self.sheet_report["Rows Read"].sum()),
            "empty_rows_dropped": int(self.sheet_report["Empty Rows Dropped"].sum()),
            "no_coordinate_rows_dropped": len(self.no_coordinate_rows),
            "missing_coordinate": int((reasons == "missing coordinate").sum()),
            "invalid_coordinate": int((reasons == "invalid coordinate").sum()),
            "coordinates_repaired": int(merged["Coordinate Note"].notna().sum()),
            "rows_kept": len(merged),
        }
        for column in (
            "Testbox name",
            "Testbox distance (m)",
            "Kode Test Point = Testbox",
        ):
            merged[column] = None

        rest = [
            c
            for c in merged.columns
            if c not in (*LEADING_COLUMNS, UNPARSED_COLUMN, "_excel_row")
        ]
        self.df = merged.reindex(
            columns=[*LEADING_COLUMNS, *rest, UNPARSED_COLUMN, "_excel_row"]
        )
        self.merged = True
        return self

    def _column_report(self, merged: pd.DataFrame) -> pd.DataFrame:
        """Return per merged column: sheets, header variants and value types."""
        records = []
        headers = self.header_report
        n_sheets = len(self.sheet_report)
        for column in merged.columns:
            if column in (*SOURCE_COLUMNS, "_excel_row"):
                continue
            rows = headers.loc[headers["Merged Column"] == column]
            values = merged[column]
            filled = values[~values.map(is_missing)]
            types = filled.map(lambda v: type(v).__name__).value_counts()
            text = filled[filled.map(lambda v: isinstance(v, str))]
            if column in (*TEXT_COLUMNS, *COORDINATE_COLUMNS, *DATE_COLUMNS):
                odd = text if column in DATE_COLUMNS else text.iloc[0:0]
            else:
                odd = text
            placeholders = values[
                values.map(
                    lambda v: isinstance(v, str) and is_missing(v) and v.strip() != ""
                )
            ]
            records.append(
                {
                    "Merged Column": column,
                    "Sheets With Column": rows[["Source File", "Source Sheet"]]
                    .drop_duplicates()
                    .shape[0],
                    "Sheets Without Column": n_sheets
                    - rows[["Source File", "Source Sheet"]].drop_duplicates().shape[0],
                    "Source Header Variants": " | ".join(
                        repr(v) for v in sorted(rows["Source Header"].unique())
                    ),
                    "Filled Values": len(filled),
                    "Value Types": ", ".join(f"{k}: {v}" for k, v in types.items()),
                    "Mixed Types": len(types) > 1
                    and not set(types.index) <= {"int", "float"},
                    "Placeholder Values": ", ".join(
                        f"{k!r}: {v}"
                        for k, v in placeholders.str.strip().value_counts().items()
                    ),
                    "Text In Numeric/Date Column": ", ".join(
                        repr(v) for v in odd.str.strip().unique()[:10]
                    ),
                }
            )
        return pd.DataFrame(records)

    def match_testbox(self, testbox_csv: str | Path) -> Self:
        """Add the nearest testbox ``id_tag`` and the distance to it.

        Also sets ``Kode Test Point = Testbox``: whether the test point's own
        code is that nearest testbox (``same_code``).

        Args:
            testbox_csv: ``testbox.csv``; duplicate IDs are dropped first
                (``load_testbox``).
        """
        if not self.merged:
            self.merge()
        self.testbox, self.testbox_excluded = load_testbox(testbox_csv)
        codes = self.df["Kode Test Point"]
        known = set(self.testbox["id_tag"])
        nearest = nearest_testbox(
            self.df["Latitude"], self.df["Longitude"], self.testbox, codes
        )
        df = self.df.copy()
        df["Testbox name"] = nearest["Testbox name"]
        df["Testbox distance (m)"] = nearest["Testbox distance (m)"]
        df["Kode Test Point = Testbox"] = [
            None if pd.isna(name) else same_code(code, name, known)
            for code, name in zip(codes, df["Testbox name"])
        ]
        self.df = df
        return self

    def coordinate_report(self) -> pd.DataFrame:
        """Return the kept rows whose coordinates were repaired."""
        columns = [
            *SOURCE_COLUMNS,
            "_excel_row",
            "Kode Test Point",
            "Latitude (source)",
            "Longitude (source)",
            "Latitude",
            "Longitude",
            "Coordinate Note",
            "Testbox name",
            "Testbox distance (m)",
        ]
        rows = self.df.loc[self.df["Coordinate Note"].notna(), columns]
        return rows.rename(columns={"_excel_row": "Excel Row"})

    def save(self, output_dir: str | None = None) -> dict[str, Path]:
        """Write the merged table, the assessment and the testbox reference.

        Files under ``resolve_output_dir(output_dir)``:
        ``merged_testpoint.xlsx`` (one sheet), ``testpoint-assessment.xlsx``
        (``summary``, ``sheets``, ``headers``, ``columns``, ``coordinates``,
        ``no coordinate``, ``testbox excluded``) and ``testbox-cleaned.csv`` when testboxes were matched.

        Returns:
            dict: Written paths by name.
        """
        if not self.merged:
            self.merge()
        target = Path(resolve_output_dir(output_dir))
        paths = {
            "merged": target / "merged_testpoint.xlsx",
            "assessment": target / "testpoint-assessment.xlsx",
        }
        merged = self.df.drop(columns="_excel_row")
        with pd.ExcelWriter(paths["merged"], engine="openpyxl") as writer:
            merged.to_excel(writer, sheet_name="testpoint", index=False)
        with pd.ExcelWriter(paths["assessment"], engine="openpyxl") as writer:
            pd.DataFrame(
                {"Item": list(self.summary), "Count": list(self.summary.values())}
            ).to_excel(writer, sheet_name="summary", index=False)
            self.sheet_report.to_excel(writer, sheet_name="sheets", index=False)
            self.header_report.to_excel(writer, sheet_name="headers", index=False)
            self.column_report.to_excel(writer, sheet_name="columns", index=False)
            self.coordinate_report().to_excel(
                writer, sheet_name="coordinates", index=False
            )
            self.no_coordinate_rows.to_excel(
                writer, sheet_name="no coordinate", index=False
            )
            self.testbox_excluded.to_excel(
                writer, sheet_name="testbox excluded", index=False
            )
        if not self.testbox.empty:
            paths["testbox"] = target / "testbox-cleaned.csv"
            self.testbox.to_csv(paths["testbox"], index=False, encoding="utf-8-sig")
        return paths


def _parse_date(value):
    """Return a date from an Excel date or ``dd/mm/yyyy`` text, else ``None``."""
    if is_missing(value):
        return None
    parsed = pd.to_datetime(value, dayfirst=True, errors="coerce")
    return None if pd.isna(parsed) else parsed.date()
