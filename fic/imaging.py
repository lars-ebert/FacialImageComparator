"""Pixel data and transforms shared by the viewer, analysis and export."""

from __future__ import annotations

from datetime import datetime
import io
import math
from pathlib import Path

import cv2
import numpy as np
import PIL
from PIL import Image, ImageCms, UnidentifiedImageError


MAX_PIXELS = 32_000_000
MAX_IMAGE_FILE_BYTES = 256_000_000
ROTATION_SUPERSAMPLING = 4
DEFAULT_ADJUSTMENTS = {
    "brightness": 0, "contrast": 0, "gamma": 1.0, "saturation": 0, "grayscale": False,
    "rotation": 0, "mirror": False,
}


def check_size(width: int, height: int) -> None:
    if min(width, height) < 1 or width * height > MAX_PIXELS:
        raise ValueError("Die Rastergrösse überschreitet die unterstützte Grenze (32 Megapixel).")


def bounded_rect(rect, width: int, height: int) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = map(float, rect)
    if not all(math.isfinite(v) for v in (x0, y0, x1, y1)):
        raise ValueError("Das Auswahlrechteck enthält ungültige Koordinaten.")
    bounds = (
        max(0, math.floor(min(x0, x1))), max(0, math.floor(min(y0, y1))),
        min(width, math.ceil(max(x0, x1))), min(height, math.ceil(max(y0, y1))),
    )
    if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
        raise ValueError("Das Auswahlrechteck enthält keine Bildpixel.")
    return bounds


def orientation_affine(orientation: int, width: int, height: int) -> tuple[int, ...]:
    """Map encoded pixel edges to the full-size, orientation-normalised base."""
    return {
        1: (1, 0, 0, 0, 1, 0),
        2: (-1, 0, width, 0, 1, 0),
        3: (-1, 0, width, 0, -1, height),
        4: (1, 0, 0, 0, -1, height),
        5: (0, 1, 0, 1, 0, 0),
        6: (0, -1, height, 1, 0, 0),
        7: (0, -1, height, -1, 0, width),
        8: (0, 1, 0, -1, 0, width),
    }.get(orientation, (1, 0, 0, 0, 1, 0))


def orient_pixels(pixels: np.ndarray, orientation: int) -> np.ndarray:
    operations = {
        2: lambda p: np.flip(p, 1),
        3: lambda p: np.flip(p, (0, 1)),
        4: lambda p: np.flip(p, 0),
        5: lambda p: np.swapaxes(p, 0, 1),
        6: lambda p: np.rot90(p, -1),
        7: lambda p: np.flip(np.swapaxes(p, 0, 1), (0, 1)),
        8: lambda p: np.rot90(p, 1),
    }
    return np.ascontiguousarray(operations.get(orientation, lambda p: p)(pixels))


def encode_png(pixels: np.ndarray) -> bytes:
    ok, encoded = cv2.imencode(".png", pixels, [cv2.IMWRITE_PNG_COMPRESSION, 3])
    if not ok:
        raise ValueError("Das Raster konnte nicht als PNG gespeichert werden.")
    return encoded.tobytes()


