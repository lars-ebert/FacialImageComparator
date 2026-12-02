"""Direkte Projektion des Basisrasters und verlustfreie Ausschnittdateien."""

from dataclasses import dataclass, field
from math import ceil, floor, sqrt
from struct import pack
from zlib import compressobj, crc32

import cv2
import numpy as np

from .imaging import MAX_PIXELS, _geometry, _options, _tone_pixels, bounded_rect


@dataclass(eq=False)
class Projection:
    pixels: np.ndarray
    affine: tuple
    size: tuple
    origin: tuple = (0, 0)
    planes: tuple = ()
    crop: tuple | None = None
    _reduction: tuple | None = field(default=None, init=False, repr=False)

    def source_matrix(self):
        matrix = np.asarray(self.affine, dtype=np.float64).reshape(2, 3).copy()
        matrix[:, 2] += matrix[:, :2] @ self.origin
        return matrix

    def reduced(self, factor):
        height, width = self.pixels.shape[:2]
        size = (max(1, ceil(width / factor)), max(1, ceil(height / factor)))
        if not self._reduction or self._reduction[0] != size:
            if self.pixels.ndim == 3 and self.pixels.shape[2] == 4:
                reduced = _area_resize(self.pixels, size)
            else:
                reduced = cv2.resize(self.pixels, size, interpolation=cv2.INTER_AREA)
            self._reduction = (size, reduced)
        return self._reduction[1], (width / size[0], height / size[1])


def prepare_projection(pixels, adjustments, rect=None):
    options = _options(adjustments)
    height, width = pixels.shape[:2]
    matrix, size = _geometry(width, height, options, rect)
    planes = ()
    crop = None
    if rect is None:
        x0, y0, x1, y1 = 0, 0, width, height
    elif np.shape(rect) == (4, 2):
        points = np.asarray(rect)
        x0, y0, x1, y1 = bounded_rect([*points.min(axis=0), *points.max(axis=0)], width, height)
        points = points - [x0, y0]
        crop = tuple(map(tuple, points))
        mid = points.mean(axis=0)
        limits = []
        for point, nxt in zip(points, np.roll(points, -1, axis=0)):
            dx, dy = nxt - point
            normal = np.array([-dy, dx])
            if (mid - point) @ normal < 0:
                normal = -normal
            limits.append((normal, float(point @ normal)))
        planes = tuple(limits)
    else:
        x0, y0, x1, y1 = bounded_rect(rect, width, height)
    raster = _tone_pixels(pixels[y0:y1, x0:x1], options)
    return Projection(raster, tuple(matrix.flat), size, (x0, y0), planes, crop)


def region_adjustments(record, original=False):
    adjusted = {} if original else dict(record.get("adjustments", {}))
    if not original and record.get("quad"):
        adjusted["rotation"] = (adjusted.get("rotation", 0) - record.get("quad_rotation", 0) + 180) % 360 - 180
        adjusted["mirror"] = adjusted.get("mirror", False) != record.get("quad_mirror", False)
    return adjusted


def _grid(inverse, x, y):
    return (inverse[0, 0] * x + inverse[0, 1] * y + inverse[0, 2],
            inverse[1, 0] * x + inverse[1, 1] * y + inverse[1, 2])


def _inside_planes(x, y, planes):
    within = np.ones(np.broadcast_shapes(x.shape, y.shape), dtype=bool)
    for normal, limit in planes:
        within &= x * normal[0] + y * normal[1] >= limit - 1e-10
    return within


def _values(pixels, ix, iy):
    height, width = pixels.shape[:2]
    valid = (ix >= 0) & (iy >= 0) & (ix < width) & (iy < height)
    values = pixels[np.clip(iy, 0, height - 1), np.clip(ix, 0, width - 1)].copy()
    values[~valid] = 0
    return values


def _nearest(pixels, inverse, left, top, width, height, planes=()):
    x, y = _grid(inverse, np.arange(left, left + width)[None, :] + 0.5,
                 np.arange(top, top + height)[:, None] + 0.5)
    values = _values(pixels, np.floor(x).astype(np.int32), np.floor(y).astype(np.int32))
    if planes:
        values[~_inside_planes(x, y, planes)] = 0
    return values


