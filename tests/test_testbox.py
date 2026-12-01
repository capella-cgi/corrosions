"""Test KMZ extraction, assessment, validation and the independent CLI."""

import importlib.util
import json
import sys
from pathlib import Path
from zipfile import ZipFile

import pandas as pd
import pytest
from openpyxl import load_workbook

from corrosions.data.testbox import Testbox


POINT = "<Point><coordinates>106.8,-6.2,0</coordinates></Point>"
DEFAULT_COLUMNS = [
    "id_tag", "latitude", "longitude", "id_subwil", "location_description",
    "tahun_pasang", "jenis_anoda", "jenis_protection", "id_wilayah", "id_cluster",
    "source_file",
]


def placemark(description="<B>IDTag</B> = 001<BR>", geometry=POINT, extended=""):
    return f"<Placemark><description><![CDATA[{description}]]></description>{extended}{geometry}</Placemark>"


def kmz(path, records=None, members=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    if members is None:
        members = {"doc.kml": '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>' + "".join(records or []) + "</Document></kml>"}
    with ZipFile(path, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return path


def cli(monkeypatch, *args):
    spec = importlib.util.spec_from_file_location("testbox_main", Path(__file__).resolve().parents[1] / "main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(sys, "argv", ["main.py", "testbox", *map(str, args)])
    module.main()


def test_attributes_coordinates_and_defaults(tmp_path):
    description = """Point<BR><B>IDTag</B> = 00042<BR>
    <B>LocationDe</B> = A &amp; B &lt;C&gt;<BR><B>TahunPasan</B> = 002006<BR>
    <B>IDCluster</B> =   <BR><B>Other</B> = 0<BR>"""
    reader = Testbox(kmz(tmp_path / "a.kmz", [placemark(description)]))
    frame = reader.to_dataframe()
    assert list(frame) == DEFAULT_COLUMNS
    row = frame.iloc[0]
    assert row.id_tag == "00042"
    assert row.latitude == -6.2 and row.longitude == 106.8
    assert row.location_description == "A & B <C>"
    assert row.tahun_pasang == "002006"
    assert pd.isna(row.id_cluster) and pd.isna(row.jenis_anoda)
    assert row.source_file == "a.kmz"
    assert reader.inspect()["attributes"] == {"IDCluster": 0, "IDTag": 1, "LocationDe": 1, "Other": 1, "TahunPasan": 1}


def test_tables_and_extended_data_precedence(tmp_path):
    description = "<table><tr><td> IDTag </td><td>\n001\n</td></tr><tr><td>Empty</td><td></td></tr><tr><td>LocationDe</td><td>A &amp; B</td></tr></table>"
    extended = '<ExtendedData><Data name="IDTag"><value> 0002 </value></Data><SchemaData><SimpleData name="IDCluster"> Cluster </SimpleData></SchemaData><Data name="LocationDe"><value/></Data></ExtendedData>'
    reader = Testbox(kmz(tmp_path / "a.kmz", [placemark(description, extended=extended)]))
    row = reader.to_dataframe(["Empty", "id_cluster", "location_description"]).iloc[0]
    assert row.id_tag == "0002" and row.id_cluster == "Cluster"
    assert pd.isna(row.Empty) and pd.isna(row.location_description)
    assert reader.inspect()["attributes"]["Empty"] == 0


def test_duplicates_retained_and_reported(tmp_path):
    reader = Testbox(kmz(tmp_path / "a.kmz", [placemark()] * 3))
    with pytest.warns(UserWarning, match="all records retained"):
        frame = reader.to_dataframe()
    assert frame.id_tag.tolist() == ["001"] * 3
    report = reader.inspect()
    assert report["duplicate_id_tags"] == {"001": 3}
    assert report["duplicate_coordinate_pairs"] == 1
    assert report["extra_coordinate_records"] == 2


def test_selection(tmp_path):
    reader = Testbox(kmz(tmp_path / "a.kmz", [placemark("IDTag = 01<BR>Extra = 0003<BR>")]))
    frame = reader.to_dataframe(["jenis_anoda", "Extra", "id_tag", "source_file", "Extra"])
    assert list(frame) == ["id_tag", "latitude", "longitude", "jenis_anoda", "Extra", "source_file"]
    assert frame.Extra.tolist() == ["0003"]
    assert list(reader.to_dataframe([])) == ["id_tag", "latitude", "longitude", "source_file"]
    target = tmp_path / "out"
    with pytest.raises(ValueError, match="a.kmz.*unknown selected field"):
        reader.export(str(target), fields=["no_such_field"])
    assert not target.exists()


def test_recursive_sorted_files_all_members_and_no_extraction(tmp_path):
    source = tmp_path / "input"
    kmz(source / "z.KMZ", [placemark("IDTag = z")])
    kmz(source / "a" / "b.kmz", members={
        "../../outside.KML": "<kml>" + placemark("IDTag = first") + "</kml>",
        "next.kml": "<kml>" + placemark("IDTag = second", '<Point><coordinates>107,-7</coordinates></Point>') + "</kml>",
        "image.png": b"not KML",
    })
    with pytest.warns(UserWarning):
        frame = Testbox(source).to_dataframe()
    assert frame.id_tag.tolist() == ["first", "second", "z"]
    assert frame.source_file.tolist() == ["a/b.kmz", "a/b.kmz", "z.KMZ"]
    assert not (tmp_path / "outside.KML").exists()


@pytest.mark.parametrize("geometry", [
    "", "<LineString><coordinates>106,-6 107,-7</coordinates></LineString>",
    "<MultiGeometry>" + POINT + "</MultiGeometry>", POINT + POINT,
    "<Point/>", "<Point><coordinates/></Point>",
    "<Point><coordinates>106,-6 107,-7</coordinates></Point>",
    "<Point><coordinates>181,-6</coordinates></Point>",
    "<Point><coordinates>106,-91</coordinates></Point>",
    "<Point><coordinates>nan,-6</coordinates></Point>",
    "<Point><coordinates>106,inf</coordinates></Point>",
    "<Point><coordinates>106,-6,nan</coordinates></Point>",
    "<Point><coordinates>106,-6,0,1</coordinates></Point>",
    "<Point><coordinates>x,-6</coordinates></Point>",
    "<Point><coordinates>106,-6</coordinates><coordinates>107,-7</coordinates></Point>",
])
def test_invalid_geometry_rejected_before_writing(tmp_path, geometry):
    reader = Testbox(kmz(tmp_path / "bad.kmz", [placemark(geometry=geometry)]))
    assert reader.inspect()["required_value_issues"]
    target = tmp_path / "output"
    with pytest.raises(ValueError, match="bad.kmz:doc.kml:placemark 1: invalid Point"):
        reader.export(str(target))
    assert not target.exists()


def test_missing_id_and_zero_coordinates(tmp_path):
    reader = Testbox(kmz(tmp_path / "bad.kmz", [placemark("IDTag = &nbsp;")]))
    with pytest.raises(ValueError, match="missing required IDTag"):
        reader.to_dataframe()
    reader = Testbox(kmz(tmp_path / "zero.kmz", [placemark(geometry='<Point><coordinates>0,0</coordinates></Point>')]))
    assert reader.to_dataframe().latitude.tolist() == [0.0]


@pytest.mark.parametrize("members,match", [
    ({"image.png": "x"}, "no KML documents"),
    ({"doc.kml": "<bad>"}, "doc.kml: malformed KML"),
    ({"doc.kml": "<kml/>"}, "no placemarks"),
])
def test_invalid_archives(tmp_path, members, match):
    with pytest.raises(ValueError, match=match):
        Testbox(kmz(tmp_path / "bad.kmz", members=members))


def test_empty_and_missing_inputs(tmp_path):
    with pytest.raises(ValueError, match="no KMZ"):
        Testbox(tmp_path)
    with pytest.raises(ValueError, match="expected a KMZ"):
        Testbox(tmp_path / "missing.kmz")
    path = tmp_path / "bad.kmz"
    path.write_text("not a zip")
    with pytest.raises(ValueError, match="bad.kmz: cannot read KMZ"):
        Testbox(path)


@pytest.mark.parametrize("format,extension", [("csv", "csv"), ("excel", "xlsx"), ("json", "json")])
def test_exports(tmp_path, monkeypatch, format, extension):
    reader = Testbox(kmz(tmp_path / "a.kmz", [placemark("IDTag = 001<BR>LocationDe = =1+1<BR>IDCluster = <BR>")]))
    monkeypatch.chdir(tmp_path)
    target = reader.export(format=format)
    assert target == tmp_path / "output" / f"testbox.{extension}"
    duplicate_path = target.with_name("testbox-duplicate.csv")
    assert duplicate_path.read_bytes().startswith(b"\xef\xbb\xbf")
    empty_duplicates = pd.read_csv(duplicate_path)
    assert empty_duplicates.empty and list(empty_duplicates) == DEFAULT_COLUMNS
    if format == "json":
        (row,) = json.loads(target.read_text(encoding="utf-8"))
        assert row["id_cluster"] is None and row["id_tag"] == "001"
        assert row["latitude"] == -6.2
    elif format == "csv":
        assert target.read_bytes().startswith(b"\xef\xbb\xbf")
        frame = pd.read_csv(target, dtype={"id_tag": str})
        assert frame.id_tag.tolist() == ["001"]
        assert frame.id_cluster.isna().all()
    else:
        workbook = load_workbook(target)
        assert workbook.sheetnames == ["Testbox"]
        sheet = workbook.active
        assert sheet["A2"].value == "001" and sheet["A2"].data_type == "s"
        assert sheet["E2"].value == "=1+1" and sheet["E2"].data_type == "s"
        assert sheet["J2"].value is None


@pytest.mark.parametrize("format", ["csv", "excel", "json"])
def test_duplicate_export_includes_every_occurrence(tmp_path, format):
    source = tmp_path / "input"
    kmz(source / "a.kmz", [placemark("IDTag = 001<BR>Extra = first"), placemark("IDTag = unique")])
    kmz(source / "b.kmz", [placemark("IDTag = 001<BR>Extra = second")])
    reader = Testbox(source)
    with pytest.warns(UserWarning):
        target = reader.export(str(tmp_path / "out"), format=format, fields=["Extra"])
    duplicates = pd.read_csv(target.with_name("testbox-duplicate.csv"), dtype=str)
    assert duplicates.id_tag.tolist() == ["001", "001"]
    assert duplicates.Extra.tolist() == ["first", "second"]
    assert duplicates.source_file.tolist() == ["a.kmz", "b.kmz"]
    assert list(duplicates) == ["id_tag", "latitude", "longitude", "Extra", "source_file"]


def test_cli_inspect_export_and_failure(tmp_path, monkeypatch, capsys):
    source = kmz(tmp_path / "a.kmz", [placemark()])
    target = tmp_path / "export"
    cli(monkeypatch, source, "--inspect", "-o", target)
    report = json.loads(capsys.readouterr().out)
    assert report["record_count"] == 1 and not target.exists()
    cli(monkeypatch, source, "--format", "json", "--fields", "jenis_anoda", "-o", target)
    (row,) = json.loads((target / "testbox.json").read_text())
    assert list(row) == ["id_tag", "latitude", "longitude", "jenis_anoda", "source_file"]
    before = (target / "testbox.json").read_bytes()
    with pytest.raises(SystemExit) as error:
        cli(monkeypatch, source, "--format", "json", "--fields", "unknown", "-o", target)
    assert error.value.code == 1
    assert (target / "testbox.json").read_bytes() == before
    assert "unknown selected field" in capsys.readouterr().err


def test_cli_invalid_inspection_reports_and_fails(tmp_path, monkeypatch, capsys):
    source = kmz(tmp_path / "bad.kmz", [placemark(geometry="<Polygon/>")])
    with pytest.raises(SystemExit) as error:
        cli(monkeypatch, source, "--inspect")
    assert error.value.code == 1
    report = json.loads(capsys.readouterr().out)
    assert report["geometry_types"] == {"Polygon": 1}
    assert "bad.kmz:doc.kml:placemark 1" in report["required_value_issues"][0]


def test_real_testbox_assessment():
    source = Path(__file__).resolve().parents[1] / "Testbox"
    if not source.is_dir():
        pytest.skip("Local Testbox data is not available")
    reader = Testbox(source)
    report = reader.inspect()
    assert report["file_count"] == 9 and report["record_count"] == 5004
    assert len(report["attributes"]) == 53
    assert report["geometry_types"] == {"Point": 5004}
    assert not report["required_value_issues"]
    assert len(report["duplicate_id_tags"]) == 6
    assert report["duplicate_coordinate_pairs"] == 201
    with pytest.warns(UserWarning):
        frame = reader.to_dataframe()
    assert list(frame) == DEFAULT_COLUMNS
    assert frame.id_cluster.isna().sum() == 46
    assert frame.jenis_protection.notna().all() and frame.id_wilayah.notna().all()