def read_pixels(source: Path | str | bytes) -> np.ndarray:
    if isinstance(source, bytes):
        data = source
    else:
        path = Path(source)
        if path.stat().st_size > MAX_IMAGE_FILE_BYTES:
            raise ValueError("Die Bilddatei überschreitet die unterstützte Grösse (256 MB).")
        data = path.read_bytes()
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        check_size(int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big"))
    pixels = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    if pixels is None:
        raise ValueError("Die Bilddatei konnte nicht dekodiert werden.")
    check_size(pixels.shape[1], pixels.shape[0])
    return pixels


def _source_bits(image: Image.Image, path: Path) -> list[int]:
    if image.format == "TIFF":
        tags = image.tag_v2.get(258)
        if tags:
            return list(tags) if isinstance(tags, tuple) else [int(tags)]
    if image.format == "PNG":
        with path.open("rb") as stream:
            return [stream.read(25)[24]]
    return [1 if image.mode == "1" else 16 if "16" in image.mode else 8]


def _capture_metadata(exif) -> dict:
    tags = exif.get_ifd(34665)
    raw_date = tags.get(36867, exif.get(36867))
    raw_offset = tags.get(36881, exif.get(36881))
    date = raw_date if isinstance(raw_date, str) else None
    offset = raw_offset if isinstance(raw_offset, str) else None
    timestamp = None
    if date:
        try:
            if offset and len(offset) == 6:
                timestamp = datetime.strptime(date + offset, "%Y:%m:%d %H:%M:%S%z").isoformat()
            else:
                timestamp = datetime.strptime(date, "%Y:%m:%d %H:%M:%S").isoformat()
        except ValueError:
            pass
    return {"source_capture_time": timestamp, "source_capture_time_raw": date, "source_capture_offset_raw": offset}


def decode_image(path: Path | str) -> tuple[bytes, dict]:
    """Decode an owned source and return lossless oriented PNG plus provenance."""
    path = Path(path)
    try:
        with Image.open(path) as source:
            width, height = source.size
            if source.format == "TIFF":
                width, height = int(source.tag_v2[256]), int(source.tag_v2[257])
            check_size(width, height)
            if source.format not in {"JPEG", "PNG", "TIFF", "BMP"}:
                raise ValueError("Das Bildformat wird nicht unterstützt. Zulässig sind JPEG, PNG, TIFF und BMP.")
            if getattr(source, "n_frames", 1) != 1:
                raise ValueError("Mehrseitige oder animierte Bilddateien werden nicht unterstützt.")
            bits = _source_bits(source, path)
            exif = source.getexif()
            orientation = int(exif.get(274, 1))
            if orientation not in range(1, 9):
                raise ValueError("Die EXIF-Orientierung ist ungültig.")
            icc = source.info.get("icc_profile")
            conversion = "Ohne eingebettetes Profil. Die Anzeige interpretiert Farbzahlen als sRGB."
            decoder = f"Pillow {PIL.__version__}"
            if source.format == "TIFF" and orientation != 1:
                if source.mode in {"F", "I", "CMYK", "LAB"} or max(bits) not in {1, 8, 16}:
                    raise ValueError("Die Bittiefe oder der Farbmodus dieses orientierten TIFF wird nicht unterstützt.")
                # OpenCV 4.11 applies TIFF tag 274 even for IMREAD_UNCHANGED.
                pixels = read_pixels(path)
                decoder += f" / OpenCV {cv2.__version__} (TIFF-Orientierung durch Decoder)"
                preoriented = True
                if max(bits) == 16 and pixels.dtype != np.uint16:
                    raise ValueError("Der Decoder hat die Quelldatei nicht mit 16 Bit ausgegeben.")
                if icc:
                    if pixels.dtype == np.uint16:
                        if pixels.ndim != 2:
                            raise ValueError("Farbprofile in 16-Bit-Mehrkanalbildern werden nicht unterstützt.")
                        conversion = "Graustufenwerte unverändert, eingebettetes Profil in der Originaldatei."
                    else:
                        alpha = pixels[:, :, 3] if pixels.ndim == 3 and pixels.shape[2] == 4 else None
                        colour = pixels if pixels.ndim == 2 else cv2.cvtColor(pixels, cv2.COLOR_BGR2RGB)
                        colour = _to_srgb(Image.fromarray(colour), icc)
                        pixels = cv2.cvtColor(np.array(colour), cv2.COLOR_RGB2BGR)
                        if alpha is not None:
                            pixels = np.dstack((pixels, alpha))
                        conversion = "Eingebettetes ICC-Farbprofil nach sRGB umgerechnet."
            elif max(bits) > 8 or source.mode in {"I", "F"}:
                if set(bits) != {16} or source.mode in {"F", "CMYK"}:
                    raise ValueError("Diese Bittiefe oder Farbdarstellung kann nicht verlustfrei übernommen werden.")
                pixels = read_pixels(path)
                preoriented = False
                decoder += f" / OpenCV {cv2.__version__}"
                if pixels.dtype != np.uint16:
                    raise ValueError("Der Decoder hat die Quelldatei nicht mit 16 Bit ausgegeben.")
                if icc:
                    if pixels.ndim != 2:
                        raise ValueError("Farbprofile in 16-Bit-Mehrkanalbildern werden nicht unterstützt.")
                    conversion = "Graustufenwerte unverändert, eingebettetes Profil in der Originaldatei."
            else:
                source.load()
                preoriented = False
                alpha = source.convert("RGBA").getchannel("A") if (
                    "A" in source.getbands() or "transparency" in source.info
                ) else None
                if icc:
                    colour = source if source.mode in {"RGB", "CMYK", "L", "LAB"} else source.convert("RGB")
                    colour = _to_srgb(colour, icc)
                    conversion = "Eingebettetes ICC-Farbprofil nach sRGB umgerechnet."
                elif source.mode in {"1", "L"} and alpha is None:
                    colour = source.convert("L")
                    conversion = "Graustufen ohne Farbprofilumrechnung."
                else:
                    colour = source.convert("RGB")
                    if source.mode not in {"RGB", "RGBA"}:
                        conversion = f"Dekodierter Farbmodus {source.mode} nach RGB umgerechnet."
                if alpha is not None:
                    colour.putalpha(alpha)
                pixels = np.array(colour)
                if pixels.ndim == 3:
                    cvt = cv2.COLOR_RGBA2BGRA if pixels.shape[2] == 4 else cv2.COLOR_RGB2BGR
                    pixels = cv2.cvtColor(pixels, cvt)
            pixels = np.ascontiguousarray(pixels) if preoriented else orient_pixels(pixels, orientation)
            expected_shape = (width, height) if orientation >= 5 else (height, width)
            if pixels.shape[:2] != expected_shape:
                raise ValueError("Die dekodierte Orientierung ergibt unerwartete Bilddimensionen.")
            meta = {
                "format": source.format, "decoder": decoder, "source_width": width, "source_height": height,
                "width": pixels.shape[1], "height": pixels.shape[0], "source_bits": bits,
                "bit_depth": pixels.dtype.itemsize * 8, "colour_processing": conversion,
                "orientation": orientation, "source_to_base": list(orientation_affine(orientation, width, height)),
                **_capture_metadata(exif),
            }
            meta.update(technical_indicators(pixels))
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError, cv2.error) as exc:
        raise ValueError("Die Bilddatei konnte nicht dekodiert werden.") from exc
    return encode_png(pixels), meta


