"""Test merging the multi-sheet test point workbooks and the testbox link."""

import importlib.util
import sys
from pathlib import Path

import pandas as pd
import pytest

from corrosions.data.testpoint import (
    TestPoint,
    canonical_column,
    fix_coordinate,
    load_testbox,
    normalize_code,
    parse_number,
    same_code,
)


def workbook(path: Path, sheets: dict[str, pd.DataFrame]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        for name, frame in sheets.items():
            frame.to_excel(writer, sheet_name=name, index=False)
    return path


@pytest.fixture
def data(tmp_path):
    directory = tmp_path / "tp"
    workbook(
        directory / "A.xlsx",
        {
            "01": pd.DataFrame(
                {
                    "No": [1, 2, 3, 4],
                    "Kode Test Point": ["10000-TBX-00001 ", "TP 1", None, "TP 2"],
                    "Lokasi ": ["x", "y", None, "w"],
                    "Latitude": [-6.2, 106.81, None, None],
                    "Longitude": [106.8, -6.21, None, " "],
                    "Soil Resistivity (Ω.m) (1,5m)": [10, "3.66K", None, 5],
                    "Pipa (-mV vs CSE)": [-800, "1. -700 2. -650", None, -1],
                    "Tanggal Survey": ["17/11/2026", None, None, None],
                }
            ),
            "02": pd.DataFrame(
                {
                    " No": [1],
                    "Kode Test Point": ["10000-TBX-0002"],
                    "Lokasi": ["z"],
                    "Latitude": [-620000],
                    "Longitude": [106.9],
                    "Soil Resistivity (Ω.m) (1.5m)": ["N/A"],
                    "Pipa (-mV vs CSE)": [-900],
                    "Unnamed: 7": ["note"],
                }
            ),
        },
    )
    testbox = tmp_path / "testbox.csv"
    pd.DataFrame(
        {
            "id_tag": ["10000-TBX-00001", "10000-TBX-00002", "DUP", "DUP"],
            "latitude": [-6.2001, -6.2, -6.21, -6.3],
            "longitude": [106.8, 106.9, 106.81, 106.8],
        }
    ).to_csv(testbox, index=False, encoding="utf-8-sig")
    return directory, testbox


def test_helpers():
    assert canonical_column(" No") == "No"
    assert canonical_column("Unnamed: 0") == "Unnamed: 0"
    assert canonical_column("Lokasi ") == "Lokasi"
    assert (
        canonical_column("Soil Resistivity (Ω.m) (1,5m)")
        == "Soil Resistivity (Ω.m) (1.5m)"
    )
    assert parse_number("3.66K") == 3660
    assert parse_number("N/A") is None
    assert parse_number("-714 / -587") is None
    assert normalize_code(" 42186-TBX-0018 \n") == "42186-TBX-00018"
    assert normalize_code("TP 12 ") == "TP 12"
    assert same_code("15710-TBX-0188", "15710-TBX-00188")
    assert not same_code(
        "15710-TBX-0188", "15710-TBX-00188", {"15710-TBX-0188", "15710-TBX-00188"}
    )


@pytest.mark.parametrize(
    ("lat", "lon", "expected", "note"),
    [
        (-6.2, 106.8, (-6.2, 106.8), ""),
        (107.45, -6.44, (-6.44, 107.45), "swapped latitude/longitude"),
        (
            107.45,
            -6449616,
            (-6.449616, 107.45),
            "swapped latitude/longitude; moved latitude decimal point",
        ),
        (6.72, 108.27, (-6.72, 108.27), "added minus sign to latitude"),
        (-613297, 106.32, (-6.13297, 106.32), "moved latitude decimal point"),
        (" ", 106.0, (None, None), "missing coordinate"),
        (-2.0, 106.0, (None, None), "invalid coordinate"),
    ],
)
def test_fix_coordinate(lat, lon, expected, note):
    latitude, longitude, got = fix_coordinate(lat, lon)
    assert got == note
    if expected[0] is None:
        assert latitude is None and longitude is None
    else:
        assert latitude == pytest.approx(expected[0])
        assert longitude == pytest.approx(expected[1])


def test_load_testbox_drops_duplicate_ids(data):
    _, testbox = data
    reference, excluded = load_testbox(testbox)
    assert reference["id_tag"].tolist() == ["10000-TBX-00001", "10000-TBX-00002"]
    assert excluded["reason"].tolist() == ["duplicate id_tag", "duplicate id_tag"]


def test_merge_and_match(data, tmp_path):
    directory, testbox = data
    tp = TestPoint(directory).load().merge().match_testbox(testbox)
    df = tp.df
    # the all-empty row and the "TP 2" row without coordinates are gone
    assert len(df) == 3
    assert tp.sheet_report["Empty Rows Dropped"].tolist() == [1, 0]
    assert tp.sheet_report["No Coordinate Rows Dropped"].tolist() == [1, 0]
    assert tp.sheet_report["Rows Kept"].tolist() == [2, 1]
    assert tp.no_coordinate_rows["Kode Test Point"].tolist() == ["TP 2"]
    assert tp.no_coordinate_rows["Excel Row"].tolist() == [5]
    assert tp.summary["rows_read"] == 5
    assert tp.summary["no_coordinate_rows_dropped"] == 1
    assert tp.summary["missing_coordinate"] == 1
    assert tp.summary["rows_kept"] == 3
    assert df["Latitude"].notna().all() and df["Longitude"].notna().all()
    assert df["Kode Test Point"].tolist() == [
        "10000-TBX-00001",
        "TP 1",
        "10000-TBX-0002",
    ]
    assert df["Soil Resistivity (Ω.m) (1.5m)"].tolist()[:2] == [10, 3660]
    assert pd.isna(df["Soil Resistivity (Ω.m) (1.5m)"].iloc[2])
    assert df["Unparsed Values"].iloc[1] == "Pipa (-mV vs CSE)=1. -700 2. -650"
    assert df["Keterangan"].iloc[2] == "note"
    assert str(df["Tanggal Survey"].iloc[0]) == "2026-11-17"
    assert df["Coordinate Note"].fillna("").tolist() == [
        "",
        "swapped latitude/longitude",
        "moved latitude decimal point",
    ]
    # DUP (6.21, 106.81) was dropped, so TP 1 links to the nearest kept testbox
    assert df["Testbox name"].tolist() == [
        "10000-TBX-00001",
        "10000-TBX-00001",
        "10000-TBX-00002",
    ]
    assert df["Testbox distance (m)"].iloc[0] == pytest.approx(11.12, abs=0.01)
    assert df["Kode Test Point = Testbox"].tolist() == [True, False, True]

    paths = tp.save(str(tmp_path / "out"))
    merged = pd.ExcelFile(paths["merged"])
    assert merged.sheet_names == ["testpoint"]
    columns = merged.parse("testpoint").columns
    code = list(columns).index("Kode Test Point")
    assert list(columns[code : code + 4]) == [
        "Kode Test Point",
        "Testbox name",
        "Testbox distance (m)",
        "Kode Test Point = Testbox",
    ]
    assert {"Latitude", "Longitude", "Testbox name", "Testbox distance (m)"} <= set(
        columns
    )
    assert paths["merged"].name.startswith("merged_")
    assessment = pd.ExcelFile(paths["assessment"])
    assert assessment.sheet_names == [
        "summary",
        "sheets",
        "headers",
        "columns",
        "coordinates",
        "no coordinate",
        "testbox excluded",
    ]
    variants = assessment.parse("columns").set_index("Merged Column")[
        "Source Header Variants"
    ]
    assert (
        variants["Soil Resistivity (Ω.m) (1.5m)"]
        == "'Soil Resistivity (Ω.m) (1,5m)' | 'Soil Resistivity (Ω.m) (1.5m)'"
    )
    assert len(pd.read_csv(paths["testbox"])) == 2


def test_cli(data, tmp_path, monkeypatch, capsys):
    directory, testbox = data
    spec = importlib.util.spec_from_file_location(
        "testpoint_main", Path(__file__).resolve().parents[1] / "main.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    out = tmp_path / "cli"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "main.py",
            "testpoint",
            str(directory),
            "--testbox",
            str(testbox),
            "-o",
            str(out),
        ],
    )
    module.main()
    assert "1 rows without latitude/longitude dropped" in capsys.readouterr().out
    assert (out / "merged_testpoint.xlsx").exists()


def test_missing_directory(tmp_path):
    with pytest.raises(FileNotFoundError):
        TestPoint(tmp_path / "nope")
