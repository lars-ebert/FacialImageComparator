"""Tests run with supplied weights and the documented NASA test image."""

from pathlib import Path
import os
import time

import numpy as np
import pytest

from fic.imaging import encode_png, read_pixels
from fic.inference import analyse, locate
from fic.model_files import check_model, manifest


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
