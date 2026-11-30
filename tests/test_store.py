from hashlib import sha256

import pytest
from pydantic import ValidationError

from fic.demo import create_demo
from fic.domain import comparison_hint
from fic.store import CaseStore, new_id, relative_path, write_asset
from fic.terms import format_number, format_time, load_catalog, parse_number, swiss_locale


def test_revision_and_original_integrity(tmp_path):
    case = create_demo(tmp_path / "Fall Übung")
    try:
        finding = next(row for row in case.data["findings"].values() if row["role"] == "trace")
        original = case.data["assets"][next(iter(case.data["materials"].values()))["asset_id"]]
        region = case.data["regions"][finding["region_version_id"]]
        replacement = {**region, "id": new_id(), "previous_id": region["id"], "annotations": ["Neue Anmerkung"]}
        case.put("regions", replacement, invalidate={"region_version_id": region["id"]})
        assert case.data["findings"][finding["id"]]["status"] == "review_required"
        assert case.data["findings"][finding["id"]]["region_version_id"] == region["id"]
        assert case.data["regions"][region["id"]]["annotations"] != replacement["annotations"]
        assert next(iter(case.data["comparisons"].values()))["requires_review"]
        with pytest.raises(ValueError, match="neue Kennung"):
            case.put("findings", {**finding, "region_version_id": replacement["id"]})
        assert case.undo()
        assert case.data["findings"][finding["id"]]["status"] == "reviewed"
        assert case.redo()
        assert case.data["findings"][finding["id"]]["status"] == "review_required"
        assert case.data["events"][-1]["action"] == "redo"
        assert sha256((case.root / original["path"]).read_bytes()).hexdigest() == original["sha256"]
        assert not case.verify()
        expected = case.snapshot()
        with pytest.raises(ValueError, match="bereits"):
            CaseStore.open(case.root)
    finally:
        case.close()
    reopened = CaseStore.open(case.root)
    try:
        assert reopened.snapshot() == expected
        target = reopened.root / original["path"]
        target.write_bytes(b"Abweichende Bytes")
        assert len(reopened.verify()) == 1
        target.unlink()
        assert reopened.verify()[0].startswith("Datei fehlt")
    finally:
        reopened.close()


def test_invalid_links_and_paths_do_not_commit(tmp_path):
    case = create_demo(tmp_path / "Fall")
    try:
        previous_revision = case.data["revision"]
        region = next(iter(case.data["regions"].values()))
        with pytest.raises(ValidationError, match="reicht über"):
            case.put("regions", {**region, "id": new_id(), "rect": [1, 1, 9999, 9999]})
        assert case.data["revision"] == previous_revision
        for name in ("../extern.png", "/extern.png", "a/../extern.png", "C:/extern.png", "a/CON"):
            with pytest.raises(ValueError, match="Dateipfad"):
                relative_path(name)
        asset = write_asset(case.root, "bilder/neu.png", b"eins", "image/png")
        with pytest.raises(FileExistsError):
            write_asset(case.root, asset["path"], b"zwei", "image/png")
        assert (case.root / asset["path"]).read_bytes() == b"eins"
    finally:
        case.close()


def test_catalog_comparison_hint_and_swiss_number():
    catalog = load_catalog()
    names = {region["id"]: region for region in catalog["regions"]}
    assert len(names) == 14
    assert names["eye_left"]["side"] == "left"
    anthelix = next(item for item in names["ear_left"]["questions"] if item["id"] == "anthelix")
    assert anthelix["label"] == "Anthelix" and "Antihelix" in anthelix["synonyms"]
    eye = names["eye_left"]["questions"][0]
    trace = {"answers": {eye["id"]: "level"}, "status": "reviewed",
             "visibility": "visible", "assessability": "assessable"}
    reference = {**trace, "answers": {eye["id"]: "rising"}}
    assert comparison_hint(trace, trace, eye) == "same"
    assert comparison_hint(trace, reference, eye) == "different"
    assert comparison_hint(trace, {**reference, "status": "review_required"}, eye) == "review"
    reference["answers"][eye["id"]] = "not_visible"
    assert comparison_hint(trace, reference, eye) == "insufficient"
    text = {"id": "note", "type": "text"}
    assert comparison_hint({**trace, "answers": {"note": "gleich"}},
                           {**trace, "answers": {"note": "gleich"}}, text) == "insufficient"
    assert swiss_locale().decimalPoint() == "."
    assert format_number(1234.5) == f"1{swiss_locale().groupSeparator()}234.5"
    assert parse_number(format_number(1234.5)) == 1234.5
    with pytest.raises(ValueError, match="Dezimalpunkt"):
        parse_number("1,23")
    assert format_time("2025-12-03T10:55:21+00:00") == "03.12.2025 11:55:21 CET"
