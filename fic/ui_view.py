"""Bildbetrachter mit Bearbeitung in vollaufgelösten Basiskoordinaten."""

from pathlib import Path
from math import hypot, isfinite

from PySide6.QtCore import QPointF, QRectF, Qt, Signal, QTimer
from PySide6.QtGui import QColor, QBrush, QPainter, QPen, QPixmap, QPolygonF, QTransform
from PySide6.QtWidgets import QGraphicsScene, QGraphicsView

from .ui_text import T


class ImageView(QGraphicsView):
    navigation = Signal()
    navigation_done = Signal()
    activated = Signal()
    picture_changed = Signal()
    gesture = Signal(object)
    edit_exit = Signal()
    alignment = Signal(object)
    files_dropped = Signal(list)
    rectangle = Signal(object)
    polygon = Signal(list)
    selected = Signal(object)

    def __init__(self, *, accept_files=False, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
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
        self._reference = None
        self._space = False
        self._press = None
        self._pan_moved = False
        self._image_rect = QRectF()
        self.presentation = None
        self._navigation_timer = QTimer(self, interval=280, singleShot=True)
        self._navigation_timer.timeout.connect(self.navigation_done)

    def show_message(self, text):
        self.set_picture(None)
        self._message = text
        self.viewport().update()

    def set_picture(self, image, affine=None, dimensions=None, *, rectangles=(), points=(), mask=None, notes=()):
        previous_center = None
        if self._image is not None and not self._fit:
            inverse, _ = self._transform.inverted()
            previous_center = inverse.map(self.mapToScene(self.viewport().rect().center()))
        self._image = image
        self._rectangles = tuple(rectangles)
        self.presentation = (image, affine, dimensions, {"rectangles": tuple(rectangles),
                             "points": tuple(points), "mask": mask, "notes": tuple(notes)}) if image is not None else None
        self.scene().clear()
        self._working = None
        if image is None or image.isNull():
            self._reference = None
            self.scene().setSceneRect(QRectF())
            self.viewport().update()
            self.picture_changed.emit()
            return
        self.scene().addPixmap(QPixmap.fromImage(image)).setTransformationMode(Qt.TransformationMode.FastTransformation)
        self._image_rect = QRectF(0, 0, image.width(), image.height())
        self.scene().setSceneRect(self._image_rect)
        a, b, c, d, e, f = affine or (1, 0, 0, 0, 1, 0)
        self._transform = QTransform(a, d, b, e, c, f)
        self._bounds = dimensions or (image.width(), image.height())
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
            self.fit()
        elif previous_center is not None:
            center = self._transform.map(previous_center)
            pad = max(self._image_rect.width(), self._image_rect.height())
            self.scene().setSceneRect(self._image_rect.adjusted(-pad, -pad, pad, pad))
            self.centerOn(center)
        self.picture_changed.emit()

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
        self._fit = True
        if self._image is not None:
            self.fitInView(self._image_rect, Qt.AspectRatioMode.KeepAspectRatio)
            self.centerOn(self._image_rect.center())

    def actual(self):
        self._fit = False
        self.resetTransform()
        ratio = self.viewport().devicePixelRatioF()
        if ratio != 1:
            self.scale(1 / ratio, 1 / ratio)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._fit:
            self.fit()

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

    def edit(self, mode, rect=None):
        self._mode = mode
        self._points = []
        self._rect_original = rect
        self.viewport().setCursor(Qt.CursorShape.CrossCursor if mode else Qt.CursorShape.ArrowCursor)
        self.viewport().update()

    def set_reference(self, origin=None, length=None):
        if self._image is None:
            return
        self._reference = (self._transform.map(QPointF(*origin)), length) if origin is not None else (
            self._image_rect.center(), max(1, min(self._image_rect.width(), self._image_rect.height())))

    def bookmark(self):
        if self._image is None:
            return None
        if self._reference is None:
            self.set_reference()
        origin, unit = self._reference
        offset = self.mapToScene(self.viewport().rect().center()) - origin
        return {"x": offset.x() / unit, "y": offset.y() / unit,
                "zoom": self.transform().m11() * unit * self.viewport().devicePixelRatioF()}

    def apply_bookmark(self, bookmark):
        if self._image is None or not bookmark:
            return
        if self._reference is None:
            self.set_reference()
        if not all(isfinite(bookmark.get(key, float("nan"))) for key in ("x", "y", "zoom")):
            return
        origin, unit = self._reference
        scale = bookmark["zoom"] / (unit * self.viewport().devicePixelRatioF())
        if not .005 <= scale <= 64:
            return
        self._fit = False
        center = origin + QPointF(bookmark["x"] * unit, bookmark["y"] * unit)
        pad = max(self._image_rect.width(), self._image_rect.height(),
                  self.viewport().width() / scale, self.viewport().height() / scale)
        self.scene().setSceneRect(self._image_rect.united(QRectF(center, center)).adjusted(-pad, -pad, pad, pad))
        self.setTransform(QTransform.fromScale(scale, scale))
        self.centerOn(center)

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
        factor = 1.18 if event.angleDelta().y() > 0 else 1 / 1.18
        scale = self.transform().m11() * factor
        if 0.015 <= scale <= 32:
            self._fit = False
            self.scale(factor, factor)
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
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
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
