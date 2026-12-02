"""Vorbereitungsablauf, Bildfassungen und Zuordnung nativer Aufträge."""

import io
import json
import mimetypes
from collections import OrderedDict
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

import numpy as np
from PIL import Image
from PySide6.QtCore import QSignalBlocker
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QInputDialog

from . import imaging, inference, video
from .alignment import eye_angle, model_points
from .projection import crop_scale, prepare_projection, region_adjustments, write_crop_png
from .store import json_bytes, new_id, sha256_file, write_asset
from .terms import format_number, label
from .ui_text import T

ROLES = ("trace", "reference")
STILLS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp"}
RASTER_LIMIT = 48 * 1024 * 1024
_RASTERS = OrderedDict()
_RASTER_LOCK = Lock()

def verify_source(source, expected_sha256):
    entry = source.stat()
    _verify_version(source, expected_sha256, entry.st_size, entry.st_mtime_ns)


@lru_cache(maxsize=32)
def _verify_version(source, expected_sha256, _size, _modified):
    if sha256_file(source) != expected_sha256:
        raise ValueError(T["source_changed"])


def decode_still(source, expected_sha256):
    verify_source(source, expected_sha256)
    return imaging.decode_image(source)


def probe_video(source, expected_sha256):
    verify_source(source, expected_sha256)
    return video.probe(source)


def decode_video(source, seconds, direction, stream, pts, expected_sha256):
    verify_source(source, expected_sha256)
    return video.decode(source, seconds, direction, stream, pts, expected_sha256)


def read_preview(source):
    if isinstance(source, bytes):
        return imaging.read_pixels(source)
    entry = source.stat()
    key = source, entry.st_size, entry.st_mtime_ns
    with _RASTER_LOCK:
        if key in _RASTERS:
            _RASTERS.move_to_end(key)
            return _RASTERS[key]
    pixels = imaging.read_pixels(source)
    with _RASTER_LOCK:
        if pixels.nbytes <= RASTER_LIMIT:
            _RASTERS[key] = pixels
            while sum(raster.nbytes for raster in _RASTERS.values()) > RASTER_LIMIT:
                _RASTERS.popitem(last=False)
    return pixels


def store_original(root, source, role, material_id):
    source = Path(source)
    suffix = source.suffix.lower()
    mime = mimetypes.guess_type(source.name)[0] or "application/octet-stream"
    mime = {".mkv": "video/x-matroska", ".mov": "video/quicktime"}.get(suffix, mime)
    kind = "image" if suffix in STILLS else "video"
    name = "originaldatei" + (suffix if suffix[1:].isalnum() and len(suffix) <= 12 else "")
    asset = write_asset(root, f"originale/{material_id}/{name}", source, mime, original_name=source.name)
    material = {"id": material_id, "role": role, "name": source.name, "kind": kind, "asset_id": asset["id"]}
    return asset, material


def frame_asset(root, role, frame_id, data, **metadata):
    return write_asset(root, f"bilder/{'spurenmaterial' if role == 'trace' else 'referenzmaterial'}/{frame_id}.png",
                       data, "image/png", **metadata)


def written_frame(root, role, frame_id, data, material, metadata):
    return frame_asset(root, role, frame_id, data, parent_asset_id=material["asset_id"],
                       parent_revision=material["revision"], parameters=metadata,
                       component="fic.video" if material["kind"] == "video" else "fic.imaging"), thumbnail(data)


def thumbnail(source):
    if isinstance(source, Path):
        image = QImage(str(source))
    else:
        image = QImage.fromData(source)
    return image.scaled(54, 38, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation)


def write_json_asset(root, path, value, **metadata):
    return write_asset(root, path, json_bytes(value), "application/json", **metadata)


def render_scene(source, adjustments, mask, landmarks):
    picture = prepare_projection(read_preview(source), adjustments)
    overlay = None
    if mask:
        with Image.open(mask) as image:
            pixels = np.asarray(image.convert("L"))
            palette = np.array([
                (0, 0, 0, 0), (67, 169, 235, 75), (81, 209, 180, 125),
                (240, 177, 75, 125), (210, 115, 230, 145),
            ], dtype=np.uint8)
            values = pixels.astype(np.uint16) % (len(palette) - 1) + 1
            values[pixels == 0] = 0
            target = io.BytesIO()
            Image.fromarray(palette[values]).save(target, format="PNG")
            overlay = QImage.fromData(target.getvalue())
    points = []
    if landmarks:
        value = json.loads(landmarks.read_text(encoding="utf-8"))
        points = value["points"]
    return picture, overlay, points


def render_crop_picture(source, adjustments, geometry):
    return prepare_projection(read_preview(source), adjustments, geometry)


def load_region_picture(source, region, original, fallback):
    geometry = region.get("quad") or region.get("rect")
    if source and geometry and source.is_file():
        return render_crop_picture(source, region_adjustments(region, original), geometry)
    return QImage.fromData(fallback.read_bytes()) if fallback else None