def _clip(polygons, counts, normal, bound):
    """Sutherland-Hodgman clipping for a batch of convex polygons."""
    slots = np.arange(polygons.shape[1])[None, :]
    rows = np.arange(len(polygons))[:, None]
    active = slots < counts[:, None]
    previous = polygons[rows, np.where(slots == 0, np.maximum(counts[:, None] - 1, 0), slots - 1)]
    before = previous @ normal - bound
    after = polygons @ normal - bound
    inside = active & (after >= 0)
    crossing = active & ((before >= 0) != (after >= 0))
    additions = crossing.astype(np.int8) + inside
    index = np.cumsum(additions, axis=1) - additions
    result = np.empty_like(polygons)
    r, c = np.where(crossing)
    weights = before[r, c] / (before[r, c] - after[r, c])
    result[r, index[r, c]] = previous[r, c] + weights[:, None] * (polygons[r, c] - previous[r, c])
    r, c = np.where(inside)
    result[r, index[r, c] + crossing[r, c]] = polygons[r, c]
    new_counts = additions.sum(axis=1)
    result[slots >= new_counts[:, None]] = 0
    return result, new_counts


def _area(polygons, counts):
    slots = np.arange(polygons.shape[1])[None, :]
    after = polygons[np.arange(len(polygons))[:, None], np.where(slots + 1 < counts[:, None], slots + 1, 0)]
    cross = polygons[:, :, 0] * after[:, :, 1] - polygons[:, :, 1] * after[:, :, 0]
    return np.abs(np.where(slots < counts[:, None], cross, 0).sum(axis=1)) / 2


def _coverage(polygons, counts, x_limit, y_limit):
    # Green's theorem gives the area below both limits from the signed line
    # integral of min(x - x_limit, 0) dy along the portions below y_limit.
    slots = np.arange(polygons.shape[1])[None, :]
    end = polygons[np.arange(len(polygons))[:, None], np.where(slots + 1 < counts[:, None], slots + 1, 0)]
    delta = end - polygons
    low = np.zeros(delta.shape[:2])
    high = np.ones(delta.shape[:2])
    for axis, limit in ((0, x_limit), (1, y_limit)):
        origin, step = polygons[..., axis], delta[..., axis]
        t = np.divide(limit - origin, step, out=np.ones_like(step), where=step != 0)
        low = np.where(step < 0, np.maximum(low, t), low)
        high = np.where(step > 0, np.minimum(high, t), high)
        high = np.where((step == 0) & (origin > limit), 0, high)
    width = np.maximum(high - low, 0)
    integral = delta[..., 1] * width * (polygons[..., 0] - x_limit + delta[..., 0] * (high + low) / 2)
    return np.abs(np.where(slots < counts[:, None], integral, 0).sum(axis=1))


def _channel_area(values, weights):
    weighted = values.astype(np.float64)
    if values.ndim == 2 and values.shape[1] == 4:
        weighted[:, :3] *= weighted[:, 3:4]
    return weighted * (weights[:, None] if values.ndim == 2 else weights)


def _restore_alpha(values):
    colour, alpha = values[..., :3], values[..., 3:4]
    np.divide(colour, alpha, out=colour, where=alpha > 0)
    return values


def _area_resize(raster, size):
    if raster.ndim == 3 and raster.shape[2] == 4:
        values = raster.astype(np.float32)
        values[..., :3] *= values[..., 3:4]
        averaged = _restore_alpha(cv2.resize(values, size, interpolation=cv2.INTER_AREA))
        return np.clip(np.rint(averaged), 0, np.iinfo(raster.dtype).max).astype(raster.dtype)
    return cv2.resize(raster, size, interpolation=cv2.INTER_AREA)


def _exact_tile(pixels, inverse, left, top, width, height, planes):
    half_x, half_y = inverse[:, 0] / 2, inverse[:, 1] / 2
    corners = np.array([-half_x - half_y, half_x - half_y, half_x + half_y, -half_x + half_y])
    x, y = _grid(inverse, np.arange(left, left + width)[None, :] + 0.5, np.arange(top, top + height)[:, None] + 0.5)
    lo_x = np.floor(x + corners[:, 0].min() + 1e-10).astype(np.int32)
    lo_y = np.floor(y + corners[:, 1].min() + 1e-10).astype(np.int32)
    mixed = (lo_x != np.floor(x + corners[:, 0].max() - 1e-10)) | (lo_y != np.floor(y + corners[:, 1].max() - 1e-10))
    if planes:
        inside = _inside_planes(x, y, planes)
        for normal, limit in planes:
            centre = normal[0] * x + normal[1] * y - limit
            radius = np.abs(corners @ normal).max()
            mixed |= np.abs(centre) < radius + 1e-10
    values = _values(pixels, lo_x, lo_y)
    if planes:
        values[~inside] = 0
    if not mixed.any():
        return values
    ix, iy = lo_x[mixed], lo_y[mixed]
    cells = np.column_stack((ix, iy))
    centres = np.column_stack((x[mixed], y[mixed])) - cells
    polygon = np.zeros((len(cells), 8 if planes else 4, 2))
    polygon[:, :4] = centres[:, None, :] + corners
    counts = np.full(len(cells), 4)
    for normal, limit in planes:
        polygon, counts = _clip(polygon, counts, normal, (limit - cells @ normal)[:, None])
    total = np.zeros_like(values[mixed], dtype=np.float64)
    footprint = abs(np.linalg.det(inverse[:, :2]))
    left_top = _coverage(polygon, counts, 1, 1)
    left_area = _coverage(polygon, counts, 1, 3)
    top_area = _coverage(polygon, counts, 3, 1)
    whole = _area(polygon, counts) if planes else footprint
    for dx, dy, area in ((0, 0, left_top), (0, 1, left_area - left_top),
                         (1, 0, top_area - left_top), (1, 1, whole - left_area - top_area + left_top)):
        weight = np.clip(area / footprint, 0, 1)
        total += _channel_area(_values(pixels, ix + dx, iy + dy), weight)
    if pixels.ndim == 3 and pixels.shape[2] == 4:
        _restore_alpha(total)
    values[mixed] = np.clip(np.rint(total), 0, np.iinfo(pixels.dtype).max).astype(pixels.dtype)
    return values


