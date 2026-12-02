from __future__ import annotations

from pathlib import Path
from zipfile import ZipFile, ZipInfo
import json
import stat

import pytest
from PySide6.QtPdf import QPdfDocument

from fic.demo import create_demo
from fic.pdf_report import TEMPLATE
from fic.reporting import (
    DATA_FILE, PackageError, export_data, export_package, generate_pdf, import_package,
    report_is_current, verify_package,
)
from fic.store import CaseStore, new_id, sha256_file, write_asset


@pytest.fixture
def demo(tmp_path):
    case = create_demo(tmp_path / "Untersuchung – Zürich")
    try:
        yield case
    finally:
        case.close()


def _pdf_text(path):
    document = QPdfDocument()
    assert document.load(str(path)) == QPdfDocument.Error.None_
    try:
        assert document.pageCount() >= 2
        return "\n".join(document.getAllText(index).text() for index in range(document.pageCount()))
    finally:
        document.close()


def test_snapshot_report_remains_consistent_on_subsequent_edits(demo, tmp_path, qapp):
    frozen = demo.snapshot()
    demo.update_case(number="NACHHER-002")
    result = generate_pdf(demo.root, frozen, tmp_path / "Bericht über Zeichnungen.pdf")
    report_path = Path(result["path"])
    assert result["case_revision"] == frozen["revision"]
    assert result["status"] == "complete"
    assert result["sha256"] == sha256_file(report_path)
    assert not report_is_current(result, demo.snapshot())
    text = _pdf_text(report_path)
    assert "DEMO-001" in text and "NACHHER-002" not in text
    assert "Zum äusseren Augenwinkel ansteigend" in " ".join(text.split())
    assert "Schlussfolgerung" in text
    assert "Spurenmaterial" in text and "Referenzmaterial" in text
    for index, chapter in enumerate(TEMPLATE["chapters"], 1):
        assert chapter in " ".join(text.split())
    document = QPdfDocument()
    assert document.load(str(report_path)) == QPdfDocument.Error.None_
    try:
        for index, title in enumerate(TEMPLATE["chapters"]):
            assert title in " ".join(document.getAllText(index).text().split())
        assert "Sättigung" in document.getAllText(1).text()
        assert "Sättigung" in document.getAllText(2).text()
        assert "Lokale Modellverarbeitung" in _pdf_text(report_path)
    finally:
        document.close()
    overdue = tmp_path / "überholt.pdf"
    assert generate_pdf(demo.root, frozen, overdue, outdated=True)["status"] == "superseded"
    assert "Überholter Berichtsstand" in _pdf_text(overdue)


def test_json_and_archive_restore_same_case_and_report(demo, tmp_path, qapp):
    frozen = demo.snapshot()
    data_path = export_data(demo.root, frozen, tmp_path / "Datenaustausch Käse")
    data = json.loads(data_path.read_text(encoding="utf-8"))
    assert data["locale"] == "de_CH"
    assert data["display"]["catalog_version"] == frozen["catalog"]["version"]
    stored = next(iter(data["display"]["findings"].values()))
    assert stored["assessability"] == "Eingeschränkt beurteilbar"
    assert verify_package(data_path) == frozen
    checksum_path = data_path.parent / "pruefsummen.json"
    listed = {record["path"] for record in json.loads(checksum_path.read_text(encoding="utf-8"))["files"]}
    assert DATA_FILE in listed and "pruefsummen.json" not in listed

    complete = export_package(demo.root, frozen, tmp_path / "Untersuchung vollständig.zip")
    checked = verify_package(complete)
    assert checked["id"] == frozen["id"]
    assert checked["findings"] == frozen["findings"]
    assert checked["regions"] == frozen["regions"]
    assert checked["comparisons"] == frozen["comparisons"]
    assert checked["settings"] == frozen["settings"]
    assert checked["events"] == frozen["events"]
    saved_report = next(iter(checked["reports"].values()))
    assert report_is_current(saved_report, checked)
    target = tmp_path / "Fall wiederhergestellt"
    target.mkdir()
    restored = CaseStore.restore(target, import_package(complete, target))
    try:
        assert not restored.verify()
        assert restored.snapshot() == checked
        restored_asset = restored.data["assets"][saved_report["asset_id"]]
        with ZipFile(complete) as archive:
            assert archive.read("bericht.pdf") == (target / restored_asset["path"]).read_bytes()
            declared = {entry["path"]: entry["sha256"]
                        for entry in json.loads(archive.read("pruefsummen.json"))["files"]}
            report_text = "".join(_pdf_text(target / restored_asset["path"]).split())
            for name in ("bearbeitungsprotokoll.jsonl", "konfiguration/berichtsvorlage.json"):
                assert name in report_text and declared[name] in report_text
            assert "Siehepruefsummen.json" in report_text
        second = export_package(restored.root, restored.snapshot(), tmp_path / "erneut.zip")
        assert verify_package(second) == checked
    finally:
        restored.close()