def crop_asset(root, relative, projection, geometry, adjustments, **parent):
    factor = crop_scale(projection)
    parameters = {"geometry": geometry, "adjustments": adjustments, "sampling_factor": factor,
                  "interpolation": "nearest", "logical_size": list(projection.size),
                  "base_to_png": [float(value * factor) for value in projection.affine],
                  "width": projection.size[0] * factor, "height": projection.size[1] * factor}
    with TemporaryDirectory(prefix="fic-ausschnitt-") as folder:
        staging = Path(folder) / "ausschnitt.png"
        write_crop_png(staging, projection, factor)
        return write_asset(root, relative, staging, "image/png", **parent, parameters=parameters)


def derive_region(root, source, record, role, *, mask=None, shape=None):
    result = dict(record)
    records = []
    prefix = f"vorbereitung/{role}/{record['id']}"
    rect = record.get("quad") or record.get("rect")
    parent = {"parent_asset_id": record.get("source_asset_id"), "parent_revision": record.get("source_revision"),
              "component": "fic.imaging", "region_version_id": record["id"]}
    adjusted = region_adjustments(record)
    if rect is not None and not record.get("deleted"):
        pixels = read_preview(source)
        raw = prepare_projection(pixels, {}, rect)
        crop = crop_asset(root, prefix + "_ausschnitt.png", raw, rect, {}, **parent)
        records.append(("assets", crop))
        result["crop_asset_id"] = crop["id"]
        result["display_asset_id"] = crop["id"]
        edited = raw
        if any(
            adjusted.get(key, default) != default
            for key, default in imaging.DEFAULT_ADJUSTMENTS.items()
        ):
            edited = prepare_projection(pixels, adjusted, rect)
            asset = crop_asset(root, prefix + "_bearbeitet.png", edited, rect, adjusted, **parent)
            records.append(("assets", asset))
            result["display_asset_id"] = asset["id"]
        result["crop_transform"] = list(raw.affine)
        result["display_transform"] = list(edited.affine)
        result["transform_sha256"] = sha256(json_bytes({
            "crop_transform": result["crop_transform"], "display_transform": result["display_transform"],
        })).hexdigest()
    else:
        result["crop_asset_id"] = result["display_asset_id"] = None
    if mask is not None:
        data = imaging.polygon_mask(*shape, mask)
        asset = write_asset(root, prefix + "_maske.png", data, "image/png", **parent, parameters={"polygon": mask})
        records.append(("assets", asset))
        result["mask_asset_id"] = asset["id"]
        result["mask_polygon"] = mask
    records.append(("regions", result))
    return records


def render_frame_version(root, source, role, frame, adjustments):
    identifier = new_id()
    path = f"vorbereitung/{role}/{identifier}_bearbeitet.png"
    derived = write_asset(root, path, imaging.render_png(source, adjustments), "image/png",
                          parent_asset_id=frame["asset_id"], parent_revision=frame["revision"],
                          parameters=adjustments, component="fic.imaging")
    return derived, list(imaging.view_affine(frame["width"], frame["height"], adjustments))


def store_view_update(root, source, role, frame, regions, adjustments):
    asset, transform = render_frame_version(root, source, role, frame, adjustments)
    records = [("assets", asset), ("frames", {**frame, "view": adjustments, "view_asset_id": asset["id"],
        "view_transform": transform, "view_transform_sha256": sha256(json_bytes(transform)).hexdigest()})]
    for region in regions:
        revision = {**region, "id": new_id(), "previous_id": region["id"], "adjustments": adjustments}
        records.extend(derive_region(root, source, revision, role))
    return records