def project(projection, matrix, size):
    """Project to physical output pixels, without ever rotating an intermediate image."""
    width, height = size
    source = projection.pixels
    planes = projection.planes
    inverse = cv2.invertAffineTransform(matrix)
    span = np.abs(inverse[:, :2]).sum(axis=1).max()
    nearest_exact = span <= 1 + 1e-10
    # Minification first averages axis-aligned original raster footprints. The
    # remaining rotation and device-position mapping still happen in one pass.
    reduction = max(1, ceil(span / 4))
    if reduction > 1 and not planes:
        source, ratio = projection.reduced(reduction)
        inverse = inverse / np.array(ratio)[:, None]
    factor = min(12, max(4, ceil(span))) if planes else 4
    output = np.empty((height, width, *source.shape[2:]), dtype=source.dtype)
    for top in range(0, height, 64):
        rows = min(64, height - top)
        for left in range(0, width, 256):
            columns = min(256, width - left)
            if nearest_exact:
                tile = _exact_tile(source, inverse, left, top, columns, rows, planes)
            else:
                fine = inverse.copy()
                fine[:, :2] /= factor
                if planes or max(source.shape[:2]) >= 32767:
                    samples = _nearest(source, fine, left * factor, top * factor, columns * factor, rows * factor, planes)
                else:
                    fine[:, 2] += fine[:, :2] @ [left * factor + .5, top * factor + .5] - .5
                    samples = cv2.warpAffine(source, fine, (columns * factor, rows * factor),
                                             flags=cv2.INTER_NEAREST | cv2.WARP_INVERSE_MAP)
                tile = _area_resize(samples, (columns, rows))
            output[top:top + rows, left:left + columns] = tile
    return output


def crop_scale(projection):
    """Fourfold for typical crops, at least twofold for large source rectangles."""
    return max(2, min(4, floor(sqrt(2 * MAX_PIXELS / (projection.size[0] * projection.size[1])))))


def write_crop_png(path, projection, factor):
    """Write a scaled, nearest-neighbour PNG in stripes at native channel depth."""
    source = projection.pixels
    width, height = (value * factor for value in projection.size)
    inverse = cv2.invertAffineTransform(projection.source_matrix() * factor)
    colour_type = 0 if source.ndim == 2 else (6 if source.shape[2] == 4 else 2)
    depth = 8 * source.dtype.itemsize

    def chunk(output, kind, data):
        output.write(pack(">I", len(data)))
        output.write(kind + data)
        output.write(pack(">I", crc32(kind + data)))

    compressor = compressobj(level=3)
    strip_height = max(1, min(128, 1_000_000 // width))
    with path.open("wb") as output:
        output.write(b"\x89PNG\r\n\x1a\n")
        chunk(output, b"IHDR", pack(">2I5B", width, height, depth, colour_type, 0, 0, 0))
        for y in range(0, height, strip_height):
            rows = _nearest(source, inverse, 0, y, width, min(strip_height, height - y), projection.planes)
            if colour_type:
                rows = rows[..., [2, 1, 0, 3] if colour_type == 6 else [2, 1, 0]]
            raw = np.ascontiguousarray(rows, dtype=">u2" if depth == 16 else np.uint8).view(np.uint8).reshape(len(rows), -1)
            payload = np.empty((len(rows), raw.shape[1] + 1), dtype=np.uint8)
            payload[:, 0] = 0
            payload[:, 1:] = raw
            if block := compressor.compress(payload):
                chunk(output, b"IDAT", block)
        chunk(output, b"IDAT", compressor.flush())
        chunk(output, b"IEND", b"")