def test_omitted_original_video_keeps_frame_and_metadata(demo, tmp_path):
    material_id, frame_id = new_id(), new_id()
    asset = write_asset(demo.root, f"originale/{material_id}/originaldatei.mp4",
                        b"Platzhalterbytes ausschliesslich fuer den Austauschtest", "video/mp4")
    selected = next(iter(demo.data["frames"].values()))
    demo.batch([
        ("assets", asset),
        ("materials", {"id": material_id, "asset_id": asset["id"], "name": "Zürich – Video.mp4",
                       "role": "trace", "kind": "video"}),
        ("frames", {"id": frame_id, "asset_id": selected["asset_id"], "material_id": material_id,
                    "width": selected["width"], "height": selected["height"],
                    "metadata": {"pts": 875, "time_base": [1, 1000], "time_seconds": 0.875}}),
    ])
    package = export_package(demo.root, demo.snapshot(), tmp_path / "ohne-originalvideo.zip",
                             include_original_videos=False)
    with ZipFile(package) as archive:
        data = json.loads(archive.read(DATA_FILE))
        assert asset["path"] not in archive.namelist()
        assert data["omitted_assets"][0]["sha256"] == asset["sha256"]
    target = tmp_path / "ohne-originalvideo"
    restored = CaseStore.restore(target, import_package(package, target))
    try:
        assert restored.data["frames"][frame_id]["metadata"]["time_seconds"] == 0.875
        assert restored.data["assets"][asset["id"]]["omitted"]
        assert not restored.verify()
    finally:
        restored.close()


def test_missing_and_changed_files_are_detected(demo, tmp_path):
    source = export_data(demo.root, demo.snapshot(), tmp_path / "daten")
    original = next(iter(demo.data["assets"].values()))
    copied = source.parent / original["path"]
    initial = copied.read_bytes()
    copied.write_bytes(bytes([initial[0] ^ 1]) + initial[1:])
    with pytest.raises(PackageError, match="Integritätsprüfung"):
        verify_package(source)
    copied.unlink()
    target = tmp_path / "unvollständig"
    with pytest.raises(PackageError, match="Prüfsummenliste"):
        import_package(source, target)
    assert not target.exists()


def test_long_reviewed_report_keeps_text_and_section_nine(demo, tmp_path, qapp):
    review_id = new_id()
    note = "Sehr lange dokumentierte Erklärung zur Unterscheidung am äusseren Augenwinkel. " * 140
    original = next(iter(demo.data["findings"].values()))
    comparison = next(iter(demo.data["comparisons"].values()))
    review = {
        "id": review_id, "examiner": "Fachperson Überprüfung", "kind": "review",
        "conclusion": {"text": "Abschliessender Vermerk zur Überprüfung."}, "status": "complete",
    }
    finding = {**original, "id": new_id(), "session_id": review_id, "observations": note}
    decision = {
        **comparison, "id": new_id(), "session_id": review_id, "trace_finding_id": finding["id"],
        "reference_finding_id": None, "explanation": note + " Ende der Erklärung.",
    }
    demo.batch([("sessions", review), ("findings", finding), ("comparisons", decision)])
    report = tmp_path / "langer Bericht.pdf"
    generate_pdf(demo.root, demo.snapshot(), report)
    text = " ".join(_pdf_text(report).split())
    assert "Unabhängige Überprüfung" in text
    assert "Abschliessender Vermerk zur Überprüfung." in text
    assert "Ende der Erklärung." in text


@pytest.mark.parametrize("names", [
    ("../ausbruch.txt",),
    ("C:/beweise.png",),
    ("originale/NUL.png",),
    ("originale/bild.png:strom",),
    ("bilder/A.png", "Bilder/b.png"),
    ("bilder/Grösse.png", "bilder/GRÖSSE.png"),
    ("bilder/Datei", "bilder/Datei/datei.png"),
])
def test_archive_rejects_unsafe_paths(tmp_path, names):
    package = tmp_path / "ungültig.zip"
    with ZipFile(package, "w") as archive:
        for name in names:
            archive.writestr(name, "Test")
    target = tmp_path / "unvollständig"
    with pytest.raises(PackageError, match="Dateipfad|widersprüchliche Pfade"):
        import_package(package, target)
    assert not target.exists()


def test_archive_rejects_symlink(tmp_path):
    link = ZipInfo("originale/link.png")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    package = tmp_path / "link.zip"
    with ZipFile(package, "w") as archive:
        archive.writestr(link, "../ausbruch.png")
    with pytest.raises(PackageError, match="unzulässige"):
        verify_package(package)


def test_archive_sidecar_is_verified(demo, tmp_path):
    source = export_package(demo.root, demo.snapshot(), tmp_path / "ungültiger-hash.zip")
    sidecar = source.with_name(source.name + ".sha256")
    sidecar.write_text(f"{'0' * 64}  {source.name}\n", encoding="utf-8")
    with pytest.raises(PackageError, match="Archivhash stimmt nicht"):
        verify_package(source)


def test_import_refuses_oversized_archive(demo, tmp_path, monkeypatch):
    from fic import reporting

    source = export_package(demo.root, demo.snapshot(), tmp_path / "gross.zip")
    with ZipFile(source) as archive:
        uncompressed = sum(info.file_size for info in archive.infolist())
    assert source.stat().st_size < uncompressed
    monkeypatch.setattr(reporting, "MAX_ARCHIVE_BYTES", uncompressed - 1)
    with pytest.raises(PackageError, match="Entpackgrösse"):
        verify_package(source)
