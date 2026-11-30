"""Bildbetrachter mit Bearbeitung in vollaufgelösten Basiskoordinaten."""

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QBrush, QPainter, QPen, QPixmap, QPolygonF, QTransform
from PySide6.QtWidgets import QGraphicsScene, QGraphicsView

from .ui_text import T


class ImageView(QGraphicsView):
    files_dropped = Signal(list)
    rectangle = Signal(list)
    polygon = Signal(list)
    selected = Signal(object)

    def __init__(self, *, accept_files=False, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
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

    def show_message(self, text):
        self.set_picture(None)
        self._message = text
        self.viewport().update()

    def set_picture(self, image, affine=None, dimensions=None, *, rectangles=(), points=(), mask=None, notes=()):
        self._image = image
        self._rectangles = tuple(rectangles)
        self.scene().clear()
        self._working = None
        self._start = None
        if image is None or image.isNull():
            self.scene().setSceneRect(QRectF())
            self.viewport().update()
            return
        self.scene().addPixmap(QPixmap.fromImage(image))
        self.scene().setSceneRect(0, 0, image.width(), image.height())
        a, b, c, d, e, f = affine or (1, 0, 0, 0, 1, 0)
        self._transform = QTransform(a, d, b, e, c, f)
        self._bounds = dimensions or (image.width(), image.height())
        if mask is not None and not mask.isNull():
            entry = self.scene().addPixmap(QPixmap.fromImage(mask))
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

    def _outline(self, xyxy, color):
        x0, y0, x1, y1 = xyxy
        polygon = QPolygonF([QPointF(x0, y0), QPointF(x1, y0), QPointF(x1, y1), QPointF(x0, y1)])
        pen = QPen(QColor(color), 2)
        pen.setCosmetic(True)
        item = self.scene().addPolygon(self._transform.map(polygon), pen)
        item.setZValue(4)
        return item

    def fit(self):
        self._fit = True
        if self._image is not None:
            self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)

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

    def edit(self, mode, rect=None):
        self._mode = mode
        self._points = []
        self._rect_original = rect
        self.viewport().setCursor(Qt.CursorShape.CrossCursor if mode else Qt.CursorShape.ArrowCursor)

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
        if self._rect_original is None:
            return
        x0, y0, x1, y1 = self._rect_original
        corners = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
        pointer = self.mapFromScene(self._transform.map(point))
        for index, (x, y) in enumerate(corners):
            screen = self.mapFromScene(self._transform.map(QPointF(x, y)))
            if (screen - pointer).manhattanLength() <= 12:
                self._rect_mode = "resize"
                self._start = QPointF(*corners[(index + 2) % 4])
                return
        if x0 <= point.x() <= x1 and y0 <= point.y() <= y1:
            self._rect_mode = "move"

    def _new_rect(self, point):
        if self._rect_mode == "move":
            x0, y0, x1, y1 = self._rect_original
            width, height = self._bounds
            dx = min(max(point.x() - self._start.x(), -x0), width - x1)
            dy = min(max(point.y() - self._start.y(), -y0), height - y1)
            return [x0 + dx, y0 + dy, x1 + dx, y1 + dy]
        return [min(self._start.x(), point.x()), min(self._start.y(), point.y()),
                max(self._start.x(), point.x()), max(self._start.y(), point.y())]

    def wheelEvent(self, event):
        if self._image is None:
            return
        factor = 1.18 if event.angleDelta().y() > 0 else 1 / 1.18
        scale = self.transform().m11() * factor
        if 0.015 <= scale <= 32:
            self._fit = False
            self.scale(factor, factor)
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton and self._image is not None:
            self._drag = event.position().toPoint()
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self._image is not None:
            point = self._base_position(event.position().toPoint())
            if self._mode == "polygon":
                self._points.append(point)
                self._update_polygon()
            elif self._mode == "rect":
                self._start = point
                self._enter_rect_edit(point)
            else:
                matching = [(item, (rect[2]-rect[0]) * (rect[3]-rect[1]))
                            for item, rect, _ in self._rectangles if rect is not None
                            and rect[0] <= point.x() <= rect[2] and rect[1] <= point.y() <= rect[3]]
                if matching:
                    self.selected.emit(min(matching, key=lambda entry: entry[1])[0])
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        pos = event.position().toPoint()
        if self._drag is not None:
            delta = pos - self._drag
            self._drag = pos
            self._fit = False
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
        elif self._start is not None and self._mode == "rect":
            self._clear_working()
            self._working = self._outline(self._new_rect(self._base_position(pos)), "#76d9ff")
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton and self._drag is not None:
            self._drag = None
            self.viewport().setCursor(Qt.CursorShape.CrossCursor if self._mode else Qt.CursorShape.ArrowCursor)
        elif event.button() == Qt.MouseButton.LeftButton and self._mode == "rect" and self._start is not None:
            rect = self._new_rect(self._base_position(event.position().toPoint()))
            self._clear_working()
            self._start = None
            self.edit(None)
            self.rectangle.emit(rect)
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
        if event.key() == Qt.Key.Key_Escape and self._mode:
            self._clear_working()
            self._start = None
            self.edit(None)
            return
        super().keyPressEvent(event)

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
