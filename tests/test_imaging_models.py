"""Tests run with supplied weights and the documented NASA test image."""

from pathlib import Path
import os
import time

import numpy as np
import pytest

from fic.imaging import encode_png, read_pixels
from fic.inference import _clean_ear_classes, _proposals, analyse, locate
from fic.model_files import check_model, manifest
from fic.store import sha256_file
from fic.terms import load_catalog
from fic.ui_material import store_analysis


@pytest.fixture
def model_inputs():
    image = os.environ.get("FIC_TEST_FACE_IMAGE")
    if not image:
        pytest.skip("Für den echten Modelltest FIC_TEST_FACE_IMAGE setzen.")
    path = Path(image)
    models = Path(os.environ.get("FIC_MODEL_DIR", ".modelle"))
    for model_id, entry in manifest()["models"].items():
        check_model(model_id, models / entry["filename"])
    assert path.is_file()
    return path, models


def test_ear_proposals_filter_noise_and_keep_margin_tight():
    prediction = np.zeros((512, 512), np.uint8)
    prediction[70:182, 115:135] = 7
    prediction[90:95, 119:123] = 0
    prediction[350:355, 410:416] = 7
    prediction[30:97, :22] = 8
    prediction[220, 500] = 8
    prediction[101:112, 12:18] = 9
    prediction[190:210, 258:270] = 10
    original = prediction.copy()
    cleaned = _clean_ear_classes(prediction)

    assert np.array_equal(prediction, original)
    assert np.array_equal(cleaned[70:182, 115:135], original[70:182, 115:135])
    assert not cleaned[350:355, 410:416].any() and cleaned[220, 500] == 0
    assert np.array_equal(cleaned[~np.isin(original, (7, 8))], original[~np.isin(original, (7, 8))])
    regions = {row["region_id"]: row["rect"] for row in _proposals(512, 512, [0, 0, 512, 512], [], cleaned)}
    assert regions["ear_left"] == [114, 69, 136, 183]
    assert regions["ear_right"] == [0, 28, 24, 99]
    assert not (_clean_ear_classes(np.eye(5, dtype=np.uint8) * 7) == 7).any()


def test_real_models_and_coordinate_mapping(model_inputs, tmp_path):
    path, models = model_inputs
    start = time.perf_counter()
    detection = locate(path, models)
    located = time.perf_counter()
    assert not detection["errors"]
    face, = detection["faces"]
    left, top, right, bottom = face["rect"]
    assert 160 < left < 200 and 55 < top < 85 and 240 < right < 280 and 150 < bottom < 185

    result = analyse(path, face["rect"], models)
    analysed = time.perf_counter()
    assert not result["errors"]
    assert len(result["landmarks"]) == 478
    shape = read_pixels(path).shape[:2]
    assert read_pixels(result["mask"]).shape == shape
    assert read_pixels(result["mask_model_output"]).shape == (512, 512)
    mask = read_pixels(result["mask"])
    classes = set(np.unique(mask))
    assert classes.issubset(set(range(19))) and {0, 1, 4, 5, 10, 12, 13}.issubset(classes)

    normalization = result["transforms"]["mediapipe"]["normalised_to_base"]
    original = np.array(result["landmarks_model_output"])
    map_back = np.c_[original[:, :2], np.ones(len(original))] @ np.array(normalization).reshape(2, 3).T
    assert np.allclose(map_back, result["landmarks"])
    assert all(0 <= x <= shape[1] and 0 <= y <= shape[0] for x, y in result["landmarks"])
    assert result["landmarks"][33][0] < result["landmarks"][263][0]
    assert np.where(mask == 4)[1].mean() > np.where(mask == 5)[1].mean()
    regions = {region["region_id"]: region for region in result["regions"]}
    assert regions["eye_left"]["side_assignment"] == "unknown"
    assert regions["eye_left"]["rect"][0] > regions["eye_right"]["rect"][0]
    # The unfiltered class spans across the face on this image.
    original_mask = read_pixels(result["original_mask"])
    assert np.ptp(np.where(original_mask == 7)[1]) > 80
    left, top, right, bottom = regions["ear_left"]["rect"]
    y, x = np.where(mask == 7)
    assert (left, top, right, bottom) == (x.min() - 1, y.min() - 1, x.max() + 2, y.max() + 2)
    assert right - left < 20 and bottom - top < 25
    assert regions["ear_left"]["side_assignment"] == "unknown"

    root = tmp_path / "Maskenablage"
    frame = {"id": "test-frame", "asset_id": "test-source", "width": shape[1], "height": shape[0]}
    records, proposals, selected = store_analysis(root, path, {**face, "id": "test-face"}, result, frame, "trace", load_catalog())
    assets = {row["id"]: row for group, row in records if group == "assets"}
    ear = next(proposal for proposal in proposals if proposal["region_id"] == "ear_left")
    assert ear["mask_asset_id"] != selected["mask_asset_id"]
    ear_mask = assets[ear["mask_asset_id"]]
    assert ear_mask["parent_asset_id"] == selected["mask_asset_id"]
    assert sha256_file(root / ear_mask["path"]) == ear_mask["sha256"]
    assert np.array_equal(read_pixels(root / ear_mask["path"]), np.where(mask == 7, 7, 0))
    assert np.array_equal(read_pixels(root / assets[ear["original_mask_asset_id"]]["path"]), original_mask)
    crop = assets[ear["crop_asset_id"]]
    assert crop["parameters"]["sampling_factor"] == 4
    assert read_pixels(root / crop["path"]).shape[:2] == (4 * (bottom - top), 4 * (right - left))

    image = read_pixels(path)
    double = tmp_path / "Zwei Gesichter.png"
    double.write_bytes(encode_png(np.concatenate((image, image), axis=1)))
    assert len(locate(double, models)["faces"]) == 2
    blank = tmp_path / "Ohne Gesicht.png"
    blank.write_bytes(encode_png(np.zeros_like(image)))
    assert locate(blank, models) == {
        "faces": [], "models": {"yunet": detection["models"]["yunet"]}, "errors": [],
        "transforms": detection["transforms"], "error_codes": {},
    }
    warm_start = time.perf_counter()
    assert not analyse(path, face["rect"], models)["errors"]
    warm_duration = time.perf_counter() - warm_start
    print(f"YuNet {located - start:.3f} s, MediaPipe und BiSeNet {analysed - located:.3f} s "
          f"beim ersten Aufruf und {warm_duration:.3f} s beim späteren Aufruf.")