def store_analysis(root, source, face, result, frame, role, catalog):
    top = f"vorbereitung/{role}/{face['id']}_{new_id()}"
    provenance = {"parent_asset_id": frame["asset_id"], "parent_revision": frame.get("revision"),
                  "component": "fic.inference", "parameters": {"selected_face": face["rect"]}}
    clean = {key: value for key, value in result.items() if key not in {"mask", "mask_model_output", "original_mask"}}
    records = []
    if result.get("mask_model_output"):
        original_mask = write_asset(root, top + "_maske_modellraster.png", result["mask_model_output"], "image/png")
        records.append(("assets", original_mask))
        clean["mask_model_output_asset_id"] = original_mask["id"]
    raw = write_json_asset(root, top + "_modellausgabe.json", clean, **provenance)
    records.append(("assets", raw))
    points = result.get("landmarks")
    alignment = face.get("alignment") if (face.get("alignment") or {}).get("method") == "manual" else model_points(
        points, face.get("points"), frame["width"], frame["height"])
    rotation = eye_angle(alignment or {})
    view = frame.get("view") or ({"rotation": round(rotation)} if rotation is not None else {})
    point_id = None
    if points:
        point_data = write_json_asset(root, top + "_orientierungspunkte.json", {"points": points}, **provenance)
        records.append(("assets", point_data))
        point_id = point_data["id"]
    mask_id = None
    if result.get("mask"):
        parameters = {**provenance["parameters"], **result.get("mask_postprocessing", {})}
        mask_data = write_asset(root, top + "_modellmaske.png", result["mask"], "image/png",
                                **{**provenance, "parameters": parameters})
        records.append(("assets", mask_data))
        mask_id = mask_data["id"]
    original_mask_id = mask_id
    if result.get("original_mask"):
        original = write_asset(root, top + "_modellmaske_original.png", result["original_mask"], "image/png", **provenance)
        records.append(("assets", original))
        original_mask_id = original["id"]
    region_ids = {item["id"]: item for item in catalog["regions"]}
    proposals = []
    face_mask = None
    for proposal in result.get("regions", []):
        if proposal["region_id"] not in region_ids:
            continue
        region_id = new_id()
        region_mask_id = mask_id
        ear_class = inference.EAR_CLASSES.get(proposal["region_id"])
        if ear_class is not None and mask_id:
            if face_mask is None:
                face_mask = imaging.read_pixels(result["mask"])
            ear_mask = face_mask.copy()
            ear_mask[ear_mask != ear_class] = 0
            ear_mask_asset = write_asset(
                root, f"vorbereitung/{role}/{region_id}_maske.png", imaging.encode_png(ear_mask), "image/png",
                parent_asset_id=mask_id, component="fic.inference", region_version_id=region_id,
                parameters={"ear_class": ear_class})
            records.append(("assets", ear_mask_asset))
            region_mask_id = ear_mask_asset["id"]
        region = {
            "id": region_id, "logical_id": region_id, "frame_id": frame["id"], "face_id": face["id"],
            "region_id": proposal["region_id"], "rect": proposal["rect"],
            "method": {"face_rectangle": "automatic", "landmark_bounds": "landmarks",
                       "mask_bounds": "segmentation"}.get(proposal["method"], proposal["method"]),
            "determination": "automatic",
            "adjustments": view, "side_assignment": proposal.get("side_assignment", "unknown"),
            "mask_asset_id": region_mask_id, "original_mask_asset_id": original_mask_id, "landmarks_asset_id": point_id,
            "model_output_asset_id": raw["id"], "annotations": [],
            "source_asset_id": frame["asset_id"], "source_revision": frame.get("revision"),
        }
        proposed = derive_region(root, source, region, role)
        records.extend(proposed)
        proposals.append(proposed[-1][1])
    update = dict(face, model_output_asset_id=raw["id"], mask_asset_id=mask_id, original_mask_asset_id=original_mask_id,
                  landmarks_asset_id=point_id,
                  processing="failed" if result.get("errors") else "complete", model_errors=result.get("errors", []),
                  alignment=alignment, model_error_codes=result.get("error_codes", {}))
    return records, proposals, update


def region_items(data, frame_id, region_id, face_id=None):
    values = [item for item in data["regions"].values()
              if item["frame_id"] == frame_id and item["region_id"] == region_id and item.get("face_id") == face_id]
    return sorted(values, key=lambda row: row.get("revision", 0), reverse=True)


def active_region(data, frame_id, region_id, face_id=None):
    regions = region_items(data, frame_id, region_id, face_id)
    definitive = next((entry for entry in regions if not entry.get("proposal_only")
                       and entry.get("determination") in {"manual", "confirmed"}), None)
    active = definitive or next((row for row in regions if not row.get("proposal_only")), None)
    return None if not active or active.get("deleted") else active


def region_identity(data, region):
    if region.get("logical_id"):
        return region["logical_id"]
    while region.get("previous_id") and region["previous_id"] in data["regions"]:
        region = data["regions"][region["previous_id"]]
    return region.get("logical_id", region["id"])


