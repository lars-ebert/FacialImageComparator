"""Read local video frames on the presentation timeline using PyAV and FFmpeg."""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime
from fractions import Fraction
from itertools import chain
import math
from pathlib import Path
import struct

import av
import cv2

from fic.imaging import (
    check_size, encode_png, orient_pixels, orientation_affine, render_pixels,
    technical_indicators, view_affine,
)


# No playlist, concatenation, network, camera or external-media demuxers.
_OPTIONS = {
    "format_whitelist": "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpeg,mpegts,mpegvideo,flv,asf,ogg,mxf",
    "protocol_whitelist": "file",
    "enable_drefs": "0",
    "use_absolute_path": "0",
}
_MAX_BYTES = 24_000_000
_MAX_CACHE_COUNT = 8
_CACHE: OrderedDict = OrderedDict()
_CACHE_BYTES = 0


def _version() -> dict:
    return {"pyav": av.__version__,
            "ffmpeg_libraries": {name: ".".join(map(str, ver)) for name, ver in av.library_versions.items()}}


def _timebase(value) -> list[int] | None:
    return [value.numerator, value.denominator] if value is not None else None


def _stream_metadata(stream, container) -> dict:
    duration = float(stream.duration * stream.time_base) if stream.duration is not None and stream.time_base else None
    if duration is None and container.duration is not None:
        duration = container.duration / av.time_base
    return {
        "stream_index": stream.index, "codec": stream.codec_context.name,
        "width": stream.width, "height": stream.height, "start_pts": stream.start_time,
        "time_base": _timebase(stream.time_base), "duration": duration, "duration_seconds": duration,
        "frame_count_declared": stream.frames or None,
        "nominal_frame_rate": _timebase(stream.average_rate),
    }


def probe(path: Path | str) -> dict:
    try:
        with Path(path).open("rb") as stream, av.open(stream, options=_OPTIONS) as container:
            streams = list(container.streams.video)
            if not streams:
                raise ValueError("In der Datei wurde keine Videospur gefunden.")
            video_streams = [_stream_metadata(video, container) for video in streams]
            for video in streams:
                check_size(video.width, video.height)
            recorded = container.metadata.get("creation_time")
            timestamp = None
            if recorded:
                try:
                    timestamp = datetime.fromisoformat(recorded).isoformat()
                except ValueError:
                    pass
            return {
                **video_streams[0], "streams": video_streams, "format": container.format.name,
                "decoder": _version(), "source_capture_time": timestamp, "source_capture_time_raw": recorded,
            }
    except av.FFmpegError as exc:
        raise ValueError("Das Videoformat wird nicht unterstützt oder die Datei konnte nicht geöffnet werden.") from exc


def _frame_position(frame, stream):
    if frame.pts is None:
        return None
    return frame.pts * (frame.time_base or stream.time_base)


def _select_frame(container, stream, seconds: float, direction: int, pts: int | None):
    stream.codec_context.thread_count = 2
    if not stream.time_base:
        raise ValueError("Die Videospur besitzt keine verwendbare Zeitbasis.")
    frames = enumerate(container.decode(stream))
    origin_kind = "stream_start"
    if stream.start_time is not None:
        start = stream.start_time * stream.time_base
    else:
        origin_kind = "first_decoded_pts"
        for index, first in frames:
            start = _frame_position(first, stream)
            if start is not None:
                frames = chain(((index, first),), frames)
                break
        else:
            raise ValueError("Die Videospur enthält keinen verwendbaren Präsentationszeitstempel.")
    origin_pts = math.floor(start / stream.time_base)
    target = pts * stream.time_base if pts is not None else start + Fraction(str(seconds))
    seek_pts = math.floor(target / stream.time_base)
    if direction == -1:
        seek_pts -= 1
    if seek_pts > origin_pts:
        try:
            container.seek(seek_pts, stream=stream, backward=True, any_frame=False)
        except av.FFmpegError as exc:
            raise ValueError("Die Videodatei unterstützt keinen Sprung zur gewählten Zeitposition.") from exc
        frames = enumerate(container.decode(stream))

    before = after = None
    for decode_index, frame in frames:
        position = _frame_position(frame, stream)
        if position is None:
            continue
        if position < target:
            before = decode_index, frame
        elif position > target:
            after = decode_index, frame
            break
        elif direction == -1:
            after = decode_index, frame
            break
        elif direction == 0:
            return (decode_index, frame), start, origin_kind
        else:
            before = decode_index, frame
    if direction == 0 and pts is not None:
        raise ValueError("Das Einzelbild mit dem gewählten Präsentationszeitstempel wurde nicht gefunden.")
    candidate = (after or before) if direction == 1 else (before or after)
    if candidate is None:
        raise ValueError("Kein Einzelbild mit einem Präsentationszeitstempel konnte dekodiert werden.")
    return candidate, start, origin_kind


