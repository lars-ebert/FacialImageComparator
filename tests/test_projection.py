import cv2
import numpy as np
import pytest
from PySide6.QtCore import QPointF

from fic.imaging import read_pixels
from fic.projection import crop_scale, prepare_projection, project, write_crop_png
from fic.ui_view import ImageView


@pytest.mark.parametrize("mirror", [False, True])
def test_rotated_magnification_matches_geometric_pixel_coverage(mirror):
    pixels = np.array([[30, 250, 90], [130, 140, 220], [200, 70, 160]], np.uint8)
    source = prepare_projection(pixels, {"rotation": 27, "mirror": mirror})
    matrix = source.source_matrix() * 4.2
    matrix[:, 2] += [.37, -.46]
    inverse = cv2.invertAffineTransform(matrix)
    actual = project(source, matrix, (18, 18))
    reference = np.zeros_like(actual)
    for y, x in np.ndindex(actual.shape):
        corners = np.array([[x, y], [x+1, y], [x+1, y+1], [x, y+1]]) @ inverse[:, :2].T + inverse[:, 2]
        footprint = np.float32(corners)
        area = abs(np.linalg.det(inverse[:, :2]))
        weight = 0
        for sy, sx in np.ndindex(pixels.shape):
            square = np.float32([[sx, sy], [sx+1, sy], [sx+1, sy+1], [sx, sy+1]])
            overlap, _ = cv2.intersectConvexConvex(footprint, square)
            weight += pixels[sy, sx] * overlap / area
        reference[y, x] = np.clip(round(weight), 0, 255)
    assert np.max(np.abs(reference.astype(int) - actual)) <= 1
    assert set(pixels.flat) <= set(actual.flat)
    assert set(actual.flat) - set(pixels.flat) - {0}


def test_high_resolution_crop_keeps_native_sample_values_and_mapping(tmp_path):
    pixels = np.arange(80, dtype=np.uint16).reshape(8, 10) * 791
    rect = [2, 1, 9, 6]
    plain = prepare_projection(pixels, {}, rect)
    factor = crop_scale(plain)
    path = tmp_path / "Originalpixel.png"
    write_crop_png(path, plain, factor)
    saved = read_pixels(path)
    assert factor == 4 and saved.dtype == np.uint16
    assert np.array_equal(saved, np.repeat(np.repeat(pixels[1:6, 2:9], 4, axis=0), 4, axis=1))
    tilted = prepare_projection(pixels, {"rotation": 37}, rect)
    write_crop_png(path, tilted, factor)
    saved = read_pixels(path)
    assert saved.shape == (4 * tilted.size[1], 4 * tilted.size[0])
    assert set(saved.flat) <= set(pixels[1:6, 2:9].flat) | {0}
    matrix = tilted.source_matrix() * factor
    for y, x in np.ndindex(plain.pixels.shape):
        xp, yp = matrix @ [x + .5, y + .5, 1]
        assert saved[int(yp), int(xp)] == plain.pixels[y, x]


def test_view_projects_tilted_source_into_device_pixels(qtbot):
    pixels = np.where(np.indices((10, 10)).sum(axis=0) % 2, 230, 70).astype(np.uint8)
    source = prepare_projection(pixels, {"rotation": 23})
    window = ImageView()
    qtbot.addWidget(window)
    window.resize(200, 190)
    window.show()
    window.set_picture(source, dimensions=(10, 10))
    window.move_camera(QPointF(6.8, 6.2), 8.35)
    qtbot.waitUntil(lambda: window._rendered_projection is not None
                    and window._rendered_projection[0] == window._latest_projection[0], timeout=6000)
    _, left, top, right, bottom, dpr, matrix = window._rendered_projection[0]
    screenshot = window.viewport().grab().toImage().convertToFormat(window._rendered_projection[1].format())
    raster = screenshot.copy(left, top, right - left, bottom - top)
    actual = np.frombuffer(raster.constBits(), dtype=np.uint8).reshape(raster.height(), raster.bytesPerLine())[:, :raster.width()]
    expected = project(source, np.asarray(matrix).reshape(2, 3), (right - left, bottom - top))
    assert dpr == window.viewport().devicePixelRatioF()
    assert np.array_equal(actual, expected)
    assert {70, 230} < set(actual.flat)