def _to_srgb(colour: Image.Image, icc: bytes) -> Image.Image:
    try:
        return ImageCms.profileToProfile(colour, io.BytesIO(icc), ImageCms.createProfile("sRGB"), outputMode="RGB")
    except ImageCms.PyCMSError as exc:
        raise ValueError("Das eingebettete Farbprofil konnte nicht angewendet werden.") from exc


def technical_indicators(pixels: np.ndarray) -> dict:
    if pixels.ndim == 3:
        pixels = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)
    max_value = np.iinfo(pixels.dtype).max
    step = max(1, math.ceil(max(pixels.shape) / 1024))
    thumb = np.ascontiguousarray(pixels[::step, ::step], dtype=np.float32) / max_value
    return {
        "tonal_clip_min_fraction": float(np.count_nonzero(pixels == 0) / pixels.size),
        "tonal_clip_max_fraction": float(np.count_nonzero(pixels == max_value) / pixels.size),
        "laplacian_variance": float(cv2.Laplacian(thumb, cv2.CV_32F).var()),
        "sharpness_sample_step": step,
    }


def _geometry(width: int, height: int, options: dict, rect) -> tuple[np.ndarray, tuple[int, int]]:
    if rect is not None and np.shape(rect) == (4, 2):
        quad = np.asarray(rect, dtype=float)
        u, v = quad[1] - quad[0], quad[3] - quad[0]
        w, h = np.linalg.norm(u), np.linalg.norm(v)
        if (not np.isfinite(quad).all() or min(w, h) < 1
                or abs(u @ v) > w * h * 1e-5
                or not np.allclose(quad[2], quad[0] + u + v, atol=1e-5)
                or (quad < -1e-5).any() or (quad > [width + 1e-5, height + 1e-5]).any()):
            raise ValueError("Das orientierte Rechteck liegt nicht gültig im Ausgangsbild.")
        local = np.stack((u / w, v / h))
        display, size = _transformed_rectangle(w, h, options)
        linear = display[:, :2] @ local
        return np.column_stack((linear, display[:, 2] - linear @ quad[0])), size
    x0, y0, x1, y1 = (0, 0, width, height) if rect is None else bounded_rect(rect, width, height)
    matrix, size = _transformed_rectangle(x1 - x0, y1 - y0, options)
    matrix[:, 2] -= matrix[:, :2] @ [x0, y0]
    return matrix, size