def _video_orientation(frame, pixels):
    matrix = next((struct.unpack("=9i", bytes(side)[:36]) for side in frame.side_data
                   if side.type.name == "DISPLAYMATRIX" and len(bytes(side)) >= 36), None)
    reflected = matrix is not None and matrix[0] * matrix[4] - matrix[1] * matrix[3] < 0
    rotation = int(frame.rotation)
    orientation = {0: 1, 90: 8, -90: 6, 180: 3, -180: 3}.get(rotation)
    if reflected:
        # Preserve the raster and the complete matrix. A source reflection is
        # only applied by explicit analyst selection in the prepared view.
        affine = orientation_affine(1, frame.width, frame.height)
    elif orientation is not None:
        pixels = orient_pixels(pixels, orientation)
        affine = orientation_affine(orientation, frame.width, frame.height)
    else:
        adjustments = {"rotation": -rotation}
        pixels = render_pixels(pixels, adjustments)
        affine = view_affine(frame.width, frame.height, adjustments)
    return pixels, {
        "video_rotation_ccw": rotation, "source_to_base": list(affine),
        "display_matrix": list(matrix) if matrix else None,
        "source_reflection_metadata": reflected if matrix else None,
        "source_rotation_applied": not reflected,
    }


def _frame_png(frame, stream, decode_index: int, start: Fraction, origin_kind: str) -> tuple[bytes, dict]:
    check_size(frame.width, frame.height)
    source_bits = [component.bits for component in frame.format.components]
    if not source_bits or max(source_bits) > 16:
        raise ValueError("Die Video-Bittiefe kann ohne Reduktion nicht übernommen werden.")
    alpha = any(component.is_alpha for component in frame.format.components)
    high_depth = max(source_bits) > 8
    target_format = ("rgba64le" if alpha else "rgb48le") if high_depth else ("rgba" if alpha else "rgb24")
    known_range = {1: "MPEG", 2: "JPEG"}.get(frame.color_range)
    raster = frame.to_ndarray(format=target_format, src_color_range=known_range, dst_color_range="JPEG")
    raster = cv2.cvtColor(raster, cv2.COLOR_RGBA2BGRA if alpha else cv2.COLOR_RGB2BGR)
    raster, orientation = _video_orientation(frame, raster)
    position = _frame_position(frame, stream) - start
    metadata = {
        **orientation, "stream_index": stream.index, "codec": stream.codec_context.name,
        "pts": frame.pts, "dts": frame.dts, "time_base": _timebase(frame.time_base or stream.time_base),
        "stream_pts": int(_frame_position(frame, stream) / stream.time_base),
        "stream_time_base": _timebase(stream.time_base),
        "timeline_origin": origin_kind, "timeline_start": _timebase(start),
        "relative_time": _timebase(position), "seconds": float(position), "time_seconds": float(position),
        "duration_pts": frame.duration, "key_frame": frame.key_frame,
        "decode_index_since_seek": decode_index, "picture_type": int(frame.pict_type),
        "width": raster.shape[1], "height": raster.shape[0],
        "source_width": frame.width, "source_height": frame.height,
        "source_pixel_format": frame.format.name, "source_bits": source_bits,
        "source_colour_range": frame.color_range, "source_colour_space": frame.colorspace,
        "bit_depth": raster.dtype.itemsize * 8, "decoder": _version(),
        "colour_processing": f"FFmpeg/libswscale: {frame.format.name} → {target_format}, volle RGB-Tonwertspanne.",
    }
    metadata.update(technical_indicators(raster))
    return encode_png(raster), metadata


def decode(path: Path | str, seconds: float = 0, direction: int = 0,
           stream_index: int | None = None, pts: int | None = None,
           source_sha256: str | None = None) -> tuple[bytes, dict]:
    """Select at/before the position, or step from an exact stream PTS."""
    global _CACHE_BYTES
    if not math.isfinite(seconds) or seconds < 0 or direction not in (-1, 0, 1):
        raise ValueError("Die Videozeitposition ist ungültig.")
    path = Path(path).resolve(strict=True)
    stat = path.stat()
    key = (path, source_sha256, stat.st_size, stat.st_mtime_ns, seconds, direction, stream_index, pts)
    if key in _CACHE:
        _CACHE.move_to_end(key)
        pixels, meta = _CACHE[key]
        return pixels, dict(meta)
    try:
        with path.open("rb") as source, av.open(source, options=_OPTIONS) as container:
            stream = next((s for s in container.streams.video if stream_index in (None, s.index)), None)
            if stream is None:
                raise ValueError("Die gewählte Videospur fehlt.")
            check_size(stream.width, stream.height)
            (decode_index, frame), start, origin_kind = _select_frame(container, stream, seconds, direction, pts)
            pixels, meta = _frame_png(frame, stream, decode_index, start, origin_kind)
    except av.FFmpegError as exc:
        raise ValueError("Das gewählte Einzelbild konnte nicht dekodiert werden.") from exc
    if len(pixels) <= _MAX_BYTES:
        while _CACHE and (_CACHE_BYTES + len(pixels) > _MAX_BYTES or len(_CACHE) >= _MAX_CACHE_COUNT):
            _, (dropped, _) = _CACHE.popitem(last=False)
            _CACHE_BYTES -= len(dropped)
        _CACHE[key] = pixels, meta
        _CACHE_BYTES += len(pixels)
    return pixels, dict(meta)
