import sqlite3

import numpy as np
from PIL import Image
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QImage

from fic.alignment import common_reference, eye_angle
from fic.imaging import decode_image, encode_png, read_pixels, render_pixels, view_affine
from fic.inference import locate
from fic.model_files import manifest
from fic.reporting import export_package, import_package
from fic.store import CaseStore, history_index, write_asset
from fic.ui_view import ImageView


def test_branches_and_archived_assets_survive_reopen_and_export(tmp_path):
    root = tmp_path / "Fall"
    case = CaseStore.create(root, "A", "Sachbearbeitung")
    case.update_case(number="B")
    b = case.data["revision"]
    asset = write_asset(root, "bilder/verlassen.png", b"Archiviere diese Bytes", "image/png")
    case.batch([("assets", asset)], fields={"number": "C"}, action="branch_fixture")
    c = case.data["revision"]
    assert case.snapshot_at(b)["number"] == "B"
    assert case.data["number"] == "C"
    assert case.jump(b)
    case.update_case(number="D")
    d = case.data["revision"]
    assert c not in case.active_history()
    assert history_index(case.data["events"])[1][d] == b
    assert not case.redo()
    assert case.snapshot_at(c)["assets"][asset["id"]] == asset | {
        key: case.snapshot_at(c)["assets"][asset["id"]][key] for key in ("created_at", "updated_at", "revision")
    }
    assert case.undo() and case.data["number"] == "B"
    assert case.redo() and case.data["number"] == "D"
    case.close()
    with sqlite3.connect(root / "untersuchung.sqlite3") as db:
        db.execute("DROP TABLE journal")
        db.execute("DROP TABLE working_state")
        db.execute("PRAGMA user_version=1")
    case = CaseStore.open(root)
    assert case.data["number"] == "D" and case.snapshot_at(0)["number"] == "A"
    archive = export_package(root, case.snapshot(), tmp_path / "Verlauf.zip")
    case.close()
    target = tmp_path / "Wiederimport"
    restored = CaseStore.restore(target, import_package(archive, target))
    try:
        assert restored.jump(c)
        assert restored.data["number"] == "C"
        assert (target / asset["path"]).read_bytes() == b"Archiviere diese Bytes"
        assert restored.verify() == []
    finally:
        restored.close()


def test_common_reference_switches_for_both_sides():
    left = {"eyes": [[10, 12], [25, 17]], "chin": [18, 30]}
    right = {"eyes": [[60, 14], [20, 14]], "chin": [40, 71]}
    assert -20 < eye_angle(left) < -10
    assert eye_angle(right) == 0
    assert common_reference(left, right)[0] == "chin"
    reference = common_reference(left, {"eyes": right["eyes"]})
    assert reference[0] == "eyes" and reference[1][1] == ([40, 14], 40)
    assert common_reference(left, {"eyes": [[0, 0], [0, 0]]}) is None


def test_nearest_rotation_zoom_and_oriented_crop(qtbot):
    cells = np.indices((30, 30)).sum(axis=0) % 2
    raster = np.where(cells, 220, 70).astype(np.uint8)
    rotated = render_pixels(raster, {"rotation": 31})
    assert set(np.unique(rotated)) <= {0, 70, 220}
    quad = [[12, 6], [24, 15], [15, 27], [3, 18]]
    crop = render_pixels(raster, {}, quad)
    assert crop.shape == (15, 15)
    assert set(np.unique(crop)) <= {0, 70, 220}
    affine = np.asarray(view_affine(30, 30, {}, quad)).reshape(2, 3)
    assert np.allclose(affine @ [*quad[1], 1], [15, 0])
    view = ImageView()
    qtbot.addWidget(view)
    view.resize(210, 190)
    view.show()
    image = QImage(rotated.data, rotated.shape[1], rotated.shape[0], rotated.strides[0],
                   QImage.Format.Format_Grayscale8).copy()
    view.set_picture(image)
    view.actual()
    assert abs(view.transform().m11() * view.viewport().devicePixelRatioF() - 1) < 1e-6
    view.scale(1.37, 1.37)
    shot = view.viewport().grab().toImage()
    center = view.mapFromScene(QPointF(image.width() / 2, image.height() / 2))
    ratio = shot.devicePixelRatio()
    colors = {shot.pixelColor(round(center.x() * ratio) + x, round(center.y() * ratio) + y).red()
              for x in range(-7, 8) for y in range(-7, 8)}
    assert colors == {70, 220}


def test_bmp_import_and_distinct_model_failures(tmp_path):
    path = tmp_path / "Aufnahme.bmp"
    Image.new("RGB", (48, 36), (12, 61, 218)).save(path)
    png, meta = decode_image(path)
    assert (meta["width"], meta["height"]) == (48, 36)
    assert read_pixels(png)[0, 0].tolist() == [218, 61, 12]
    assert locate(path, tmp_path)["error_codes"] == {"yunet": "missing_model"}
    filename = manifest()["models"]["yunet"]["filename"]
    (tmp_path / filename).write_bytes(b"incorrect")
    assert locate(path, tmp_path)["error_codes"] == {"yunet": "invalid_model"}


def test_drawing_and_moving_an_oriented_roi_in_the_view(qtbot):
    pixels = np.full((200, 250), 70, dtype=np.uint8)
    transform = view_affine(250, 200, {"rotation": 27})
    raster = QImage.fromData(encode_png(render_pixels(pixels, {"rotation": 27})))
    view = ImageView()
    qtbot.addWidget(view)
    view.resize(520, 450)
    view.show()
    view.set_picture(raster, transform, (250, 200))
    view.edit("workspace")
    results = []
    view.rectangle.connect(results.append)
    center = view.viewport().rect().center()
    qtbot.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=center - QPoint(40, 35))
    qtbot.mouseMove(view.viewport(), pos=center + QPoint(40, 35))
    qtbot.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=center + QPoint(40, 35))
    first = results[-1]["quad"]
    assert abs(first[0][1] - first[1][1]) > 5
    first_view = [view._transform.map(QPointF(*vertex)) for vertex in first]
    assert abs(first_view[0].y() - first_view[1].y()) < 1e-6
    view.edit("workspace", first)
    qtbot.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=center)
    qtbot.mouseMove(view.viewport(), pos=center + QPoint(21, 12))
    qtbot.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=center + QPoint(21, 12))
    delta = np.asarray(results[-1]["quad"]) - np.asarray(first)
    assert results[-1]["editing"] and np.ptp(delta, axis=0).max() < 1e-6