def _transformed_rectangle(w, h, options):
    radians = math.radians(options["rotation"])
    cosine, sine = round(math.cos(radians), 15), round(math.sin(radians), 15)
    rotation = np.array([[cosine, -sine], [sine, cosine]])
    flip = np.diag([-1, 1]) if options["mirror"] else np.eye(2)
    linear = rotation @ flip
    corners = np.array([[0, 0], [w, 0], [0, h], [w, h]]) @ linear.T
    low, high = corners.min(axis=0), corners.max(axis=0)
    offset = -low
    size = tuple(int(max(1, math.ceil(round(v, 12)))) for v in high - low)
    check_size(*size)
    return np.column_stack((linear, offset)), size


def _options(adjustments: dict) -> dict:
    options = DEFAULT_ADJUSTMENTS | adjustments
    for key, low, high in [("brightness", -100, 100), ("contrast", -100, 100), ("saturation", -100, 100),
                           ("gamma", 0.2, 5), ("rotation", -180, 180)]:
        if not low <= float(options[key]) <= high:
            raise ValueError("Ein Bildreglerwert liegt ausserhalb des unterstützten Bereichs.")
        options[key] = float(options[key])
    return options


def view_affine(width: int, height: int, adjustments: dict, rect=None) -> tuple[float, ...]:
    matrix, _ = _geometry(width, height, _options(adjustments), rect)
    return tuple(map(float, matrix.flat))


def _tone_pixels(pixels, options):
    brightness, contrast, gamma, saturation = (options[key] for key in ("brightness", "contrast", "gamma", "saturation"))
    if not options["grayscale"] and (brightness, contrast, gamma, saturation) == (0, 0, 1, 0):
        return pixels
    alpha = None
    if pixels.ndim == 3 and pixels.shape[2] == 4:
        alpha = pixels[:, :, 3]
        pixels = pixels[:, :, :3]
    if options["grayscale"] and pixels.ndim == 3:
        pixels = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)
    if (brightness, contrast, gamma) != (0, 0, 1):
        largest = np.iinfo(pixels.dtype).max
        tone = np.arange(largest + 1, dtype=np.float64) / largest + brightness / 100
        tone = (tone - 0.5) * (1 + contrast / 100) + 0.5
        tone = np.clip(tone, 0, 1) ** (1 / gamma)
        pixels = np.rint(tone * largest).astype(pixels.dtype)[pixels]
    if saturation and pixels.ndim == 3:
        grey = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)
        grey = cv2.cvtColor(grey, cv2.COLOR_GRAY2BGR)
        multiplier = 1 + saturation / 100
        pixels = cv2.addWeighted(pixels, multiplier, grey, 1 - multiplier, 0)
    if alpha is not None:
        if pixels.ndim == 2:
            pixels = cv2.cvtColor(pixels, cv2.COLOR_GRAY2BGR)
        pixels = np.dstack((pixels, alpha))
    return pixels


