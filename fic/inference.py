"""Independent CPU model adapters, intended for one long-lived worker."""

from __future__ import annotations

import atexit
import math
from pathlib import Path

import cv2
import numpy as np

from fic.imaging import bounded_rect, encode_png, read_pixels
from fic.model_files import ModelFileError, manifest, read_model


YUNET_SIZE = 640
SEGMENT_SIZE = 512
EAR_CLASSES = {"ear_left": 7, "ear_right": 8}
EAR_MIN_PIXELS = 16
EAR_PAD_FRACTION = 0.05
ANATOMICAL_REGIONS = {
    "brow_left": (276, 283, 282, 295, 285, 300, 293, 334, 296, 336),
    "brow_right": (46, 53, 52, 65, 55, 70, 63, 105, 66, 107),
    "eye_left": (362, 382, 381, 380, 374, 386, 385, 384, 263, 249, 390),
    "eye_right": (33, 7, 163, 144, 145, 159, 160, 161, 173, 133),
    "forehead": (10, 109, 67, 103, 338, 297, 332, 107, 336, 151),
    "nose": (168, 197, 5, 4, 1, 2, 98, 327, 49, 279),
    "mouth": (61, 146, 91, 17, 291, 375, 321, 0, 269, 39, 164),
    "cheek_left": (280, 346, 352, 447, 330, 425, 266),
    "cheek_right": (50, 117, 123, 227, 101, 205, 36),
    "chin": (152, 199, 175, 201, 421, 148, 377, 17),
}
_MODELS = {}


def _colour(pixels: np.ndarray) -> np.ndarray:
    if pixels.dtype == np.uint16:
        pixels = np.rint(pixels.astype(np.float32) / 257).astype(np.uint8)
    if pixels.ndim == 2:
        return cv2.cvtColor(pixels, cv2.COLOR_GRAY2BGR)
    return np.ascontiguousarray(pixels[:, :, :3])


def _model_key(model_id: str, model_dir: Path | str) -> tuple[str, Path, int, int]:
    entry = manifest()["models"][model_id]
    path = (Path(model_dir) / entry["filename"]).resolve()
    try:
        stat = path.stat()
    except OSError as exc:
        raise FileNotFoundError(f'«{entry["name"]}»: Modelldatei fehlt ({entry["filename"]}).') from exc
    return model_id, path, stat.st_size, stat.st_mtime_ns


def _model(model_id: str, path: Path, size: int, timestamp: int):
    key = (path, size, timestamp)
    cached = _MODELS.get(model_id)
    if cached and cached[0] == key:
        return cached[1]
    loaded = _load_model(model_id, path)
    if cached and model_id == "mediapipe":
        cached[1][0].close()
    _MODELS[model_id] = key, loaded
    return loaded


@atexit.register
def _close_models():
    cached = _MODELS.pop("mediapipe", None)
    if cached:
        cached[1][0].close()
    _MODELS.clear()


def _load_model(model_id: str, path: Path):
    weights, entry = read_model(model_id, path)
    if model_id == "yunet":
        cv2.setNumThreads(2)
        data = np.frombuffer(weights, dtype=np.uint8)
        engine = cv2.FaceDetectorYN.create("onnx", data, np.zeros(0, np.uint8),
                                             (YUNET_SIZE, YUNET_SIZE), 0.75, 0.3, 500)
        version = cv2.__version__
    elif model_id == "mediapipe":
        import mediapipe as mp

        options = mp.tasks.vision.FaceLandmarkerOptions(
            base_options=mp.tasks.BaseOptions(model_asset_buffer=weights,
                                              delegate=mp.tasks.BaseOptions.Delegate.CPU),
            running_mode=mp.tasks.vision.RunningMode.IMAGE,
            num_faces=3,
        )
        engine = mp.tasks.vision.FaceLandmarker.create_from_options(options)
        version = mp.__version__
    else:
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        engine = ort.InferenceSession(weights, sess_options=options, providers=["CPUExecutionProvider"])
        model_input, = engine.get_inputs()
        if model_input.type != "tensor(float)" or model_input.shape[1:] != [3, SEGMENT_SIZE, SEGMENT_SIZE]:
            raise ModelFileError("Der Eingabevertrag des Segmentierungsmodells stimmt nicht.")
        version = ort.__version__
    return engine, {**entry, "runtime_version": version, "adapter_version": manifest()["adapter_version"]}


