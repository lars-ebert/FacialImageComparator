"""Regelbasierte PDF-Berichte aus einem festgehaltenen Untersuchungsstand."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from functools import partial
from hashlib import file_digest, sha256
from io import BytesIO
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4
from xml.sax.saxutils import escape
import json
import sqlite3
import sys
import zlib
from threading import Lock

import av
import numpy as np
from PIL import Image as PillowImage, ImageDraw, ImageFont, UnidentifiedImageError
from reportlab import __file__ as reportlab_file
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Image, LongTable, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from . import __version__
from .domain import detailed_comparison_hint, feature_state
from .imaging import DEFAULT_ADJUSTMENTS, read_pixels
from .projection import prepare_projection, project, region_adjustments
from .store import history_index, safe_path
from .terms import TITLE, format_number, format_time, label


TEMPLATE = json.loads(
    (Path(__file__).parent / "resources" / "report.de_CH.json").read_text(encoding="utf-8")
)
REPORT_TEMPLATE_VERSION = TEMPLATE["version"]
TEXT = TEMPLATE["labels"]
ROLES = ("trace", "reference")
_FONT_LOCK = Lock()
CROP_ORDER = ("brow_left", "brow_right", "eye_left", "eye_right", "nose",
              "ear_left", "ear_right", "mouth", "chin")


def _fonts() -> None:
    with _FONT_LOCK:
        if "FIC Vera" not in pdfmetrics.getRegisteredFontNames():
            fonts = Path(reportlab_file).parent / "fonts"
            pdfmetrics.registerFont(TTFont("FIC Vera", str(fonts / "Vera.ttf")))
            pdfmetrics.registerFont(TTFont("FIC Vera Fett", str(fonts / "VeraBd.ttf")))
            pdfmetrics.registerFontFamily("FIC Vera", normal="FIC Vera", bold="FIC Vera Fett")


def _answer(value, question):
    by_id = {option["id"]: option["label"] for option in question.get("options", [])}
    if isinstance(value, list):
        return ", ".join(by_id.get(item, item) for item in value) or TEXT["none"]
    if isinstance(value, bool):
        return TEXT["yes"] if value else TEXT["no"]
    if isinstance(value, (int, float)):
        return " ".join(part for part in (format_number(value), question.get("unit")) if part)
    if value is None or value == "":
        return TEXT["none"]
    return by_id.get(value, value)


def _role(record):
    return ROLES.index(record.get("role")) if record.get("role") in ROLES else len(ROLES)


def _status(snapshot):
    primary = next((s for s in snapshot.get("sessions", {}).values() if s["kind"] == "primary"), {})
    current = {}
    for finding in sorted(snapshot.get("findings", {}).values(), key=lambda item: item.get("revision", 0)):
        if finding["session_id"] == primary.get("id"):
            current[(finding["region_id"], finding["role"])] = finding
    incomplete = (
        {role for _, role in current} != set(ROLES)
        or not (primary.get("conclusion", {}).get("text") or "").strip()
        or any(f.get("status", "unreviewed") != "reviewed" for f in current.values())
        or primary.get("conclusion_review_required")
    )
    if incomplete:
        return "incomplete"
    if primary.get("status") != "complete":
        return "draft"
    return "complete"


class Report:
    def __init__(self, root: Path, snapshot: dict, metadata: dict, attachments=None):
        _fonts()
        self.root = root.resolve()
        self.snapshot = snapshot
        self.metadata = metadata
        self.attachments = attachments
        self._frame_raster = None
        self.regions = {r["id"]: r for r in snapshot["catalog"]["regions"]}
        self.story = []
        self.body = ParagraphStyle("Text", fontName="FIC Vera", fontSize=9, leading=13, spaceAfter=5, splitLongWords=True)
        self.heading = ParagraphStyle(
            "Abschnitt", parent=self.body, fontName="FIC Vera Fett", fontSize=15,
            leading=19, spaceAfter=8, spaceBefore=16, textColor=colors.HexColor("#1b3449"), keepWithNext=True,
        )
        self.subheading = ParagraphStyle(
            "Unterabschnitt", parent=self.body, fontName="FIC Vera Fett", fontSize=10,
            leading=14, spaceBefore=8, keepWithNext=True,
        )
        self.small = ParagraphStyle("Klein", parent=self.body, fontSize=7.5, leading=11)
        self.table_heading = ParagraphStyle("Tabellenkopf", parent=self.small, fontName="FIC Vera Fett")
        self.title = ParagraphStyle("Titel", parent=self.heading, fontSize=23, leading=28, spaceBefore=0)
        self.warning = ParagraphStyle(
            "Hinweis", parent=self.subheading, textColor=colors.HexColor("#733800"), spaceAfter=9,
        )

    @staticmethod
    def markup(value) -> str:
        return "<br/>".join(escape(line) or "&#160;" for line in str(value).splitlines()) or "&#160;"

    def paragraph(self, text, style=None):
        return Paragraph(self.markup(text), style or self.body)

    def add(self, text, style=None):
        self.story.append(self.paragraph(text, style))

    def field(self, name, value, *, empty=False):
        if value not in (None, "", [], {}) or empty:
            shown = value if value not in (None, "", [], {}) else TEXT["none"]
            if isinstance(shown, list):
                shown = "\n".join(map(str, shown))
            self.story.append(Paragraph(f"<b>{self.markup(name)}</b> · {self.markup(shown)}", self.body))

    def chapter(self, index):
        self.add(f"{index}. {TEMPLATE['chapters'][index - 1]}", self.heading)

    def table(self, headings, rows, widths, *, padding=5):
        rendered_head = [self.paragraph(h, self.table_heading) for h in headings]
        rendered_rows = [
            [cell if isinstance(cell, list) else self.paragraph(cell, self.small) for cell in row]
            for row in rows
        ]
        specs = [
            ("FONTNAME", (0, 0), (-1, -1), "FIC Vera"),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e3eaf0")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f7f9")]),
            ("LINEBELOW", (0, 0), (-1, 0), .45, colors.HexColor("#8a9aa8")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), padding),
            ("BOTTOMPADDING", (0, 0), (-1, -1), padding),
        ]
        self.story.append(LongTable(
            [rendered_head, *rendered_rows], colWidths=[item * mm for item in widths],
            repeatRows=1, splitByRow=1, splitInRow=1, hAlign="LEFT", style=TableStyle(specs),
        ))
        self.story.append(Spacer(1, 5 * mm))

    def image_grid(self, rows, widths):
        self.story.append(Table(rows, colWidths=[value * mm for value in widths], hAlign="LEFT",
                                style=TableStyle([
                                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                    ("LEFTPADDING", (0, 0), (-1, -1), 5),
                                    ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                                    ("TOPPADDING", (0, 0), (-1, -1), 8),
                                    ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                                    ("GRID", (0, 0), (-1, -1), .35, colors.HexColor("#c5d0da")),
                                ])))

    def lookup_region(self, region_id):
        return self.regions.get(region_id, {"label": region_id, "questions": []})

    def find_question(self, region_id, question_id):
        questions = self.lookup_region(region_id)["questions"]
        return next((q for q in questions if q["id"] == question_id), {"label": question_id})

    def frame_parts(self, frame):
        material = self.snapshot["materials"][frame["material_id"]]
        metadata = frame.get("metadata", {})
        position = next((
            metadata[key] for key in ("position_seconds", "relative_seconds", "time_seconds", "seconds")
            if isinstance(metadata.get(key), (int, float))
        ), None)
        suffix = f" · {TEXT['time_position']} {format_number(position)} s" if isinstance(position, (int, float)) else ""
        return material, suffix

    def checked_bytes(self, asset_id):
        asset = self.snapshot["assets"].get(asset_id)
        if not asset or asset.get("omitted"):
            return None
        path = safe_path(self.root, asset["path"])
        if path.stat().st_size != asset["size"]:
            raise ValueError(f"Die Integritätsprüfung ist fehlgeschlagen ({asset['id']}).")
        data = path.read_bytes()
        if len(data) != asset["size"] or sha256(data).hexdigest() != asset["sha256"]:
            raise ValueError(f"Die Integritätsprüfung ist fehlgeschlagen ({asset['id']}).")
        return data

    def frame_pixels(self, asset_id):
        if self._frame_raster is None or self._frame_raster[0] != asset_id:
            data = self.checked_bytes(asset_id)
            self._frame_raster = (asset_id, read_pixels(data) if data else None)
        return self._frame_raster[1]

    def graphic(self, raster, caption, box):
        target = BytesIO()
        raster.save(target, format="PNG")
        target.seek(0)
        width, height = raster.size
        factor = min(box[0] * mm / width, box[1] * mm / height)
        graphic = Image(target, width=width * factor, height=height * factor, mask="auto")
        graphic.hAlign = "CENTER"
        return [graphic, self.paragraph(caption, self.small)]

    def projected_picture(self, pixels, adjustments, geometry, caption, box, *, overlays=None):
        projection = prepare_projection(pixels, adjustments, geometry)
        width, height = projection.size
        scale = min(4, 5 * box[0] / width, 5 * box[1] / height)
        size = max(1, int(np.ceil(scale * width))), max(1, int(np.ceil(scale * height)))
        values = project(projection, projection.source_matrix() * scale, size)
        if values.dtype == np.uint16:
            values = ((values.astype(np.uint32) + 128) // 257).astype(np.uint8)
        if values.ndim == 3:
            values = values[..., [2, 1, 0, 3] if values.shape[2] == 4 else [2, 1, 0]]
        raster = PillowImage.fromarray(values)
        if overlays:
            raster = raster.convert("RGB")
            matrix = np.asarray(projection.affine).reshape(2, 3) * scale
            pen = ImageDraw.Draw(raster)
            font = ImageFont.truetype(str(Path(reportlab_file).parent / "fonts" / "VeraBd.ttf"), 13)
            for x, y in overlays["points"]:
                u, v = matrix @ [x, y, 1]
                pen.ellipse((u - .9, v - .9, u + .9, v + .9), fill="#35e5fb")
            used_labels = []
            for key, points in overlays["regions"]:
                outline = [tuple(matrix @ [x, y, 1]) for x, y in points]
                pen.line([*outline, outline[0]], fill="#ffda60", width=2)
                for index, (u, v) in enumerate(outline):
                    position = (max(1, min(raster.width - 27, u + 2)), max(0, min(raster.height - 16, v - 16)))
                    bounds = pen.textbbox(position, key, font=font, stroke_width=2)
                    if index == 3 or not any(bounds[0] < old[2] and bounds[2] > old[0]
                                             and bounds[1] < old[3] and bounds[3] > old[1] for old in used_labels):
                        used_labels.append(bounds)
                        pen.text(position, key, font=font, fill="white", stroke_width=2, stroke_fill="#14212c")
                        break
        return self.graphic(raster, caption, box)

    def picture(self, asset_id, caption, box=(78, 55)):
        data = self.checked_bytes(asset_id)
        if data is None:
            return [self.paragraph(TEXT["missing_image"], self.small), self.paragraph(caption, self.small)]
        try:
            with PillowImage.open(BytesIO(data)) as source:
                raster = source
                if source.mode.startswith("I;16"):
                    raster = PillowImage.fromarray((np.asarray(source, dtype=np.uint16) >> 8).astype(np.uint8))
                elif source.mode not in {"RGB", "RGBA", "L"}:
                    raster = source.convert("RGB")
                raster.thumbnail((1400, 1000), PillowImage.Resampling.NEAREST)
                return self.graphic(raster, caption, box)
        except (UnidentifiedImageError, PillowImage.DecompressionBombError, OSError):
            return [self.paragraph(TEXT["missing_image"], self.small), self.paragraph(caption, self.small)]

    def finding_values(self, item):
        values = []
        answers = item.get("answers", {})
        features = item.get("features", {})
        for question_id in dict.fromkeys([*answers, *features]):
            value = answers.get(question_id)
            question = self.find_question(item["region_id"], question_id)
            values.append(f"{question['label']} · {_answer(value, question)}")
            if question_id in features:
                detail = features[question_id]
                values.append(" · ".join(filter(None, (
                    label("feature_status", detail.get("status")), label("assessability", detail.get("assessability")),
                    label("presence", detail.get("presence")), detail.get("description"), detail.get("limitations"),
                ))))
        for entry in item.get("special_features", []):
            values.append(f"{entry['kind']} · {entry['position']} · {entry['description']}")
        return "\n".join(values)

    def view_parameters(self, view):
        parameters = []
        for key, value in view.get("adjustments", view).items():
            if key not in {"brightness", "contrast", "gamma", "saturation", "grayscale", "rotation", "mirror", "original_mode"}:
                continue
            if isinstance(value, bool):
                text = TEXT["yes"] if value else TEXT["no"]
            elif isinstance(value, (int, float)):
                text = format_number(value)
            else:
                text = str(value)
            parameters.append(f"{TEXT[key]} {text}")
        return " · ".join(parameters)

    def model_versions(self):
        outputs = []
        for group, field in (("frames", "localization_asset_id"), ("faces", "model_output_asset_id")):
            for item in self.snapshot[group].values():
                asset = self.snapshot["assets"].get(item.get(field))
                if asset and asset.get("mime") == "application/json":
                    blob = safe_path(self.root, asset["path"]).read_bytes()
                    if len(blob) != asset["size"] or sha256(blob).hexdigest() != asset["sha256"]:
                        raise ValueError(f"Die Integritätsprüfung ist fehlgeschlagen ({asset['id']}).")
                    outputs.extend(json.loads(blob).get("models", {}).values())
        entries = {}
        for model in outputs:
            entries[model["name"], model["sha256"]] = model
        for model in sorted(entries.values(), key=lambda value: value["name"]):
            self.field(model["name"], f"{model['revision']} · Laufzeit {model['runtime_version']} · SHA-256 {model['sha256']}")
        if not entries:
            self.add("Keine Modellverarbeitung in diesem Fall protokolliert.")

    def comparisons(self, session_id):
        findings = {
            key: item for key, item in self.snapshot["findings"].items() if item["session_id"] == session_id
        }
        comparisons = [
            item for item in self.snapshot["comparisons"].values() if item["session_id"] == session_id
        ]
        represented = {(c["region_id"], c["question_id"]) for c in comparisons}
        current = {}
        for item in sorted(findings.values(), key=lambda f: f.get("revision", 0)):
            current[(item["region_id"], item["role"])] = item
        for region in self.regions.values():
            trace, reference = (current.get((region["id"], role), {}) for role in ROLES)
            present = set(trace.get("answers", {})) | set(reference.get("answers", {}))
            for question in region["questions"]:
                if question["id"] in present and (region["id"], question["id"]) not in represented:
                    comparisons.append({
                        "region_id": region["id"], "question_id": question["id"], "result": "pending",
                        "trace_finding_id": trace.get("id"), "reference_finding_id": reference.get("id"),
                    })
        rows = []
        for item in comparisons:
            question = self.find_question(item["region_id"], item["question_id"])
            records = [findings.get(item.get(f"{role}_finding_id"), {}) for role in ROLES]
            values = [record.get("answers", {}).get(item["question_id"]) for record in records]
            hint = "review" if item.get("requires_review") else detailed_comparison_hint(*records, question)
            description = label("comparison_result", item.get("result", "pending"))
            if item.get("explanation"):
                description += f"\n{item['explanation']}"
            match = self.lookup_region(item["region_id"])["label"]
            descriptions = [
                f"{_answer(value, question)}\n{label('assessability', feature_state(record, question['id']))}"
                for record, value in zip(records, values)
            ]
            rows.append([
                f"{match}\n{question['label']}", *descriptions,
                label("comparison_hint", hint), description,
            ])
        if rows:
            headings = [
                f"{TEXT['region']} / {TEXT['feature']}", label("image_role", "trace"),
                label("image_role", "reference"), TEXT["status"], TEXT["comparison"],
            ]
            self.table(headings, rows, [38, 26, 26, 39, 41])
        else:
            self.add(TEXT["no_comparisons"])

    def conclusion(self, session):
        conclusion = session.get("conclusion", {})
        self.field(TEXT["agreements"], conclusion.get("agreements"))
        self.field(TEXT["differences"], conclusion.get("differences"))
        self.field(TEXT["conclusion"], conclusion.get("text"), empty=True)
        if session.get("conclusion_review_required"):
            self.add("Die Schlussfolgerung muss wegen geänderter Befunde erneut geprüft werden.")
        self.field(TEXT["reasoning"], conclusion.get("reasoning"))
        if conclusion.get("scale_id"):
            scale_id = conclusion["scale_id"]
            options = self.snapshot["settings"].get("scale") or self.snapshot["catalog"].get("scale", [])
            if isinstance(options, dict):
                options = options.get("options", [])
            scale = next((v["label"] for v in options if isinstance(v, dict) and v.get("id") == scale_id), scale_id)
            self.field(TEXT["scale"], scale)
        self.field(TEXT["examiner"], conclusion.get("examiner") or session.get("examiner"))
        if conclusion.get("recorded_at"):
            self.field(TEXT["recorded"], format_time(conclusion["recorded_at"]))

    def page(self, canvas, doc):
        canvas.saveState()
        canvas.setTitle(TITLE)
        canvas.setFont("FIC Vera", 8)
        canvas.setFillColor(colors.HexColor("#2e4557"))
        canvas.drawString(17 * mm, 13 * mm, f"{TEXT['case_revision']} {format_number(self.snapshot['revision'])}")
        canvas.drawRightString(A4[0] - 17 * mm, 13 * mm, f"{TEXT['page']} {format_number(doc.page)}")
        if self.metadata["status"] != "complete":
            canvas.drawCentredString(A4[0] / 2, 13 * mm, label("report_status", self.metadata["status"]))
        canvas.restoreState()

    def cover(self):
        self.add(TITLE, self.title)
        status = self.metadata["status"]
        self.add(label("report_status", status), self.warning)
        if status == "incomplete":
            self.add(label("report_status", "draft"), self.small)
        self.chapter(1)
        for key in ("number", "examiner", "assignment", "question"):
            self.field(TEXT[key], self.snapshot.get(key), empty=True)
        self.field(TEXT["report"], self.metadata["id"])
        self.field(TEXT["time"], format_time(self.metadata["created_at"]))
        self.field(TEXT["template"], REPORT_TEMPLATE_VERSION)
        self.field(TEXT["case_revision"], format_number(self.snapshot["revision"]))
        self.field("Aktiver Arbeitsstand", format_number(history_index(self.snapshot["events"])[0]))
        rows = []
        for material in sorted(self.snapshot["materials"].values(), key=_role):
            asset = self.snapshot["assets"][material["asset_id"]]
            frames = [frame for frame in self.snapshot["frames"].values() if frame["material_id"] == material["id"]]
            sizes = set()
            for frame in frames:
                metadata = frame.get("metadata") or {}
                sizes.add((metadata.get("source_width") or frame["width"], metadata.get("source_height") or frame["height"]))
            if not sizes and material.get("metadata"):
                meta = material["metadata"]
                if meta.get("width") and meta.get("height"):
                    sizes.add((meta["width"], meta["height"]))
            size = "\n".join(f"{format_number(w)} × {format_number(h)}" for w, h in sorted(sizes)) or TEXT["none"]
            fingerprint = asset["sha256"] + ("\n" + TEXT["original_omitted"] if asset.get("omitted") else "")
            rows.append([label("role", material["role"]), material["name"], size, fingerprint])
        if rows:
            self.table(["Materialrolle", "Originaldateiname", "Auflösung (Pixel)", TEXT["hash"]], rows, [31, 42, 29, 68])
        else:
            self.add(TEXT["no_material"])

    def used_evidence(self, role, session_id):
        regions = self.snapshot["regions"]
        found = [item for item in self.snapshot["findings"].values()
                 if item["role"] == role and item["session_id"] == session_id and item.get("status") != "review_required"]
        used = {}
        for finding in sorted(found, key=lambda item: item.get("revision", 0), reverse=True):
            region = regions.get(finding.get("region_version_id"))
            if region:
                view = finding.get("view") or {}
                asset_id = view.get("asset_id") or region.get("display_asset_id") or region.get("crop_asset_id")
                if asset_id:
                    used.setdefault((region["id"], asset_id), (region, asset_id, bool(view.get("original")), False))
            for version_id in finding.get("supporting_region_ids", []):
                support = regions.get(version_id)
                if support and (asset_id := support.get("display_asset_id") or support.get("crop_asset_id")):
                    used.setdefault((version_id, asset_id), (support, asset_id, False, True))
        return list(used.values())

    def chosen_frame(self, role, evidence):
        frames = self.snapshot["frames"]
        materials = self.snapshot["materials"]
        selected = self.snapshot["settings"].get("selected_frames", {}).get(role)
        available = [frame for frame in frames.values() if materials[frame["material_id"]]["role"] == role]
        frequency = Counter(region["frame_id"] for region, _, _, supporting in evidence if not supporting)
        return max(available, key=lambda frame: (frequency[frame["id"]], frame["id"] == selected,
                                                  frame.get("revision", 0)), default=None)

    @staticmethod
    def corners(geometry):
        if isinstance(geometry[0], (list, tuple)):
            return geometry
        left, top, right, bottom = geometry
        return [(left, top), (right, top), (right, bottom), (left, bottom)]

    def frame_preparation(self, frame, evidence):
        material, position = self.frame_parts(frame)
        source = f"{material['name']}{position}"
        pixels = self.frame_pixels(frame["asset_id"])
        if pixels is None:
            self.add(TEXT["missing_image"])
            return
        self.field(TEXT["source"], source)
        meta = frame.get("metadata") or {}
        details = [
            f"{format_number(frame['width'])} × {format_number(frame['height'])} px",
            f"{format_number(meta['bit_depth'])} Bit" if meta.get("bit_depth") else "",
            f"Spur {format_number(meta['stream_index'])}" if isinstance(meta.get("stream_index"), int) else "",
            f"PTS {format_number(meta['pts'])}" if isinstance(meta.get("pts"), int) else "",
            f"Zeitbasis {'/'.join(map(str, meta['time_base']))}" if meta.get("time_base") else "",
        ]
        self.field("Ausgewertetes Einzelbild", " · ".join(filter(None, [*details, frame["id"]])))
        adjustments = DEFAULT_ADJUSTMENTS | (frame.get("view") or {})
        self.field(TEXT["parameters"], self.view_parameters(adjustments))
        used = {region["id"]: region for region, _, _, _ in evidence if region["frame_id"] == frame["id"]}
        selection = self.snapshot["settings"].get("selected_faces", {}).get(frame["id"])
        face_ids = Counter(region.get("face_id") for region in used.values() if region.get("face_id"))
        if face_ids:
            selection = face_ids.most_common(1)[0][0]
        faces = self.snapshot["faces"]
        face = faces.get(selection) or next((item for item in faces.values() if item["frame_id"] == frame["id"]), {})
        face_rect = face.get("rect")
        first = self.projected_picture(pixels, {}, None, f"Ausgangsansicht · {source}", (80, 61))
        second = self.projected_picture(pixels, adjustments, face_rect, "Ausgeschnittenes Gesicht · bearbeitete Ansicht", (80, 61)) \
            if face_rect else [self.paragraph("Kein Gesichtsausschnitt festgelegt.", self.small)]
        self.table(["Ausgangsbild", "Gesichtsausschnitt"], [[first, second]], [85, 85], padding=3)
        points = []
        point_refs = {region["landmarks_asset_id"] for region in used.values() if region.get("landmarks_asset_id")}
        if not point_refs and face.get("landmarks_asset_id"):
            point_refs.add(face["landmarks_asset_id"])
        for asset_id in sorted(point_refs):
            data = self.checked_bytes(asset_id)
            if data:
                points.extend(json.loads(data).get("points", []))
        if not points:
            points = face.get("points") or []
        points = list(dict.fromkeys(map(tuple, points)))
        marks, legend = [], []
        order = {key: index for index, key in enumerate(self.regions)}
        sorted_regions = sorted(used.values(), key=lambda item: order.get(item["region_id"], len(order)))
        for index, region in enumerate(sorted_regions, 1):
            geometry = region.get("quad") or region.get("rect")
            if geometry is None:
                continue
            key = f"R{index:02d}"
            vertices = self.corners(geometry)
            marks.append((key, vertices))
            name = self.lookup_region(region["region_id"])["label"]
            coordinates = " · ".join(f"({format_number(round(x, 1))}, {format_number(round(y, 1))})" for x, y in vertices)
            side = f" · {TEXT['unclear']}" if region.get("side_assignment") == "unknown" else ""
            legend.append(self.paragraph(f"{key} · {name}{side}\n{coordinates}", self.small))
        if not legend:
            legend.append(self.paragraph("Keine Ausschnittposition mit einem verwendeten Befund verknüpft.", self.small))
        geometry = None
        if face_rect:
            extent = np.asarray([*self.corners(face_rect), *points, *(vertex for _, vertices in marks for vertex in vertices)])
            low, high = extent.min(axis=0), extent.max(axis=0)
            margin = (high - low) * .1
            geometry = [*np.maximum(low - margin, 0), *np.minimum(high + margin, [frame["width"], frame["height"]])]
        annotated = self.projected_picture(pixels, adjustments, geometry,
            f"{format_number(len(points))} Orientierungspunkte · Rechtecke gemäss verwendeten Regionsversionen",
            (80, 71), overlays={"points": points, "regions": marks})
        self.table(["Detektierte Orientierungspunkte und Ausschnittpositionen", "Eckpunkte im Basisbild (Pixel)"],
                   [[annotated, legend]], [85, 85], padding=3)

    def crop_cell(self, evidence, box):
        region, asset_id, original, supporting = evidence
        frame = self.snapshot["frames"][region["frame_id"]]
        material, position = self.frame_parts(frame)
        title = self.lookup_region(region["region_id"])["label"]
        part = "Unterstützender Beleg" if supporting else ("Originalansicht" if original else "Bearbeitete Ansicht")
        mark = f"{title}\n{material['name']}{position}\n{part} · Version {region['id']}"
        if region.get("side_assignment") == "unknown":
            mark += f"\n{TEXT['unclear']}"
        geometry = region.get("quad") or region.get("rect")
        asset = self.snapshot["assets"].get(asset_id) or {}
        params = asset.get("parameters") or {}
        if params.get("sampling_factor"):
            mark += f"\nPNG · {params['sampling_factor']}× Raster"
        pixels = self.frame_pixels(frame["asset_id"]) if geometry and params.get("sampling_factor") else None
        if pixels is not None:
            with safe_path(self.root, asset["path"]).open("rb") as source:
                if file_digest(source, "sha256").hexdigest() != asset["sha256"]:
                    raise ValueError(f"Die Integritätsprüfung ist fehlgeschlagen ({asset_id}).")
            return self.projected_picture(pixels, region_adjustments(region, original), geometry, mark, box)
        return self.picture(asset_id, mark, box)

    def crop_page(self, role, evidence):
        remaining = evidence.copy()
        cells = []
        for key in (*CROP_ORDER, None):
            selected = next((item for item in remaining if item[0]["region_id"] == key and not item[3]), None)
            if selected:
                cells.append(self.crop_cell(selected, (29, 55)))
                remaining.remove(selected)
            elif key:
                cells.append([self.paragraph(self.lookup_region(key)["label"], self.table_heading),
                              self.paragraph("Kein verwendeter Ausschnitt", self.small)])
            else:
                cells.append("")
        self.image_grid([cells[:5], cells[5:]], [34] * 5)
        self.field("Materialrolle", label("role", role))
        return remaining

    def finding_table(self, session_id):
        roles = {role: {} for role in ROLES}
        for item in self.snapshot["findings"].values():
            if item["session_id"] == session_id:
                roles[item["role"]].setdefault(item["region_id"], []).append(item)
        rows = []
        for region_id in self.regions:
            lists = [roles[role].get(region_id, []) for role in ROLES]
            for index in range(max(map(len, lists))):
                row = [self.lookup_region(region_id)["label"]]
                for items in lists:
                    if index >= len(items):
                        row.append(TEXT["none"])
                        continue
                    finding = items[index]
                    frame = self.snapshot["frames"].get(finding.get("frame_id"))
                    material, position = self.frame_parts(frame) if frame else ({}, "")
                    region = self.snapshot["regions"].get(finding.get("region_version_id"), {})
                    adjustment = self.view_parameters(DEFAULT_ADJUSTMENTS | region_adjustments(
                        region, (finding.get("view") or {}).get("original", False))) if region else ""
                    row.append("\n".join(filter(None, [
                        f"{material['name']}{position}" if material else None,
                        f"Regionsversion {region['id']}" if region else None, adjustment,
                        label("finding_status", finding.get("status", "unreviewed")),
                        " · ".join([label("visibility", finding.get("visibility", "unchecked")),
                                    label("assessability", finding.get("assessability", "unchecked"))]),
                        finding.get("visibility_reason"), self.finding_values(finding),
                        finding.get("observations"), finding.get("limitations"),
                        *(note["text"] for note in region.get("annotations", [])),
                    ])))
                rows.append(row)
        if rows:
            self.table(["Gesichtsregion", *(label("image_role", role) for role in ROLES)], rows, [30, 70, 70])
        else:
            self.add(TEXT["no_findings"])
        self.add("Merkmalsvergleich und Bewertung", self.subheading)
        self.comparisons(session_id)

    def extra_evidence(self, role, session_id, overview, included, crops):
        extra_frames = {region["frame_id"] for region, _, _, _ in included}
        extra_frames.update(frame_id for item in self.snapshot["findings"].values()
                            if item["session_id"] == session_id and item["role"] == role
                            for frame_id in item.get("supporting_frame_ids", []))
        extra_frames.discard(overview["id"] if overview else None)
        for frame_id in sorted(extra_frames):
            frame = self.snapshot["frames"].get(frame_id)
            if frame:
                self.story.append(PageBreak())
                self.add(f"Weitere Bildgrundlage · {label('role', role)}", self.heading)
                self.frame_preparation(frame, included)
        if crops:
            self.story.append(PageBreak())
            self.add(f"Weitere verwendete Ausschnitte · {label('role', role)}", self.heading)
            cells = [self.crop_cell(item, (51, 58)) for item in crops]
            rows = [(cells[index:index + 3] + ["", ""])[:3] for index in range(0, len(cells), 3)]
            self.image_grid(rows, [56, 57, 57])

    def attachment_kind(self, entry):
        if name := entry.get("original_name"):
            return f"Originaldatei · {name}"
        path = entry["path"]
        names = {
            "bearbeitungsprotokoll.jsonl": "Bearbeitungsprotokoll mit Zeitpunkten und Zustandswechseln",
            "merkmalskatalog.json": "Versionierter Merkmalskatalog",
            "einstellungen.json": "Anwendungs- und Falleinstellungen",
            "berichtsvorlage.json": "Vorlage und Texte des PDF-Berichts",
        }
        name = Path(path).name
        if name in names:
            return names[name]
        if path.startswith("originale/"):
            material = next((row for row in self.snapshot["materials"].values()
                             if row["asset_id"] == entry.get("id")), None)
            return "Originaldatei" + (f" · {material['name']}" if material else "")
        if path.startswith("bilder/"):
            return "Basisbild mit belegter Orientierung oder Videoeinzelbild"
        if path.endswith(".pdf"):
            return "Gespeicherte Berichtsfassung"
        if name.endswith("_modellausgabe.json"):
            return "Rohdaten der Analyse und dokumentierte Modellparameter"
        if name.endswith("_orientierungspunkte.json"):
            return "Anatomische Orientierungspunkte im Basisbild"
        if name.endswith(".json"):
            return "Protokollierte Modell- oder Geometriedaten"
        if "maske" in name:
            return "Kategoriale Segmentierungsmaske oder manuelle Maskenfassung"
        if name.endswith(("_ausschnitt.png", "_bearbeitet.png")):
            params = entry.get("parameters") or {}
            factor = params.get("sampling_factor")
            return "Bildausschnitt oder bearbeitete Ansicht" + (f" · {factor}× Nächster Nachbar" if factor else "")
        return entry["mime"]

    def attachment_table(self):
        assets = {value["path"]: value for value in self.snapshot["assets"].values()}
        entries = self.attachments if self.attachments is not None else list(assets.values())
        rows = []
        for entry in sorted(entries, key=lambda item: item["path"]):
            source = assets.get(entry["path"], entry)
            if not source.get("omitted"):
                rows.append([entry["path"], self.attachment_kind(source), entry["sha256"]])
        if self.attachments is not None:
            rows.extend([
                ["untersuchung.json", "Strukturierte Untersuchungsdaten mit Verweis auf den Bericht", "Siehe pruefsummen.json"],
                ["bericht.pdf", "Bericht dieses Untersuchungspakets", "Siehe pruefsummen.json"],
                [f"berichte/{self.metadata['id']}.pdf", "Registrierte Kopie des Paketberichts", "Siehe pruefsummen.json"],
                ["pruefsummen.json", "Externes Verzeichnis der Datei-Hashwerte", "Referenzdatei des Manifests"],
            ])
            self.add("Die Prüfsummenliste dokumentiert die Hashwerte der Untersuchungsdaten und dieses PDF. Die Liste ist selbst vom Verzeichnis ihrer Einträge ausgenommen.")
        else:
            self.add("Dateiverzeichnis des festgehaltenen Fallstands. Das vollständige Untersuchungspaket enthält das Hashwertverzeichnis der Ausgabedateien.")
        self.add(TEXT["integrity"])
        if rows:
            self.table([TEXT["asset"], "Inhalt", TEXT["hash"]], rows, [62, 48, 60], padding=3)
        for asset in sorted(assets.values(), key=lambda item: item["path"]):
            if asset.get("omitted"):
                self.field(TEXT["original_omitted"], f"{asset.get('original_name') or asset['path']} · {asset['sha256']}")
        self.field(TEXT["event_count"], format_number(len(self.snapshot["events"])))

    def software_description(self):
        self.field(TEXT["software"], f"{TITLE} {__version__} · Python {sys.version.split()[0]}")
        libraries = {
            "PySide6": "Qt-Oberfläche, Anzeige und PDF-Vorschau", "numpy": "Pixelraster, Koordinaten und Flächenberechnung",
            "opencv-contrib-python": "Bildverarbeitung und Ausführung von YuNet", "Pillow": "Bildeinlesung und PDF-Abbildungen",
            "av": "Lokale Videodekodierung über FFmpeg", "mediapipe": "Face Landmarker",
            "onnxruntime": "CPU-Ausführung der BiSeNet-Segmentierung", "pydantic": "Datenvalidierung und Exportschema",
            "reportlab": "PDF-Erzeugung", "tzdata": "Zeitzonen-Datenbank",
        }
        rows = []
        for library, function in libraries.items():
            try:
                installed = version(library)
            except PackageNotFoundError:
                installed = TEXT["none"]
            rows.append([library, installed, function])
        rows.extend([
            ["SQLite", sqlite3.sqlite_version, "Lokale Falldatenbank und Versionsverlauf"],
            ["zlib", zlib.ZLIB_RUNTIME_VERSION, "Verlustfreie Kompression der PNG-Ausschnitte"],
        ])
        ffmpeg = ", ".join(f"{name} {'.'.join(map(str, av.library_versions[name]))}"
                           for name in ("libavformat", "libavcodec", "libswscale"))
        rows.append(["FFmpeg", ffmpeg, "Container, Video-Codec und Pixelformatkonvertierung"])
        self.table(["Bibliothek", "Version", "Funktion"], rows, [52, 31, 87], padding=3)
        catalog = self.snapshot["catalog"]
        self.field(TEXT["catalog"], f"{catalog.get('title') or catalog.get('label', '')} · {catalog['version']}")
        self.add("Darstellung und Interpolation", self.subheading)
        self.add(TEXT["coordinate_system"])
        self.add("Das orientierte Basisbild wird nach EXIF-Orientierung beziehungsweise Videodrehung geführt. Helligkeit, Kontrast und Gamma wirken als Tonwertkennlinie. Die Sättigung skaliert die Abweichung der Farbkanäle vom Grauwert. Die Parameter bleiben pro Regionsfassung dokumentiert. Drehung, Spiegelung, Ausschnitt, Zoom und Bildschirmauflösung bilden gemeinsam die Abbildung vom Basisbild auf die Ausgabepixel.")
        self.add("Bei der Vergrösserung werden Originalpixel als einfarbige Flächen projiziert. Wenn der zurückprojizierte Ausgabepixel höchstens eine Originalpixelbreite je Achse überdeckt, berechnet die Anwendung die exakten Schnittflächen mit den betroffenen Originalpixeln. Für kleinere Anzeigemassstäbe verwendet sie vierfache Unterabtastung pro Achse mit Nächster Nachbar und Flächenmittelung. Bei starker Verkleinerung erfolgt eine zusätzliche Flächenfilterung im ungedrehten Basisraster. Orientierte Ausschnitte erhalten die Begrenzung und bis zu zwölf Abtastpunkte pro Achse. Die unmittelbare Bewegungsansicht verwendet Nächster Nachbar direkt vom Basisraster. Die flächengewichtete Ausgabe folgt im Hintergrund.")
        self.add("Neue Befundausschnitte werden verlustfrei als PNG gespeichert. Das gespeicherte Raster wird typischerweise vierfach je Achse abgetastet, bei besonders grossen Ausschnitten zwei- oder dreifach. Jeder Abtastpunkt übernimmt per Nächster Nachbar einen Quellpixelwert. Skalierungsfaktor, Abbildung und Hashwert stehen in den Untersuchungsdaten. Segmentierungsmasken sind kategorial. Bildschirmausgabe und PDF-Abbildungen stellen Tonwerte mit acht Bit je Kanal dar. Abgelegte PNG-Dateien erhalten die Bittiefe der jeweiligen Ableitung.")
        self.add("Lokale Modellverarbeitung", self.subheading)
        self.add(TEXT["methods"])
        self.add("YuNet ermittelt Gesichtskandidaten und fünf grobe Orientierungspunkte. Die Anwendung skaliert BGR-Bilddaten proportional auf maximal 640 × 640 Pixel, füllt das Raster auf und rechnet die Ergebnisse in Basiskoordinaten zurück. Die Detektionsschwelle beträgt 0.75 und die NMS-Schwelle 0.3. Ein einzelner Kandidat kann automatisch gewählt werden. Bei mehreren Kandidaten wählt die Fachperson.")
        self.add("Der Gesichtsausschnitt für MediaPipe und BiSeNet wird beidseitig um je 24 % der Breite und nach oben und unten um je 28 % der Höhe erweitert. Die Bildgrenzen begrenzen den Ausschnitt. MediaPipe Face Landmarker verarbeitet RGB-Einzelbilder mit höchstens 768 Pixeln an der längeren Seite. Die Anwendung ordnet Kandidaten anhand der Position der Augen und Nase dem gewählten Gesicht zu. Bei Erfolg werden 478 Orientierungspunkte in das Basisbild zurückgerechnet. Die Fachperson kann beide Augenmitten und den Kinnpunkt für die Ausrichtung manuell setzen.")
        self.add("BiSeNet ResNet34 erhält den erweiterten Gesichtsausschnitt als linear auf 512 × 512 skaliertes RGB-Raster. Die Kanäle werden auf 0 bis 1 skaliert und mit Mittelwerten 0.485, 0.456, 0.406 und Standardabweichungen 0.229, 0.224, 0.225 normiert. Die grösste der 19 Klassenantworten bestimmt je Pixel die Maske. Klassen werden per Nächster Nachbar zurückgerechnet. Bei Ohrvorschlägen wird die grösste achtfach verbundene Komponente der Ohrklasse ab 16 Pixeln im Modellraster verwendet.")
        self.add("Ausschnittvorschläge für Nase, Mund und Ohrmuscheln werden aus zugehörigen Maskenklassen gebildet. Die Anwendung nutzt für andere Regionen festgelegte Gruppen der Orientierungspunkte und ergänzt einen Rand. Modellpunkte und Masken bleiben getrennte Ausgabedateien. Die Ausführung erfolgt lokal auf der CPU.")
        self.add("Korrekturen und Herkunft", self.subheading)
        self.add("Die Fachperson kann Gesichts- und Regionsrechtecke aufziehen, verschieben, vergrössern oder entfernen. Im Bildkontextmenü lässt sich eine Segmentierungsmaske durch ein Polygon korrigieren. Die anatomische Seitenzuordnung kann bestätigt oder korrigiert werden. Das Programm speichert Modellvorschläge, manuelle Fassungen und Änderungen mit eigener Herkunft im Fallverlauf. Die Befunde verweisen auf die benutzte Regionsversion. Veränderte Grundlagen können eine erneute Prüfung erfordern.")
        self.add("Im Fall dokumentierte Modellversionen", self.subheading)
        self.model_versions()

    def build(self, target):
        self.cover()
        sessions = list(self.snapshot["sessions"].values())
        primary = next((s for s in sessions if s["kind"] == "primary"), {})
        session_id = primary.get("id")
        roles = ("reference", "trace")
        evidence = {role: self.used_evidence(role, session_id) for role in roles}
        frames = {role: self.chosen_frame(role, evidence[role]) for role in roles}
        for index, role in enumerate(roles, 2):
            self.story.append(PageBreak())
            self.chapter(index)
            if frames[role]:
                self.frame_preparation(frames[role], evidence[role])
            else:
                self.add(TEXT["no_material"])
        extra = {}
        for index, role in enumerate(roles, 4):
            self.story.append(PageBreak())
            self.chapter(index)
            extra[role] = self.crop_page(role, evidence[role])
        self.story.append(PageBreak())
        self.chapter(6)
        self.finding_table(session_id)
        self.story.append(PageBreak())
        self.chapter(7)
        self.conclusion(primary)
        self.field(TEXT["limitations"], primary.get("conclusion", {}).get("limitations"), empty=True)
        reviews = [s for s in sessions if s["kind"] == "review"]
        if reviews:
            self.add("Unabhängige Überprüfung", self.subheading)
            for review in reviews:
                self.field(TEXT["session"], review["id"])
                self.field(TEXT["examiner"], review["examiner"])
                if review["status"] != "complete":
                    self.add(TEXT["review_incomplete"])
                self.finding_table(review["id"])
                self.conclusion(review)
                self.field(TEXT["limitations"], review.get("conclusion", {}).get("limitations"))
        for role in roles:
            self.extra_evidence(role, session_id, frames[role], evidence[role], extra[role])
        self.story.append(PageBreak())
        self.chapter(8)
        self.attachment_table()
        self.story.append(PageBreak())
        self.chapter(9)
        self.software_description()
        document = SimpleDocTemplate(
            str(target), pagesize=A4, leftMargin=17 * mm, rightMargin=17 * mm,
            topMargin=16 * mm, bottomMargin=20 * mm, title=TITLE, author=self.snapshot["examiner"],
        )
        document.build(
            self.story, onFirstPage=self.page, onLaterPages=self.page,
            canvasmaker=partial(Canvas, initialFontName="FIC Vera", lang="de-CH"),
        )


def generate_pdf(
    root: Path, snapshot: dict, target: Path, *, outdated: bool = False, attachments=None,
) -> dict:
    """Erstellt einen PDF-Berichtsstand und liefert seine Herkunftsdaten."""
    target = Path(target)
    report = {
        "id": uuid4().hex,
        "case_revision": snapshot["revision"],
        "revision": snapshot["revision"],
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "template_version": REPORT_TEMPLATE_VERSION,
        "status": "superseded" if outdated else _status(snapshot),
        "path": str(target.resolve()),
        "mime": "application/pdf",
    }
    with NamedTemporaryFile(dir=target.parent, prefix=".bericht-", suffix=".pdf", delete=False) as staging:
        temporary = Path(staging.name)
    try:
        Report(Path(root), snapshot, report, attachments).build(temporary)
        report["size"] = temporary.stat().st_size
        with temporary.open("rb") as stream:
            checksum = file_digest(stream, "sha256")
        report["sha256"] = checksum.hexdigest()
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return report
