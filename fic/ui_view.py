"""Bildbetrachter mit Bearbeitung in vollaufgelösten Basiskoordinaten."""

from pathlib import Path
from math import ceil, dist, floor, hypot, isfinite
from concurrent.futures import ThreadPoolExecutor
from weakref import ref

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal, QTimer
from PySide6.QtGui import QColor, QBrush, QImage, QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QTransform
from PySide6.QtWidgets import QGraphicsScene, QGraphicsView

from .alignment import eye_angle
from .projection import Projection, project
from .ui_text import T


_PROJECTORS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="Bildprojektion")


def _raster_image(pixels):
    if pixels.dtype == np.uint16:
        pixels = ((pixels.astype(np.uint32) + 128) // 257).astype(np.uint8)
    pixels = np.ascontiguousarray(pixels)
    count = 1 if pixels.ndim == 2 else pixels.shape[2]
    formats = {1: QImage.Format.Format_Grayscale8, 3: QImage.Format.Format_BGR888, 4: QImage.Format.Format_ARGB32}
    return QImage(pixels.data, pixels.shape[1], pixels.shape[0], pixels.strides[0], formats[count]).copy()


def _project_image(projection, matrix, size, ratio):
    image = _raster_image(project(projection, matrix, size))
    image.setDevicePixelRatio(ratio)
    return image


class ImageView(QGraphicsView):
    navigation = Signal()
    navigation_done = Signal()
    activated = Signal()
    picture_changed = Signal()
    viewport_changed = Signal()
    fit_requested = Signal()
    gesture = Signal(object)
    edit_exit = Signal()
    alignment = Signal(object)
    files_dropped = Signal(list)
    rectangle = Signal(object)
    polygon = Signal(list)
    selected = Signal(object)
    projection_ready = Signal(object, object)

    def __init__(self, *, accept_files=False, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setBackgroundBrush(QColor("#151e28"))
        self.setMinimumHeight(175)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAcceptDrops(accept_files)
        self.viewport().setAcceptDrops(accept_files)
        self._message = T["drop"] if accept_files else T["no_frame"]
        self._image = None
        self._fit = True
        self._drag = None
        self._mode = None
        self._start = None
        self._working = None
        self._rect_mode = None
        self._rect_original = None
        self._points = []
        self._transform = QTransform()
        self._bounds = (0, 0)
        self._rectangles = []
        self._guide_eyes = None
        self._guides_visible = False
        self._reference = None
        self.shared_zoom_limits = None
        self._space = False
        self._press = None
        self._pan_moved = False
        self._image_rect = QRectF()
        self._rendered_projection = None
        self._latest_projection = None
        self._projection_running = False
        self._fallback_raster = None
        self._projection_timer = QTimer(self, interval=35, singleShot=True)
        self._projection_timer.timeout.connect(self._start_projection)
        self.projection_ready.connect(self._accept_projection, Qt.ConnectionType.QueuedConnection)
        self.presentation = None
        self._navigation_timer = QTimer(self, interval=280, singleShot=True)
        self._navigation_timer.timeout.connect(self.navigation_done)

    def show_message(self, text):
        self.set_picture(None)
        self._message = text
        self.viewport().update()

    def set_picture(self, image, affine=None, dimensions=None, *, rectangles=(), points=(), mask=None, notes=(), guides=None):
        previous_center = None
        if self._image is not None and not self._fit:
            inverse, _ = self._transform.inverted()
            previous_center = inverse.map(self.scene_position(self.viewport_center()))
        self._image = image
        self._rendered_projection = self._latest_projection = self._fallback_raster = None
        if isinstance(image, Projection):
            affine = image.affine
        self._rectangles = tuple(rectangles)
        self.presentation = (image, affine, dimensions, {"rectangles": tuple(rectangles),
                             "points": tuple(points), "mask": mask, "notes": tuple(notes),
                             "guides": guides}) if image is not None else None
        self.set_alignment_reference(guides)
        self.scene().clear()
        self._working = None
        if image is None or (isinstance(image, QImage) and image.isNull()):
            self._image = None
            self._image_rect = QRectF()
            self._reference = None
            self._fit = True
            self.scene().setSceneRect(QRectF())
            self.viewport().update()
            self.picture_changed.emit()
            return
        if isinstance(image, Projection):
            self._fallback_raster = _raster_image(image.pixels)
            self._image_rect = QRectF(0, 0, *image.size)
        else:
            self.scene().addPixmap(QPixmap.fromImage(image)).setTransformationMode(Qt.TransformationMode.FastTransformation)
            self._image_rect = QRectF(0, 0, image.width(), image.height())
        self.scene().setSceneRect(self._image_rect)
        a, b, c, d, e, f = affine or (1, 0, 0, 0, 1, 0)
        self._transform = QTransform(a, d, b, e, c, f)
        self._bounds = dimensions or (self._image_rect.width(), self._image_rect.height())
        if mask is not None and not mask.isNull():
            entry = self.scene().addPixmap(QPixmap.fromImage(mask))
            entry.setTransformationMode(Qt.TransformationMode.FastTransformation)
            entry.setTransform(self._transform)
            entry.setZValue(1)
        for identifier, xyxy, is_selected in self._rectangles:
            if xyxy is not None:
                self._outline(xyxy, "#7ee0b9" if is_selected else "#ffd080")
        for x, y in points:
            point = self._transform.map(QPointF(x, y))
            marker = self.scene().addEllipse(point.x()-1.5, point.y()-1.5, 3, 3, QPen(Qt.PenStyle.NoPen), QBrush(QColor("#70d7ff")))
            marker.setZValue(2)
        for x, y, note in notes:
            point = self._transform.map(QPointF(x, y))
            entry = self.scene().addSimpleText(note)
            entry.setBrush(QColor("#ffdb90"))
            entry.setPos(point)
            entry.setZValue(3)
        if self._fit:
            self.fit_picture()
        elif previous_center is not None:
            self.move_camera(self._transform.map(previous_center), self.transform().m11())
        self.picture_changed.emit()

    def drawBackground(self, painter, rect):
        super().drawBackground(painter, rect)
        projection = self._image
        if not isinstance(projection, Projection):
            return
        camera = self.viewportTransform()
        ratio = self.viewport().devicePixelRatioF()
        bounds = camera.mapRect(self._image_rect)
        left, top = max(0, floor(bounds.left() * ratio)), max(0, floor(bounds.top() * ratio))
        right = min(ceil(self.viewport().width() * ratio), ceil(bounds.right() * ratio))
        bottom = min(ceil(self.viewport().height() * ratio), ceil(bounds.bottom() * ratio))
        if right <= left or bottom <= top:
            self._latest_projection = None
            return
        matrix = projection.source_matrix() * (camera.m11() * ratio)
        matrix[:, 2] += [camera.dx() * ratio - left, camera.dy() * ratio - top]
        key = id(projection), left, top, right, bottom, ratio, tuple(matrix.flat)
        if self._rendered_projection is not None and self._rendered_projection[0] == key:
            painter.save()
            painter.resetTransform()
            painter.drawImage(QPointF(left / ratio, top / ratio), self._rendered_projection[1])
            painter.restore()
            return
        if self._latest_projection is None or self._latest_projection[0] != key:
            self._latest_projection = key, projection, matrix, (right - left, bottom - top), ratio
            self._projection_timer.start()
        # Use the same original pixel grid in the immediate pan/zoom preview.
        a, b, c, d, e, f = projection.source_matrix().flat
        mapping = QTransform(a, d, b, e, c, f)
        painter.save()
        if projection.crop:
            path = QPainterPath()
            path.addPolygon(mapping.map(QPolygonF([QPointF(*point) for point in projection.crop])))
            painter.setClipPath(path, Qt.ClipOperation.IntersectClip)
        painter.setWorldTransform(mapping, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        painter.drawImage(QPointF(), self._fallback_raster)
        painter.restore()

    def _start_projection(self):
        if not self.isVisible():
            self._latest_projection = None
            return
        if self._projection_running or not self._latest_projection:
            return
        key, *arguments = self._latest_projection
        self._projection_running = True
        view = ref(self)

        def complete(future):
            try:
                image = future.result()
            except (ValueError, RuntimeError, MemoryError):
                image = None
            if widget := view():
                try:
                    widget.projection_ready.emit(key, image)
                except RuntimeError:
                    pass  # The window closed during projection.

        _PROJECTORS.submit(_project_image, *arguments).add_done_callback(complete)

    def _accept_projection(self, key, image):
        self._projection_running = False
        if self._latest_projection is None:
            return
        if self._latest_projection[0] == key:
            if image is not None:
                self._rendered_projection = key, image
                self.viewport().update()
        elif self.isVisible():
            self._projection_timer.start()

    @staticmethod
    def geometry_points(geometry):
        if isinstance(geometry[0], (list, tuple)):
            return [QPointF(*point) for point in geometry]
        x0, y0, x1, y1 = geometry
        return [QPointF(x0, y0), QPointF(x1, y0), QPointF(x1, y1), QPointF(x0, y1)]

    def _outline(self, xyxy, color):
        polygon = QPolygonF(self.geometry_points(xyxy))
        pen = QPen(QColor(color), 2)
        pen.setCosmetic(True)
        item = self.scene().addPolygon(self._transform.map(polygon), pen)
        item.setZValue(4)
        return item

    def fit(self):
        if self._image is not None:
            self.fit_picture()
            self.fit_requested.emit()
            self.navigation_done.emit()

    def fit_picture(self):
        self._fit = True
        if self._image is not None:
            self.scene().setSceneRect(self._image_rect)
            self.fitInView(self._image_rect, Qt.AspectRatioMode.KeepAspectRatio)
            self.centerOn(self._image_rect.center())

    def actual(self):
        if self._image is None:
            return
        self._fit = False
        self.move_camera(self.scene_position(self.viewport_center()), 1 / self.viewport().devicePixelRatioF())
        self.navigation.emit()
        self.navigation_done.emit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._fit:
            self.fit_picture()
        self.viewport_changed.emit()

    def drawForeground(self, painter, rect):
        super().drawForeground(painter, rect)
        if self._image is None:
            painter.save()
            painter.resetTransform()
            painter.setPen(QColor("#d3e0e9"))
            painter.drawText(self.viewport().rect().adjusted(14, 14, -14, -14), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self._message)
            painter.restore()
        elif self._mode in {"workspace", "rect"} and self._rect_original:
            painter.save()
            painter.resetTransform()
            painter.setPen(QColor("#21414e"))
            painter.setBrush(QColor("#a2f0d3"))
            for point in self.geometry_points(self._rect_original):
                screen = self.mapFromScene(self._transform.map(point))
                painter.drawRect(screen.x() - 4, screen.y() - 4, 8, 8)
            painter.restore()
        if lines := self.alignment_lines():
            painter.save()
            painter.setClipRect(self._image_rect)
            for colour, width in (("#152633", 3), ("#8df3ff", 1)):
                pen = QPen(QColor(colour), width, Qt.PenStyle.DashLine)
                pen.setCosmetic(True)
                pen.setDashPattern([8 / width, 5 / width])
                painter.setPen(pen)
                for start, end in lines:
                    painter.drawLine(start, end)
            painter.restore()

    def show_alignment_guides(self, visible):
        self._guides_visible = visible
        self.viewport().update()

    def set_alignment_reference(self, reference):
        self._guide_eyes = reference["eyes"] if reference and eye_angle(reference) is not None else None
        if self.presentation is not None:
            self.presentation[3]["guides"] = reference
        self.viewport().update()

    def alignment_lines(self):
        if self._image is None or not self._guides_visible or not self._guide_eyes:
            return ()
        a, b = (self._transform.map(QPointF(*eye)) for eye in self._guide_eyes)
        spacing = dist(a.toTuple(), b.toTuple())
        left = min(a.x(), b.x()) - 0.25 * spacing
        right = max(a.x(), b.x()) + 0.25 * spacing
        above = min(a.y(), b.y()) - 0.12 * spacing
        below = max(a.y(), b.y()) + 0.12 * spacing
        return tuple((QPointF(left, y), QPointF(right, y)) for y in (above, below))

    def edit(self, mode, rect=None):
        self._mode = mode
        self._points = []
        self._rect_original = rect
        self.viewport().setCursor(Qt.CursorShape.CrossCursor if mode else Qt.CursorShape.ArrowCursor)
        self.viewport().update()

    def set_reference(self, origin=None, length=None):
        self._reference = (self._transform.map(QPointF(*origin)), length) if origin is not None else (
            self._image_rect.center(), max(1, self._image_rect.width(), self._image_rect.height()))

    def viewport_center(self):
        return QPointF(self.viewport().width() / 2, self.viewport().height() / 2)

    def scene_position(self, position):
        inverse, _ = self.viewportTransform().inverted()
        return inverse.map(position)

    def reference(self):
        if self._reference is None:
            self.set_reference()
        return self._reference

    def normalized_bounds(self):
        origin, unit = self.reference()
        return QRectF((self._image_rect.topLeft() - origin) / unit, self._image_rect.size() / unit)

    def zoom_for_scale(self, scale):
        return scale * self.reference()[1] * self.viewport().devicePixelRatioF()

    def move_camera(self, center, scale):
        half = self.viewport_center() / scale
        margin = QPointF(4 / scale, 4 / scale)
        extent = QRectF(center - half - margin, center + half + margin)
        self.scene().setSceneRect(self._image_rect.united(extent))
        if self.transform().m11() != scale:
            self.setTransform(QTransform.fromScale(scale, scale))
        self.centerOn(center)

    def bookmark(self):
        if self._image is None:
            return None
        origin, unit = self.reference()
        offset = self.scene_position(self.viewport_center()) - origin
        return {"x": offset.x() / unit, "y": offset.y() / unit,
                "zoom": self.zoom_for_scale(self.transform().m11())}

    @staticmethod
    def valid_bookmark(bookmark):
        return (isinstance(bookmark, dict) and all(
            isinstance(value, (int, float)) and isfinite(value)
            for value in (bookmark.get(key) for key in ("x", "y", "zoom"))) and bookmark["zoom"] > 0)

    def compatible_bookmark(self, entry, basis):
        if self._image is None or not self.valid_bookmark(entry) or entry.get("basis", basis) != basis:
            return None
        if "basis" not in entry and basis == "image":
            width, height = self._image_rect.width(), self._image_rect.height()
            ratio = min(width, height) / max(width, height)
            return {**entry, "x": entry["x"] * ratio, "y": entry["y"] * ratio, "zoom": entry["zoom"] / ratio}
        return entry

    def apply_bookmark(self, bookmark):
        if self._image is None or not self.valid_bookmark(bookmark):
            return
        scale = bookmark["zoom"] / self.zoom_for_scale(1)
        origin, unit = self.reference()
        self._fit = False
        center = origin + QPointF(bookmark["x"] * unit, bookmark["y"] * unit)
        self.move_camera(center, scale)

    def _base_position(self, pos):
        inverse, _ = self._transform.inverted()
        p = inverse.map(self.mapToScene(pos))
        width, height = self._bounds
        return QPointF(min(max(p.x(), 0), width), min(max(p.y(), 0), height))

    def _clear_working(self):
        if self._working is not None:
            self.scene().removeItem(self._working)
            self._working = None

    def _update_polygon(self):
        self._clear_working()
        if self._points:
            pen = QPen(QColor("#83d9f5"), 2)
            pen.setCosmetic(True)
            self._working = self.scene().addPolygon(self._transform.map(QPolygonF(self._points)), pen)
            self._working.setZValue(4)

    def _enter_rect_edit(self, point):
        self._rect_mode = None
        self._corner = None
        if self._rect_original is None:
            return
        corners = self.geometry_points(self._rect_original)
        pointer = self.mapFromScene(self._transform.map(point))
        distances = [(self.mapFromScene(self._transform.map(corner)) - pointer).manhattanLength() for corner in corners]
        index = min(range(len(corners)), key=distances.__getitem__)
        if distances[index] <= 12:
            self._rect_mode = "resize"
            self._corner = index
            return
        if QPolygonF(corners).containsPoint(point, Qt.FillRule.OddEvenFill):
            self._rect_mode = "move"

    def _inside(self, point):
        w, h = self._bounds
        return -1e-6 <= point.x() <= w + 1e-6 and -1e-6 <= point.y() <= h + 1e-6

    def _limit(self, origins, targets):
        if all(self._inside(p) for p in targets):
            return targets
        low, high = 0, 1
        for _ in range(24):
            scale = (low + high) / 2
            if all(self._inside(a + (b - a) * scale) for a, b in zip(origins, targets)):
                low = scale
            else:
                high = scale
        return [a + (b - a) * low for a, b in zip(origins, targets)]

    def _new_rect(self, point):
        if self._rect_mode == "move":
            corners = self.geometry_points(self._rect_original)
            width, height = self._bounds
            dx = min(max(point.x() - self._start.x(), -min(p.x() for p in corners)), width - max(p.x() for p in corners))
            dy = min(max(point.y() - self._start.y(), -min(p.y() for p in corners)), height - max(p.y() for p in corners))
            return [p + QPointF(dx, dy) for p in corners]
        if self._rect_mode == "resize":
            points = self.geometry_points(self._rect_original)
            i = self._corner
            anchor = points[(i + 2) % 4]
            delta = point - anchor
            target = list(points)
            for neighbour in ((i - 1) % 4, (i + 1) % 4):
                axis = points[neighbour] - anchor
                distance = hypot(axis.x(), axis.y())
                amount = max(3 / distance, QPointF.dotProduct(delta, axis) / distance**2)
                target[neighbour] = anchor + axis * amount
            target[i] = target[(i - 1) % 4] + target[(i + 1) % 4] - anchor
            return self._limit(points, target)
        a, b = self._transform.map(self._start), self._transform.map(point)
        inverse, _ = self._transform.inverted()
        pixels = [inverse.map(p) for p in (
            a, QPointF(b.x(), a.y()), b, QPointF(a.x(), b.y()))]
        points = self._limit([self._start] * 4, pixels)
        if b.x() < a.x():
            points = [points[i] for i in (1, 0, 3, 2)]
        if b.y() < a.y():
            points = [points[i] for i in (3, 2, 1, 0)]
        return points

    def _geometry(self, point):
        points = self._new_rect(point)
        return [[p.x(), p.y()] for p in points]

    def _picked(self, point):
        found = []
        for identifier, geometry, _ in self._rectangles:
            if geometry and QPolygonF(self.geometry_points(geometry)).containsPoint(point, Qt.FillRule.OddEvenFill):
                bounds = QPolygonF(self.geometry_points(geometry)).boundingRect()
                found.append((bounds.width() * bounds.height(), identifier))
        return min(found, key=lambda entry: entry[0])[1] if found else None

    def wheelEvent(self, event):
        if self._image is None:
            return
        steps = event.angleDelta().y() / 120 or event.pixelDelta().y() / 60
        if steps:
            scale = self.transform().m11()
            unit = self.zoom_for_scale(1)
            low, high = self.shared_zoom_limits or (self.zoom_for_scale(.015), self.zoom_for_scale(32))
            target = scale * 1.18 ** max(-20, min(20, steps))
            target = min(max(target, min(scale, low / unit)), max(scale, high / unit))
            offset = event.position() - self.viewport_center()
            anchor = self.scene_position(event.position())
            self._fit = False
            self.move_camera(anchor - offset / target, target)
            self.navigation.emit()
            self._navigation_timer.start()
        event.accept()

    def mousePressEvent(self, event):
        button = event.button()
        self.activated.emit()
        if self._image is not None and (button == Qt.MouseButton.MiddleButton or (
            button == Qt.MouseButton.LeftButton and (not self._mode or self._space)
        )):
            self._drag = self._press = event.position().toPoint()
            self._pan_button = button
            self._pan_moved = False
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self._image is not None:
            point = self._base_position(event.position().toPoint())
            if self._mode == "alignment":
                self._points.append(point)
                if len(self._points) == 3:
                    self.alignment.emit([[p.x(), p.y()] for p in self._points])
                    self.edit("workspace")
            elif self._mode == "polygon":
                self._points.append(point)
                self._update_polygon()
            elif self._mode in {"rect", "workspace"}:
                self._start = point
                self._press = event.position().toPoint()
                self._enter_rect_edit(point)
            else:
                selected = self._picked(point)
                if selected:
                    self.selected.emit(selected)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        pos = event.position().toPoint()
        if self._drag is not None:
            if not self._pan_moved and (pos - self._press).manhattanLength() < 4:
                return
            delta = pos - self._drag
            self._drag = pos
            self._fit = False
            self._pan_moved = True
            scale = self.transform().m11()
            self.move_camera(self.scene_position(self.viewport_center() - QPointF(delta)), scale)
            self.navigation.emit()
        elif self._start is not None and self._mode in {"rect", "workspace"}:
            self._clear_working()
            geometry = self._geometry(self._base_position(pos))
            self._working = self._outline(geometry, "#76d9ff")
            self.gesture.emit(geometry)
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._drag is not None and event.button() == self._pan_button:
            self._drag = None
            self.viewport().setCursor(Qt.CursorShape.CrossCursor if self._mode else Qt.CursorShape.ArrowCursor)
            if self._pan_moved:
                self.navigation_done.emit()
            elif event.button() == Qt.MouseButton.LeftButton:
                picked = self._picked(self._base_position(event.position().toPoint()))
                if picked:
                    self.selected.emit(picked)
        elif event.button() == Qt.MouseButton.LeftButton and self._mode in {"rect", "workspace"} and self._start is not None:
            position = event.position().toPoint()
            quad = self._geometry(self._base_position(position))
            self._clear_working()
            self._start = None
            if (position - self._press).manhattanLength() < 4:
                picked = self._picked(self._base_position(position))
                if picked:
                    self.selected.emit(picked)
            else:
                self.rectangle.emit({"quad": quad, "editing": self._rect_mode is not None})
            self.gesture.emit(None)
        else:
            super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if self._mode == "polygon" and event.button() == Qt.MouseButton.LeftButton:
            point = self._base_position(event.position().toPoint())
            if not self._points or self._points[-1] != point:
                self._points.append(point)
            if len(self._points) >= 3:
                points = [[p.x(), p.y()] for p in self._points]
                self._clear_working()
                self.edit(None)
                self.polygon.emit(points)
            return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event):
        if self._mode == "alignment" and len(self._points) >= 2 and event.key() in {Qt.Key.Key_Return, Qt.Key.Key_Enter}:
            self.alignment.emit([[p.x(), p.y()] for p in self._points])
            self.edit("workspace")
            return
        if event.key() == Qt.Key.Key_Space:
            self._space = True
            return
        if event.key() == Qt.Key.Key_Escape and self._mode:
            if self._start is not None or self._points or self._drag is not None:
                self._clear_working()
                self._start = self._drag = None
                self._points = []
                self.gesture.emit(None)
            else:
                self.edit_exit.emit()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key.Key_Space:
            self._space = False
        else:
            super().keyReleaseEvent(event)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dropEvent(self, event):
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            event.acceptProposedAction()
            self.files_dropped.emit(paths)