def _error(model_id: str, error: Exception) -> str:
    if isinstance(error, (FileNotFoundError, ModelFileError)):
        return str(error)
    name = manifest()["models"][model_id]["name"]
    if isinstance(error, ImportError):
        return f"«{name}»: Laufzeitbibliothek konnte nicht geladen werden."
    return f"«{name}»: Verarbeitung fehlgeschlagen."


def _record_failure(result, model_id, error):
    if isinstance(error, FileNotFoundError):
        code = "missing_model"
    elif isinstance(error, ModelFileError):
        code = "invalid_model"
    elif isinstance(error, ImportError):
        code = "missing_runtime"
    else:
        code = "inference_failed"
    result["error_codes"][model_id] = code
    result["errors"].append(_error(model_id, error))


def _locator_input(pixels: np.ndarray) -> tuple[np.ndarray, dict]:
    h, w = pixels.shape[:2]
    scale = min(YUNET_SIZE / w, YUNET_SIZE / h)
    sw, sh = max(1, round(w * scale)), max(1, round(h * scale))
    px, py = (YUNET_SIZE - sw) // 2, (YUNET_SIZE - sh) // 2
    output = np.zeros((YUNET_SIZE, YUNET_SIZE, 3), dtype=np.uint8)
    output[py:py + sh, px:px + sw] = cv2.resize(
        _colour(pixels), (sw, sh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR,
    )
    sx, sy = sw / w, sh / h
    mapping = {
        "input_size": [YUNET_SIZE, YUNET_SIZE], "scaled_size": [sw, sh],
        "padding": [px, py, YUNET_SIZE - sw - px, YUNET_SIZE - sh - py],
        "base_to_input": [sx, 0, px, 0, sy, py],
        "input_to_base": [1 / sx, 0, -px / sx, 0, 1 / sy, -py / sy],
        "input_quantization": "uint8",
    }
    return output, mapping


def _map_points(points, inverse) -> np.ndarray:
    coefficients = np.asarray(inverse).reshape(2, 3)
    return np.asarray(points) @ coefficients[:, :2].T + coefficients[:, 2]


def locate(path: Path | str, model_dir: Path | str) -> dict:
    result = {"faces": [], "models": {}, "errors": [], "error_codes": {}, "transforms": {}}
    try:
        engine, entry = _model(*_model_key("yunet", model_dir))
        result["models"]["yunet"] = entry
        pixels = read_pixels(path)
        height, width = pixels.shape[:2]
        model_image, mapping = _locator_input(pixels)
        result["transforms"]["yunet"] = mapping
        _, detections = engine.detect(model_image)
        for row in detections if detections is not None else ():
            x, y, w, h = map(float, row[:4])
            corners = _map_points([[x, y], [x + w, y + h]], mapping["input_to_base"])
            points = _map_points(row[4:14].reshape(5, 2), mapping["input_to_base"])
            try:
                rect = bounded_rect(corners.flat, width, height)
            except ValueError:
                continue
            result["faces"].append({
                "rect": list(rect), "points": points.tolist(), "score": float(row[14]),
                "model_output": row.tolist(), "side_assignment": "unknown",
            })
    except Exception as error:
        _record_failure(result, "yunet", error)
    return result


def _crop_context(rect, width: int, height: int):
    x0, y0, x1, y1 = bounded_rect(rect, width, height)
    xpad, ypad = (x1 - x0) * 0.24, (y1 - y0) * 0.28
    return bounded_rect([x0 - xpad, y0 - ypad, x1 + xpad, y1 + ypad], width, height)


def _landmark_model(engine, crop: np.ndarray, context, selected) -> tuple[list, list, dict]:
    import mediapipe as mp

    x0, y0, x1, y1 = context
    w, h = x1 - x0, y1 - y0
    factor = min(1, 768 / max(w, h))
    sw, sh = max(1, round(w * factor)), max(1, round(h * factor))
    if (sw, sh) != (w, h):
        crop = cv2.resize(crop, (sw, sh), interpolation=cv2.INTER_AREA)
    rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
    dense = engine.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)).face_landmarks
    mapping = {
        "base_crop": list(context), "input_size": [sw, sh], "padding": [0, 0, 0, 0],
        "normalised_to_base": [w, 0, x0, 0, h, y0], "input_quantization": "uint8",
    }
    # The centroid of the mapped eye/nose area must lie inside the explicitly
    # selected face. Only choose the candidate closest to this rectangle's centre.
    candidates = []
    sx0, sy0, sx1, sy1 = selected
    for landmarks in dense:
        if len(landmarks) != 478:
            raise ModelFileError("MediaPipe Face Landmarker lieferte eine unerwartete Anzahl Orientierungspunkte.")
        original = [[v.x, v.y, v.z] for v in landmarks]
        points = _map_points(np.array(original)[:, :2], mapping["normalised_to_base"])
        if not np.isfinite(points).all() or not np.isfinite(original).all():
            continue
        cx, cy = points[[1, 33, 263]].mean(axis=0)
        if sx0 <= cx < sx1 and sy0 <= cy < sy1:
            distance = math.hypot((sx0 + sx1) / 2 - cx, (sy0 + sy1) / 2 - cy)
            candidates.append((distance, points.tolist(), original))
    if not candidates:
        return [], [], mapping
    _, points, original = min(candidates, key=lambda candidate: candidate[0])
    return points, original, mapping