class Preparation:
    def select_files(self, role):
        if self.require_case():
            paths = self.dialog_paths("add", "all_media", multiple=True)
            if paths:
                self.add_files(role, paths)

    def add_files(self, role, paths):
        if not self.require_case():
            return
        awaiting = self.panes[role].import_waiting
        if len(paths) + len(awaiting) > 128:
            self.message(T["import_batch_limit"])
            return
        awaiting.extend(paths)
        self.import_next(role)

    def import_next(self, role):
        pane = self.panes[role]
        if pane.importing or not pane.import_waiting:
            return
        pane.importing = True
        source = pane.import_waiting.popleft()
        material_id = new_id()
        self.run_job(store_original, (self.case.root, Path(source), role, material_id),
                     done=self.original_ready, failure=lambda error: self.import_failed(role, error))

    def import_failed(self, role, error):
        self.handle_error(error, self.panes[role])
        self.import_done(role)

    def import_done(self, role):
        self.panes[role].importing = False
        self.import_next(role)

    def original_ready(self, outcome):
        asset, material = outcome
        self.case.batch([("assets", asset), ("materials", material)], action="import_original")
        self.refresh_sources(select={material["role"]: material["id"]})
        path = self.path(material["asset_id"])
        if material["kind"] == "image":
            self.run_job(decode_still, (path, asset["sha256"]), native=True,
                         done=lambda decoded: self.store_frame(material, decoded, imported=True),
                         failure=lambda error: self.import_failed(material["role"], error))
        else:
            self.run_job(probe_video, (path, asset["sha256"]), native=True,
                         done=lambda meta: self.video_probed(material, meta),
                         failure=lambda error: self.import_failed(material["role"], error))

    def video_probed(self, material, metadata):
        latest = dict(self.case.data["materials"][material["id"]], metadata=metadata)
        self.case.put("materials", latest, "video_probe")
        pane = self.panes[material["role"]]
        if pane.material_id == material["id"]:
            pane.set_timeline(0, metadata.get("duration", metadata.get("duration_seconds")))
            self.seek_video(pane, seconds=0)
        self.import_done(material["role"])

    def refresh_sources(self, select=None, *, force=False):
        if not self.case:
            return
        data = self.case.data
        chosen = data["settings"].get("selected_frames", {})
        for role, pane in self.panes.items():
            old = pane.material_id
            materials = [row for row in data["materials"].values() if row["role"] == role]
            desired = (select or {}).get(role) or old
            selected_frame = data["frames"].get(chosen.get(role))
            if force and selected_frame:
                desired = selected_frame["material_id"]
            desired = desired if any(item["id"] == desired for item in materials) else (materials[0]["id"] if materials else None)
            with QSignalBlocker(pane.source):
                pane.source.clear()
                pane.source.addItem(T["choose_material"], None)
                for material in materials:
                    frame = next((row for row in data["frames"].values() if row["material_id"] == material["id"]), None)
                    icon = pane.thumbnails.get(frame["id"]) if frame else None
                    pane.source.addItem(icon or QIcon(), material["name"], material["id"])
                pane.source.setCurrentIndex(pane.source.findData(desired))
            if force or old != desired:
                self.change_material(pane, desired, restore=force)
            else:
                self.refresh_frames(pane)

    def refresh_frames(self, pane, desired=None):
        frames = [row for row in self.case.data["frames"].values() if row["material_id"] == pane.material_id]
        target = desired or pane.frame_id
        with QSignalBlocker(pane.frames):
            pane.frames.clear()
            pane.frames.addItem(T["choose_frame"], None)
            for frame in frames:
                icon = pane.thumbnails.get(frame["id"])
                pane.frames.addItem(icon or QIcon(), self.frame_position(frame), frame["id"])
            pane.frames.setCurrentIndex(max(0, pane.frames.findData(target)))
        return frames

    def change_material(self, pane, material_id, *, restore=False, frame_id=None):
        if not self.case:
            return
        pane.material_id = material_id
        pane.preview = None
        pane.stop_video()
        pane.seek_serial += 1
        material = self.case.data["materials"].get(material_id)
        is_video = bool(material and material["kind"] == "video")
        pane.video_panel.setVisible(is_video)
        frames = self.refresh_frames(pane)
        settings = self.case.data["settings"]
        desired = frame_id or settings.get("selected_frames", {}).get(pane.role)
        frame = next((item for item in frames if item["id"] == desired), frames[-1] if frames else None)
        self.change_frame(pane, frame["id"] if frame else None, restore=restore)
        if is_video:
            meta = material.get("metadata", {})
            pane.set_timeline(0, meta.get("duration", meta.get("duration_seconds", 0)))
            if not restore and not frame and meta and self.path(material["asset_id"]):
                self.seek_video(pane, seconds=0)

    def change_frame(self, pane, frame_id, *, restore=False):
        if not self.case:
            return
        if not restore and not self.flush_pending():
            return
        pane.native_token += 1
        pane.seek_serial += 1
        pane.paint_serial += 1
        pane.localizing = pane.analysing = None
        pane.region_tokens.clear()
        pane.view_timer.stop()
        pane.frame_id = frame_id
        pane.preview = None
        pane.notification = None
        pane.viewer.edit(None)
        frame = self.case.data["frames"].get(frame_id, {})
        pane.metadata = frame.get("metadata", {})
        pane.reset_adjustments(frame.get("view", {}))
        settings = self.case.data["settings"]
        pane.face_id = settings.get("selected_faces", {}).get(frame_id)
        selected = settings.get("selected_frames", {}).get(pane.role)
        if selected != frame_id and not restore:
            from copy import deepcopy
            new_settings = deepcopy(settings)
            new_settings.setdefault("selected_frames", {})[pane.role] = frame_id
            self.case.batch([], action="change_selected_frame", fields={"settings": new_settings},
                            invalidate={"frame_id": selected, "role": pane.role} if selected else None)
        self.refresh_frames(pane, frame_id)
        self.prepare_region_changed(pane)
        if frame and frame.get("localization") in {None, "pending", "running", "cancelled"} and not pane.face_id and not restore:
            self.locate_frame(pane, frame_id)
        if frame and frame_id not in pane.thumbnails:
            path = self.path(frame["asset_id"])
            if path:
                self.run_job(thumbnail, (path,), key=("thumb", pane.role),
                             done=lambda image: self.set_thumbnail(pane, frame, image))
        self.refresh_findings()

    def prepare_region_changed(self, pane):
        if not self.case:
            return
        region_id = pane.region.currentData()
        regions = region_items(self.case.data, pane.frame_id, region_id, pane.face_id)
        region = active_region(self.case.data, pane.frame_id, region_id, pane.face_id)
        with QSignalBlocker(pane.versions):
            pane.versions.clear()
            pane.versions.addItem(T["unchanged"], None)
            for item in regions:
                pane.versions.addItem(self.short_version(item), item["id"])
            pane.versions.setCurrentIndex(max(0, pane.versions.findData(region["id"] if region else None)))
        self.refresh_tree()
        self.update_edit_geometry(pane)
        self.render_material(pane)

    def frame_position(self, frame):
        meta = frame.get("metadata", {})
        seconds = meta.get("seconds", meta.get("position_seconds"))
        if seconds is not None:
            return T["duration"].format(seconds=format_number(float(seconds)))
        return T["time_unknown"] if meta.get("pts") is not None else T["no_position"]

    def frame_title(self, frame, data=None):
        data = data or self.case.data
        material = data["materials"].get(frame["material_id"], {})
        return T["source_info"].format(source=material.get("name", "–"), position=self.frame_position(frame))

    def short_version(self, region):
        return f"{T['region_version']} {region.get('revision', '')} · {label('method', region.get('method'))}"

    def set_thumbnail(self, pane, frame, image):
        icon = QIcon(QPixmap.fromImage(image))
        pane.thumbnails[frame["id"]] = icon
        while len(pane.thumbnails) > 128:
            pane.thumbnails.pop(next(iter(pane.thumbnails)))
        frame_index = pane.frames.findData(frame["id"])
        material_index = pane.source.findData(frame["material_id"])
        if frame_index >= 0:
            pane.frames.setItemIcon(frame_index, icon)
        if material_index >= 0:
            pane.source.setItemIcon(material_index, icon)

    def store_frame(self, material, decoded, *, carry=True, imported=False):
        data, metadata = decoded
        frame_id = new_id()
        role = material["role"]

        def ready(outcome):
            asset, image = outcome
            frame = {"id": frame_id, "material_id": material["id"], "asset_id": asset["id"],
                     "width": metadata["width"], "height": metadata["height"], "metadata": metadata}
            self.case.batch([("assets", asset), ("frames", frame)], action="save_frame")
            pane = self.panes[role]
            if pane.material_id == material["id"] and carry:
                self.change_frame(pane, frame_id)
            self.set_thumbnail(pane, frame, image)
            if imported:
                self.import_done(role)

        failed = (lambda error: self.import_failed(role, error)) if imported else None
        self.run_job(written_frame, (self.case.root, role, frame_id, data, self.case.data["materials"][material["id"]], metadata),
                     done=ready, failure=failed,
                     failure_pane=self.panes[role])

    def seek_video(self, pane, *, seconds=None, direction=0):
        if not self.case:
            return
        material = self.case.data["materials"].get(pane.material_id, {})
        source = self.path(material.get("asset_id"))
        if material.get("kind") != "video" or not source:
            pane.stop_video()
            return
        if direction and pane.play_timer.isActive() and getattr(pane, "seek_in_flight", False):
            return
        pane.seek_serial += 1
        request = pane.seek_serial
        pane.seek_in_flight = True
        metadata = pane.preview[1] if pane.preview else pane.metadata
        pts = metadata.get("stream_pts", metadata.get("pts")) if direction else None
        position = pane.slider.value() / 1000 if seconds is None else seconds
        stream = material.get("metadata", {}).get("stream_index", metadata.get("stream_index"))

        def load(outcome):
            pane.seek_in_flight = False
            if pane.material_id == material["id"] and request == pane.seek_serial:
                if direction and pane.play_timer.isActive() and pane.preview and outcome[1].get("stream_pts", outcome[1].get("pts")) == pts:
                    pane.stop_video()
                pane.preview = outcome
                base = outcome[1].get("time_base")
                ticks = outcome[1].get("duration_pts")
                if base and ticks and base[1]:
                    pane.play_timer.setInterval(max(10, min(5000, round(1000 * ticks * base[0] / base[1]))))
                pane.set_timeline(outcome[1].get("seconds", outcome[1].get("position_seconds")))
                self.render_material(pane)

        def failed(error):
            pane.seek_in_flight = False
            pane.stop_video()
            self.handle_error(error, pane)

        pane.info.setText(T["processing_busy"])
        sha256 = self.case.data["assets"][material["asset_id"]]["sha256"]
        self.run_job(decode_video, (source, position, direction, stream, pts, sha256), native=True,
                     key=("seek", pane.role), done=load, failure=failed)

    def capture_preview(self, pane):
        if self.require_case() and pane.preview:
            material = self.case.data["materials"][pane.material_id]
            self.store_frame(material, pane.preview)

    def render_material(self, pane):
        if not self.case or self.loupe_role == pane.role:
            return
        frame = self.case.data["frames"].get(pane.frame_id)
        source = pane.preview[0] if pane.preview else self.path(frame["asset_id"]) if frame else None
        if source is None:
            material = self.case.data["materials"].get(pane.material_id)
            pane.viewer.show_message(T["no_frame"] if material else T["drop"])
            return
        meta = pane.preview[1] if pane.preview else frame["metadata"]
        geometry = meta if pane.preview else frame
        dims = (geometry["width"], geometry["height"])
        adjustments = {} if pane.original_mode else dict(pane.adjustments)
        affine = imaging.view_affine(*dims, adjustments)
        rectangles = []
        mask = points = guides = None
        notes = []
        if frame and not pane.preview:
            focus = self.case.data["regions"].get(pane.versions.currentData())
            if pane.overlays["rectangles"].isChecked():
                rectangles += [(("face", item["id"]), item["rect"], pane.face_id == item["id"])
                               for item in self.case.data["faces"].values() if item["frame_id"] == frame["id"]]
                for region in self.case.data["catalog"]["regions"]:
                    entry = active_region(self.case.data, frame["id"], region["id"], pane.face_id)
                    hidden = self.case.data["settings"].get("hidden_regions", {})
                    if entry and entry.get("rect") and not hidden.get(region_identity(self.case.data, entry)):
                        rectangles.append((("region", entry["id"]), entry.get("quad") or entry["rect"],
                                           bool(focus and entry["id"] == focus["id"])))
            face = self.case.data["faces"].get(pane.face_id, {})
            guides = face.get("alignment")
            if pane.overlays["mask"].isChecked():
                mask = self.path((focus or {}).get("mask_asset_id") or face.get("mask_asset_id"))
            if pane.overlays["landmarks"].isChecked():
                points = self.path((focus or {}).get("landmarks_asset_id") or face.get("landmarks_asset_id"))
            if focus and pane.overlays["annotations"].isChecked():
                notes = [(entry["x"], entry["y"], entry["text"]) for entry in focus.get("annotations", [])]
        pane.paint_serial += 1
        serial = pane.paint_serial

        def place(scene):
            if pane.paint_serial == serial and self.loupe_role != pane.role:
                picture, overlay, landmarks = scene
                pane.viewer.set_picture(picture, affine, dims, rectangles=rectangles, mask=overlay, points=landmarks,
                                        notes=notes, guides=guides)
                if pane.detail_return:
                    pane.viewer.apply_bookmark(pane.detail_return)
                    pane.detail_return = None
                if not getattr(pane, "notification", None):
                    sharpness = meta.get("laplacian_variance")
                    depth = meta.get("bit_depth") or "–"
                    text = T["fps_info"].format(width=dims[0], height=dims[1], depth=depth,
                                                sharpness=format_number(round(sharpness, 5)) if sharpness is not None else "–")
                    pane.info.setText(text)

        self.run_job(render_scene, (source, adjustments, mask, points), key=("render", pane.role), done=place, failure_pane=pane)

    def choose_overlay(self, pane, value):
        kind, identifier = value
        if kind == "face":
            self.select_face(pane, identifier)
            self.mark_tree((pane.role, kind, identifier), remember=True)
        elif kind == "region":
            row = self.case.data["regions"][identifier]
            pane.region.setCurrentIndex(pane.region.findData(row["region_id"]))
            pane.versions.setCurrentIndex(pane.versions.findData(identifier))
            self.mark_tree((pane.role, kind, region_identity(self.case.data, row)), remember=True)
            self.update_edit_geometry(pane)

    def start_rectangle(self, pane, action):
        if not self.require_case() or not pane.frame_id or pane.preview:
            self.message(T["no_frame"])
            return
        if self.edit_role != pane.role:
            self.leave_detail()
        self.edit_role = pane.role
        self.set_editing(True)
        pane.draw_action = action
        active = self.case.data["regions"].get(pane.versions.currentData())
        rect = (active.get("quad") or active.get("rect")) if action == "edit" and active else None
        pane.viewer.edit("rect", rect)
        pane.viewer.setFocus()
        self.statusBar().showMessage(T["edit_rect" if rect else "draw_rect"], 7000)

    def rectangle_drawn(self, pane, gesture):
        if not self.case or not pane.frame_id or self.loupe_role == pane.role:
            return
        quad = gesture["quad"] if isinstance(gesture, dict) else None
        if quad:
            frame = self.case.data["frames"][pane.frame_id]
            w, h = frame["width"], frame["height"]
            xs, ys = zip(*quad)
            rect = [max(0, min(xs)), max(0, min(ys)), min(w, max(xs)), min(h, max(ys))]
        else:
            rect = gesture
        if rect[2] - rect[0] < 3 or rect[3] - rect[1] < 3:
            self.message(T["too_small"])
            return
        action, pane.draw_action = pane.draw_action, None
        if action is None and isinstance(gesture, dict) and not gesture["editing"]:
            regions = self.case.data["catalog"]["regions"]
            choice, ok = QInputDialog.getItem(self, "Region zuordnen", "Gesichtsregion",
                                             [item["label"] for item in regions], 0, False)
            if not ok:
                return
            catalog_id = next(item["id"] for item in regions if item["label"] == choice)
            with QSignalBlocker(pane.region):
                pane.region.setCurrentIndex(pane.region.findData(catalog_id))
        if action == "face":
            face = {"id": new_id(), "frame_id": pane.frame_id, "rect": rect, "method": "manual", "processing": "pending"}
            self.case.put("faces", face, "manual_face")
            self.select_face(pane, face["id"])
        else:
            self.add_region(pane, rect, quad=quad)
        if action is not None:
            self.update_edit_geometry(pane)

    def select_face(self, pane, identifier, *, automatic=False):
        if not self.case or not identifier:
            return
        if not self.flush_pending():
            return
        previous = pane.face_id
        if identifier == previous:
            return
        pane.native_token += 1
        pane.face_id = identifier
        self.change_settings("selected_faces", pane.frame_id, identifier)
        if previous != identifier:
            self.case.batch([], action="replace_face", invalidate={"frame_id": pane.frame_id})
        if not automatic:
            pane.notification = None
        self.prepare_region_changed(pane)
        self.refresh_findings()
        if self.case.data["faces"][identifier].get("processing") not in {"complete", "failed"}:
            self.infer_face(pane, identifier)

    def locate_frame(self, pane, frame_id):
        if not self.case or not frame_id or pane.frame_id != frame_id:
            return
        frame = self.case.data["frames"][frame_id]
        path = self.path(frame["asset_id"])
        material = self.case.data["materials"][frame["material_id"]]
        pane.native_token += 1
        token = pane.native_token
        pane.notification = T["processing_busy"]
        pane.info.setText(pane.notification)
        pane.localizing = frame_id
        def failed(error):
            if pane.frame_id == frame_id and pane.native_token == token:
                pane.localizing = None
                self.case.put("frames", dict(self.case.data["frames"][frame_id], localization="failed"), "localize_failed")
                self.handle_error(error, pane)
        self.run_job(inference.locate, (path, self.model_directory), native=True, key=("locate", pane.role),
                     done=lambda result: self.location_ready(pane, frame, material, result, token), failure=failed)

    def location_ready(self, pane, frame, material, result, token):
        if pane.frame_id != frame["id"] or pane.native_token != token:
            return
        directory = f"vorbereitung/{pane.role}/{frame['id']}_{new_id()}_lokalisierung.json"

        def apply(raw):
            if pane.frame_id != frame["id"] or pane.native_token != token:
                return
            pane.localizing = None
            outcome = "failed" if result.get("errors") else "complete"
            update = dict(self.case.data["frames"][frame["id"]], localization=outcome, localization_asset_id=raw["id"],
                          localization_errors=result.get("error_codes", {}))
            faces = [dict(entry, id=new_id(), frame_id=frame["id"], method="automatic", processing="pending") for entry in result.get("faces", [])]
            self.case.batch([("assets", raw), ("frames", update), *(("faces", face) for face in faces)], action="localize_faces")
            if len(faces) == 1:
                pane.notification = T["face_one"]
                manual_regions = any(region["frame_id"] == frame["id"] and region.get("determination") in {"manual", "confirmed"}
                                     for region in self.case.data["regions"].values())
                if not pane.face_id and not manual_regions:
                    self.select_face(pane, faces[0]["id"], automatic=True)
            elif faces:
                pane.notification = T["face_pick"]
            else:
                errors = result.get("errors", [])
                pane.notification = (" ".join(errors) + " Manuelle Bearbeitung ist verfügbar.") if errors else T["face_none"]
            pane.info.setText(pane.notification)
            self.refresh_tree()
            self.render_material(pane)

        write_detection = partial(write_json_asset, parent_asset_id=frame["asset_id"],
                                  parent_revision=frame.get("revision"), component="fic.inference")
        self.run_job(write_detection, (self.case.root, directory, result), done=apply, failure_pane=pane)

    def infer_face(self, pane, face_id):
        if not self.case or not face_id:
            return
        face = dict(self.case.data["faces"][face_id])
        frame = self.case.data["frames"][face["frame_id"]]
        source = self.path(frame["asset_id"])
        pane.native_token += 1
        token = pane.native_token
        pane.info.setText(T["processing_busy"])
        pane.analysing = face_id

        def attach(value):
            if pane.native_token != token or pane.frame_id != frame["id"] or pane.face_id != face_id:
                return
            args = (self.case.root, source, face, value, frame, pane.role, self.case.data["catalog"])
            self.run_job(store_analysis, args, done=apply, failure_pane=pane)

        def apply(value):
            if pane.native_token != token or pane.frame_id != frame["id"] or pane.face_id != face_id:
                return
            pane.analysing = None
            records, proposals, update = value
            replaced = []
            for proposal in proposals:
                old = active_region(self.case.data, frame["id"], proposal["region_id"], face_id)
                if old and old.get("determination") in {"manual", "confirmed"}:
                    proposal["proposal_only"] = True
                elif old:
                    proposal["previous_id"] = old["id"]
                    proposal["logical_id"] = region_identity(self.case.data, old)
                    replaced.append({"region_version_id": old["id"]})
            latest = self.case.data["frames"][frame["id"]]
            angle = eye_angle(update.get("alignment") or {})
            if angle is not None and not (latest.get("view") or latest.get("alignment_applied")):
                view = {**imaging.DEFAULT_ADJUSTMENTS, "rotation": round(angle)}
                latest = {**latest, "view": view, "view_transform": list(imaging.view_affine(frame["width"], frame["height"], view)),
                          "alignment_applied": True, "alignment_reference": update["alignment"]}
                records.append(("frames", latest))
                pane.reset_adjustments(view)
            self.case.batch([*records, ("faces", update)], action="analyse_face", invalidate=replaced)
            pane.notification = " ".join(update["model_errors"]) or T["processing_done"]
            pane.info.setText(pane.notification)
            self.prepare_region_changed(pane)
            self.refresh_findings()

        def failed(error):
            if pane.native_token == token and pane.frame_id == frame["id"] and pane.face_id == face_id:
                pane.analysing = None
                self.case.put("faces", dict(self.case.data["faces"][face_id], processing="failed"), "analyse_failed")
                self.handle_error(error, pane)

        self.run_job(inference.analyse, (source, face["rect"], self.model_directory), native=True,
                     key=("analyse", pane.role), done=attach, failure=failed)

    def add_region(self, pane, rect, *, quad=None):
        if not self.case or not pane.frame_id or pane.preview:
            self.message(T["no_frame"])
            return
        region = self.region(pane.region.currentData())
        if not region:
            return
        previous = active_region(self.case.data, pane.frame_id, region["id"], pane.face_id)
        properties = {"rect": rect, "quad": quad, "quad_rotation": pane.adjustments.get("rotation", 0),
                      "quad_mirror": pane.adjustments.get("mirror", False), "side_assignment": region["side"],
                      "adjustments": dict(pane.adjustments),
                      "method": "manual", "determination": "manual", "annotations": []}
        if rect is None:
            properties["visibility"] = "hidden"
        self.build_region(pane, region["id"], previous, properties)

    def revise_region(self, pane, *, polygon=None, **changes):
        if not self.case:
            return
        old = self.case.data["regions"].get(pane.versions.currentData())
        if not old:
            self.message(T["no_region"])
            return
        self.build_region(pane, old["region_id"], old, changes, polygon)

    def build_region(self, pane, region_id, previous, properties, polygon=None):
        if not self.flush_pending():
            return
        frame = self.case.data["frames"][pane.frame_id]
        record = dict(previous or {})
        record.update(id=new_id(), frame_id=frame["id"], face_id=pane.face_id, region_id=region_id,
                      previous_id=previous["id"] if previous else None, determination="manual",
                      method="manual", proposal_only=False, deleted=False)
        record.update(properties)
        record.update(logical_id=region_identity(self.case.data, previous) if previous else record["id"],
                      source_asset_id=frame["asset_id"], source_revision=frame.get("revision"))
        source = self.path(frame["asset_id"])
        context = (frame["id"], pane.face_id, region_id)
        token = new_id()
        pane.region_tokens[context] = token
        original_region_id = previous["id"] if previous else None

        def record_region(records):
            if pane.region_tokens.get(context) != token or pane.frame_id != frame["id"]:
                return
            pane.region_tokens.pop(context, None)
            current = active_region(self.case.data, frame["id"], region_id, context[1])
            old_ids = {identifier for identifier in (original_region_id, current["id"] if current else None) if identifier}
            invalidate = [{"region_version_id": identifier} for identifier in old_ids]
            self.case.batch(records, action="manual_region", invalidate=invalidate)
            pane.notification = None
            self.prepare_region_changed(pane)
            self.refresh_findings()

        kwargs = {"mask": polygon, "shape": (frame["width"], frame["height"])}
        self.run_job(partial(derive_region, **kwargs), (self.case.root, source, record, pane.role),
                     done=record_region, failure_pane=pane)

    def set_side(self, pane):
        keys = ["left", "right", "midline", "bilateral", "unknown"]
        labels = [label("side", key) for key in keys]
        chosen, confirmed = QInputDialog.getItem(self, T["side_assignment"], T["side"], labels, 4, False)
        if confirmed:
            self.revise_region(pane, side_assignment=keys[labels.index(chosen)])

    def start_polygon(self, pane):
        if pane.frame_id and pane.versions.currentData() and not pane.preview:
            pane.viewer.edit("polygon")
            self.statusBar().showMessage(T["finish_polygon"], 10000)
        else:
            self.message(T["no_region"])

    def save_mask(self, pane, points):
        self.revise_region(pane, polygon=points)

    def annotate(self, pane):
        if not self.case:
            return
        old = self.case.data["regions"].get(pane.versions.currentData())
        if not old or not old.get("rect"):
            self.message(T["no_region"])
            return
        text, ok = QInputDialog.getMultiLineText(self, T["annotations"], T["annotation_prompt"])
        if ok and text:
            annotations = [*old.get("annotations", []), {"text": text, "x": old["rect"][0], "y": old["rect"][1]}]
            self.revise_region(pane, annotations=annotations)

    def commit_view(self, pane):
        if not self.case or not pane.frame_id or pane.preview:
            return
        pane.view_timer.stop()
        adjustments = {} if pane.original_mode else dict(pane.adjustments)
        state = self.case.data
        frame = state["frames"][pane.frame_id]
        if ((imaging.DEFAULT_ADJUSTMENTS | frame.get("view", {})) == (imaging.DEFAULT_ADJUSTMENTS | adjustments)
                or not self.flush_pending()):
            return
        contexts = {(row["region_id"], row.get("face_id")) for row in state["regions"].values()
                    if row["frame_id"] == frame["id"]}
        regions = [{**entry, "logical_id": region_identity(state, entry)}
                   for region_id, face in sorted(contexts, key=lambda pair: (pair[0], pair[1] or ""))
                   if (entry := active_region(state, frame["id"], region_id, face))]

        def written(records):
            if pane.frame_id != frame["id"] or (not pane.original_mode and pane.adjustments != adjustments):
                return
            current = self.case.data
            if any((active_region(current, entry["frame_id"], entry["region_id"], entry.get("face_id")) or {}).get("id")
                   != entry["id"] for entry in regions):
                self.commit_view(pane)
                return
            self.case.batch(records, action="view_commit", invalidate={"frame_id": frame["id"]})
            self.prepare_region_changed(pane)
            self.refresh_findings()

        self.run_job(store_view_update, (self.case.root, self.path(frame["asset_id"]), pane.role, frame, regions, adjustments),
                     key=("frame_view", frame["id"]), done=written, failure_pane=pane)