def render_pixels(pixels: np.ndarray, adjustments: dict, rect=None, *, categorical=False) -> np.ndarray:
    """Crop, tone-map, mirror and rotate a base raster without modifying it."""
    options = _options(adjustments)
    height, width = pixels.shape[:2]
    matrix, size = _geometry(width, height, options, rect)
    oriented = rect is not None and np.shape(rect) == (4, 2)
    x0, y0, x1, y1 = bounded_rect(rect, width, height) if rect is not None and not oriented else (0, 0, width, height)
    pixels = pixels[y0:y1, x0:x1]
    if not categorical:
        pixels = _tone_pixels(pixels, options)
    if not oriented and not options["mirror"] and not options["rotation"]:
        return pixels
    origin = np.array([x0, y0])
    # A quarter turn or an axis-aligned crop has no diagonal sampling edges.
    if not categorical and min(abs(matrix[0, 0]), abs(matrix[0, 1])) > 1e-8:
        return _render_supersampled(pixels, matrix, size, origin, rect if oriented else None)
    return _warp(pixels, matrix, size, origin, rect if oriented else None)


def _warp(pixels, matrix, size, origin, quad):
    # OpenCV treats index 0 as a sampling centre. The public affine uses
    # pixel edges, so add the cropped origin and convert both centres.
    centres = matrix.copy()
    centres[:, 2] += matrix[:, :2] @ (origin + 0.5) - 0.5
    result = cv2.warpAffine(pixels, centres, size, flags=cv2.INTER_NEAREST)
    if quad is not None:
        transformed = np.asarray(quad) @ matrix[:, :2].T + matrix[:, 2] - 0.5
        mask = np.zeros(result.shape[:2], dtype=np.uint8)
        cv2.fillConvexPoly(mask, np.rint(transformed * 256).astype(np.int32), 1, shift=8)
        result[mask == 0] = 0
    return result


def _render_supersampled(pixels, matrix, size, origin, quad):
    width, height = size
    factor = ROTATION_SUPERSAMPLING
    result = np.empty((height, width, *pixels.shape[2:]), dtype=pixels.dtype)
    # Sampling the source by nearest neighbour on the 4× canvas is equivalent
    # to replicating each source pixel before rotating. Tile the canvas so its
    # temporary raster stays bounded even for full-size photographs.
    for top in range(0, height, 128):
        rows = min(128, height - top)
        for left in range(0, width, 512):
            columns = min(512, width - left)
            tile_matrix = matrix * factor
            tile_matrix[:, 2] -= np.array([left, top]) * factor
            tile = _warp(pixels, tile_matrix, (columns * factor, rows * factor), origin, quad)
            if tile.ndim == 3 and tile.shape[2] == 4:
                # Average in premultiplied form to avoid a dark rim at transparent edges.
                weighted = tile.astype(np.float32)
                weighted[:, :, :3] *= weighted[:, :, 3:4]
                sampled = cv2.resize(weighted, (columns, rows), interpolation=cv2.INTER_AREA)
                rgb, alpha = sampled[:, :, :3], sampled[:, :, 3:4]
                np.divide(rgb, alpha, out=rgb, where=alpha > 0)
                tile_result = np.clip(np.rint(sampled), 0, np.iinfo(pixels.dtype).max).astype(pixels.dtype)
            else:
                tile_result = cv2.resize(tile, (columns, rows), interpolation=cv2.INTER_AREA)
            result[top:top + rows, left:left + columns] = tile_result
    return result


def render_png(source: Path | str | bytes, adjustments: dict, rect=None, *, categorical=False) -> bytes:
    return encode_png(render_pixels(read_pixels(source), adjustments, rect, categorical=categorical))


def polygon_mask(width: int, height: int, points) -> bytes:
    check_size(width, height)
    coordinates = np.asarray(points, dtype=np.float64)
    if (coordinates.ndim != 2 or coordinates.shape[1] != 2
            or not 3 <= len(coordinates) <= 4096 or not np.isfinite(coordinates).all()):
        raise ValueError("Eine Segmentierungsmaske benötigt mindestens drei gültige Polygonpunkte.")
    coordinates[:, 0] = np.clip(coordinates[:, 0], 0, width)
    coordinates[:, 1] = np.clip(coordinates[:, 1], 0, height)
    pixels = np.zeros((height, width), dtype=np.uint8)
    cv2.fillPoly(pixels, [np.rint((coordinates - 0.5) * 256).astype(np.int32)], 1, shift=8)
    return encode_png(pixels)