def _segment(engine, crop: np.ndarray) -> np.ndarray:
    rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
    pixels = cv2.resize(rgb, (SEGMENT_SIZE, SEGMENT_SIZE), interpolation=cv2.INTER_LINEAR)
    pixels = pixels.astype(np.float32) / np.float32(255)
    pixels -= np.array([0.485, 0.456, 0.406], dtype=np.float32)
    pixels /= np.array([0.229, 0.224, 0.225], dtype=np.float32)
    tensor = np.ascontiguousarray(pixels.transpose(2, 0, 1)[None])
    outputs = engine.run([engine.get_outputs()[0].name], {engine.get_inputs()[0].name: tensor})
    logits = outputs[0]
    if logits.shape != (1, 19, SEGMENT_SIZE, SEGMENT_SIZE) or not np.isfinite(logits).all():
        raise ModelFileError("Das Segmentierungsmodell lieferte ein ungültiges Ausgaberaster.")
    return logits[0].argmax(axis=0).astype(np.uint8)


def _clean_ear_classes(prediction: np.ndarray) -> np.ndarray:
    cleaned = prediction.copy()
    for ear_class in EAR_CLASSES.values():
        binary = cv2.compare(prediction, ear_class, cv2.CMP_EQ)
        count, labels, stats, _ = cv2.connectedComponentsWithStats(binary, connectivity=8)
        if count == 1:
            continue
        areas = stats[1:, cv2.CC_STAT_AREA]
        largest = int(areas.argmax()) + 1
        if areas[largest - 1] < EAR_MIN_PIXELS:
            cleaned[binary != 0] = 0
        elif count > 2:
            cleaned[(binary != 0) & (labels != largest)] = 0
    return cleaned


def _project_mask(prediction, width, height, context):
    x0, y0, x1, y1 = context
    mask = np.zeros((height, width), np.uint8)
    mask[y0:y1, x0:x1] = cv2.resize(prediction, (x1 - x0, y1 - y0), interpolation=cv2.INTER_NEAREST_EXACT)
    return mask


def _proposals(width: int, height: int, selected, landmarks: list, mask: np.ndarray | None) -> list:
    result = [{"region_id": "overall", "rect": list(selected), "method": "face_rectangle",
               "side_assignment": "bilateral"}]
    if mask is not None:
        region_classes = {"nose": (10,), "mouth": (11, 12, 13),
                          **{region: (ear_class,) for region, ear_class in EAR_CLASSES.items()}}
        for region_id, labels in region_classes.items():
            y, x = np.where(np.isin(mask, labels))
            if x.size:
                left, right = int(x.min()), int(x.max()) + 1
                top, bottom = int(y.min()), int(y.max()) + 1
                ear = region_id in EAR_CLASSES
                if ear:
                    pad = math.ceil(min(right - left, bottom - top) * EAR_PAD_FRACTION)
                else:
                    pad = max(3, (right - left + bottom - top - 2) * 0.15)
                bounds = [left - pad, top - pad, right + pad, bottom + pad]
                result.append({"region_id": region_id, "rect": list(bounded_rect(bounds, width, height)),
                               "method": "mask_bounds",
                               "side_assignment": "unknown" if ear else "midline"})
    if landmarks:
        points = np.asarray(landmarks)
        for region_id, indices in ANATOMICAL_REGIONS.items():
            if any(proposal["region_id"] == region_id for proposal in result):
                continue
            region = points[list(indices)]
            low, high = region.min(axis=0), region.max(axis=0)
            pad = np.maximum((high - low) * 0.22, 4)
            try:
                bounds = bounded_rect([*(low - pad), *(high + pad)], width, height)
            except ValueError:
                continue
            side = "unknown" if region_id.endswith(("_left", "_right")) else "midline"
            result.append({"region_id": region_id, "rect": list(bounds), "method": "landmark_bounds",
                           "side_assignment": "bilateral" if region_id == "forehead" else side})
    return result


def analyse(path: Path | str, rect, model_dir: Path | str) -> dict:
    result = {
        "landmarks": [], "landmarks_model_output": [], "mask": None, "mask_model_output": None,
        "regions": [], "models": {}, "errors": [], "error_codes": {}, "transforms": {}, "side_assignment": "unknown",
    }
    pixels = read_pixels(path)
    h, w = pixels.shape[:2]
    selected = bounded_rect(rect, w, h)
    context = _crop_context(selected, w, h)
    x0, y0, x1, y1 = context
    crop = _colour(pixels[y0:y1, x0:x1])
    try:
        model, entry = _model(*_model_key("mediapipe", model_dir))
        result["models"]["mediapipe"] = entry
        landmarks, original, mapping = _landmark_model(model, crop, context, selected)
        result["transforms"]["mediapipe"] = mapping
        result["landmarks"] = landmarks
        result["landmarks_model_output"] = original
        if not landmarks:
            result["errors"].append("«MediaPipe Face Landmarker»: Im ausgewählten Gesicht wurden keine Orientierungspunkte gefunden.")
    except Exception as error:
        _record_failure(result, "mediapipe", error)
    mask = None
    try:
        model, entry = _model(*_model_key("bisenet", model_dir))
        result["models"]["bisenet"] = entry
        prediction = _segment(model, crop)
        result["mask_model_output"] = encode_png(prediction)
        cleaned = _clean_ear_classes(prediction)
        if not np.array_equal(prediction, cleaned):
            result["original_mask"] = encode_png(_project_mask(prediction, w, h, context))
        mask = _project_mask(cleaned, w, h, context)
        result["mask"] = encode_png(mask)
        result["mask_postprocessing"] = {
            "ear_classes": EAR_CLASSES, "connectivity": 8, "minimum_model_pixels": EAR_MIN_PIXELS,
            "crop_padding_fraction_of_short_side": EAR_PAD_FRACTION,
        }
        sx, sy = (x1 - x0) / SEGMENT_SIZE, (y1 - y0) / SEGMENT_SIZE
        result["transforms"]["bisenet"] = {
            "base_crop": list(context), "input_size": [SEGMENT_SIZE, SEGMENT_SIZE], "padding": [0, 0, 0, 0],
            "input_to_base": [sx, 0, x0, 0, sy, y0], "input_quantization": "uint8",
        }
    except Exception as error:
        _record_failure(result, "bisenet", error)
    result["regions"] = _proposals(w, h, selected, result["landmarks"], mask)
    return result
