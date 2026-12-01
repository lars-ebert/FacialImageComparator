"""Regelbasierte PDF-Berichte aus einem festgehaltenen Untersuchungsstand."""

from __future__ import annotations

from datetime import datetime, timezone
from functools import partial
from hashlib import file_digest, sha256
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4
from xml.sax.saxutils import escape
import json
import sys
from threading import Lock

import numpy as np
from PIL import __version__ as pillow_version
from PIL import Image as PillowImage, UnidentifiedImageError
from PySide6 import __version__ as pyside_version
from reportlab import Version as reportlab_version, __file__ as reportlab_file
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Image, LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

from . import __version__
from .domain import detailed_comparison_hint, feature_state
from .alignment import documented_reference
from .store import history_index, safe_path
from .terms import TITLE, format_number, format_time, label


TEMPLATE = json.loads(
    (Path(__file__).parent / "resources" / "report.de_CH.json").read_text(encoding="utf-8")
)
REPORT_TEMPLATE_VERSION = TEMPLATE["version"]
TEXT = TEMPLATE["labels"]
ROLES = ("trace", "reference")
_FONT_LOCK = Lock()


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
    def __init__(self, root: Path, snapshot: dict, metadata: dict):
        _fonts()
        self.root = root.resolve()
        self.snapshot = snapshot
        self.metadata = metadata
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

    def picture(self, asset_id, caption):
        asset = self.snapshot["assets"].get(asset_id)
        if not asset or asset.get("omitted"):
            return [self.paragraph(TEXT["missing_image"], self.small), self.paragraph(caption, self.small)]
        path = safe_path(self.root, asset["path"])
        if path.stat().st_size != asset["size"]:
            raise ValueError(f"Die Integritätsprüfung ist fehlgeschlagen ({asset['id']}).")
        data = path.read_bytes()
        if len(data) != asset["size"] or sha256(data).hexdigest() != asset["sha256"]:
            raise ValueError(f"Die Integritätsprüfung ist fehlgeschlagen ({asset['id']}).")
        try:
            with PillowImage.open(BytesIO(data)) as source:
                raster = source
                if source.mode.startswith("I;16"):
                    raster = PillowImage.fromarray((np.asarray(source, dtype=np.uint16) >> 8).astype(np.uint8))
                elif source.mode not in {"RGB", "RGBA", "L"}:
                    raster = source.convert("RGB")
                raster.thumbnail((1400, 1000), PillowImage.Resampling.NEAREST)
                width, height = raster.size
                target = BytesIO()
                raster.save(target, format="PNG")
        except (UnidentifiedImageError, PillowImage.DecompressionBombError, OSError):
            return [self.paragraph(TEXT["missing_image"], self.small), self.paragraph(caption, self.small)]
        target.seek(0)
        factor = min(78 * mm / width, 55 * mm / height)
        graphic = Image(target, width=width * factor, height=height * factor)
        graphic.hAlign = "LEFT"
        return [graphic, self.paragraph(caption, self.small)]

    def image_rows(self, pictures: dict):
        self.grouped_image_rows({None: pictures})

    def grouped_image_rows(self, groups):
        rows = []
        for pictures in groups.values():
            count = max(len(pictures[role]) for role in ROLES)
            rows.extend([pictures[role][index] if index < len(pictures[role]) else "" for role in ROLES]
                        for index in range(count))
        if rows:
            self.table([label("role", item) for item in ROLES], rows, [85, 85])

    def material(self):
        self.chapter(2)
        materials = self.snapshot["materials"]
        for item in sorted(materials.values(), key=_role):
            self.add(f"{label('role', item['role'])} · {item['name']}", self.subheading)
            asset = self.snapshot["assets"].get(item["asset_id"])
            self.field(TEXT["id"], item["id"])
            if asset:
                self.field(TEXT["hash"], asset["sha256"])
                if asset.get("omitted"):
                    self.add(TEXT["original_omitted"])
        if not materials:
            self.add(TEXT["no_material"])
        pictures = {role: [] for role in ROLES}
        frames = self.snapshot["frames"]
        for frame in frames.values():
            material, position = self.frame_parts(frame)
            kind = TEXT["original"] if material["kind"] == "image" else TEXT["frame"]
            title = f"{label('role', material['role'])} · {material['name']} · {kind}{position}"
            dimensions = f"{format_number(frame['width'])} × {format_number(frame['height'])}"
            caption = f"{title}\n{TEXT['image_size']} {dimensions} · {frame['id']}"
            pictures[material["role"]].append(self.picture(frame["asset_id"], caption))
        for item in materials.values():
            if item["kind"] == "image" and not any(f["material_id"] == item["id"] for f in frames.values()):
                caption = f"{label('role', item['role'])} · {item['name']} · {TEXT['original']}"
                pictures[item["role"]].append(self.picture(item["asset_id"], caption))
        self.image_rows(pictures)

    def preparation(self):
        self.chapter(4)
        reference = documented_reference(self.snapshot)
        if reference["method"] != "relative":
            self.field("Gemeinsamer Anzeigemassstab", "Auge–Kinn" if reference["method"] == "chin" else "Augenabstand")
            for role, value in reference["roles"].items():
                self.field(label("role", role), f"{format_number(round(value['length'], 3))} px · {value['frame_id']}")
        frames = self.snapshot["frames"]
        regions = self.snapshot["regions"]
        pictures = {region_id: {role: [] for role in ROLES} for region_id in self.regions}
        for frame in sorted(frames.values(), key=lambda entry: _role(self.frame_parts(entry)[0])):
            material, position = self.frame_parts(frame)
            metadata = frame.get("metadata", {})
            self.add(f"{label('role', material['role'])} · {material['name']}{position}", self.subheading)
            self.field(TEXT["id"], frame["id"])
            source_bits = metadata.get("source_bits") or metadata.get("source_bits_per_channel")
            bit_depth = metadata.get("bit_depth")
            if source_bits:
                self.field(TEXT["source_bits"], ", ".join(format_number(bit) for bit in source_bits))
            if bit_depth:
                self.field(TEXT["bit_depth"], format_number(bit_depth))
            self.field(TEXT["decoder"], metadata.get("decoder") or metadata.get("decoder_version"))
            for key, field_name in (("stream_index", "video_track"), ("pts", "presentation_timestamp")):
                if isinstance(metadata.get(key), int):
                    self.field(TEXT[field_name], format_number(metadata[key]))
            time_base = metadata.get("time_base")
            if isinstance(time_base, (tuple, list)):
                self.field(TEXT["time_base"], " / ".join(map(str, time_base)))
            capture_time = metadata.get("source_capture_time")
            if capture_time:
                offset = metadata.get("source_capture_offset") or TEXT["unknown_timezone"]
                self.field(TEXT["capture_time"], f"{capture_time} · {offset}")
        for item in sorted(
            regions.values(), key=lambda entry: _role(self.frame_parts(frames[entry["frame_id"]])[0]),
        ):
            frame = frames.get(item["frame_id"])
            if frame is None:
                continue
            material, position = self.frame_parts(frame)
            region = self.lookup_region(item["region_id"])
            side = label("side", item.get("side_assignment") or region.get("side", "unknown"))
            caption = f"{label('role', material['role'])} · {material['name']} · {region['label']} · {side}{position}"
            self.add(caption, self.subheading)
            self.field(TEXT["version"], item["id"])
            self.field(TEXT["previous"], item.get("previous_id"))
            for key in ("processing", "determination", "visibility", "assessability", "method"):
                if item.get(key):
                    self.field(TEXT.get(key, TEXT["determination"]), label(key, item[key]))
            self.field(TEXT["visibility_reason"], item.get("visibility_reason"))
            if item.get("rect") is not None:
                self.field(TEXT["rect"], "  /  ".join(format_number(round(v, 3)) for v in item["rect"]))
            self.field(TEXT["annotation"], item.get("annotations"))
            self.field(TEXT["original_mask"], item.get("original_mask_asset_id"))
            self.field(TEXT["mask"], item.get("mask_asset_id"))
            self.field(TEXT["landmarks"], item.get("landmarks_asset_id"))
            if item.get("crop_asset_id"):
                caption += f"\n{TEXT['crop']} · {TEXT['version']} {item['id']}"
                pictures[item["region_id"]][material["role"]].append(self.picture(item["crop_asset_id"], caption))
        if not regions:
            self.add(TEXT["no_regions"])
        self.grouped_image_rows(pictures)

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
            if key not in {"brightness", "contrast", "gamma", "grayscale", "rotation", "mirror", "original_mode"}:
                continue
            if isinstance(value, bool):
                text = TEXT["yes"] if value else TEXT["no"]
            elif isinstance(value, (int, float)):
                text = format_number(value)
            else:
                text = str(value)
            parameters.append(f"{TEXT[key]} {text}")
        return " · ".join(parameters)

    def findings(self, session_id):
        items = [f for f in self.snapshot["findings"].values() if f["session_id"] == session_id]
        if not items:
            self.add(TEXT["no_findings"])
        pictures = {region_id: {role: [] for role in ROLES} for region_id in self.regions}
        for item in sorted(items, key=_role):
            region = self.lookup_region(item["region_id"])
            heading = f"{label('role', item['role'])} · {region['label']}"
            self.add(heading, self.subheading)
            self.field(TEXT["id"], item["id"])
            self.field(TEXT["version"], item.get("region_version_id"))
            frame = self.snapshot["frames"].get(item.get("frame_id"))
            source = ""
            if frame:
                material, position = self.frame_parts(frame)
                source = f"{material['name']}{position}"
                self.field(TEXT["source"], f"{source} · {frame['id']}")
            self.field(TEXT["status"], label("finding_status", item.get("status", "unreviewed")))
            self.field(TEXT["visibility"], label("visibility", item.get("visibility", "unchecked")))
            self.field(TEXT["assessability"], label("assessability", item.get("assessability", "unchecked")))
            self.field(TEXT["visibility_reason"], item.get("visibility_reason"))
            values = self.finding_values(item)
            if values:
                self.add(values)
            self.field(TEXT["observation"], item.get("observations"))
            self.field(TEXT["limitations"], item.get("limitations"))
            self.field(TEXT["annotation"], item.get("annotations"))
            if item.get("supporting_frame_ids"):
                self.field(TEXT["supporting_frames"], "\n".join(item["supporting_frame_ids"]))
            supporting = item.get("supporting_region_ids", [])
            if supporting:
                self.field(TEXT["supporting_crops"], "\n".join(supporting))
            view = item.get("view") or {}
            self.field(TEXT["parameters"], self.view_parameters(view))
            view_asset = view.get("asset_id") or view.get("render_asset_id")
            if view_asset:
                version = self.snapshot["regions"].get(item.get("region_version_id"), {})
                side = version.get("side_assignment") or region.get("side", "unknown")
                treatment = TEXT["crop"] if view.get("original") else TEXT["edited"]
                caption = f"{heading} · {source} · {label('side', side)} · {treatment}\n{item['id']}"
                pictures[item["region_id"]][item["role"]].append(self.picture(view_asset, caption))
            for version_id in supporting:
                version = self.snapshot["regions"][version_id]
                asset_id = version.get("display_asset_id") or version.get("crop_asset_id")
                self.field(TEXT["parameters"], self.view_parameters(version.get("adjustments", {})))
                if asset_id:
                    material, position = self.frame_parts(self.snapshot["frames"][version["frame_id"]])
                    side = label("side", version.get("side_assignment") or region.get("side"))
                    treatment = TEXT["edited"] if version.get("adjustments") else TEXT["crop"]
                    caption = (
                        f"{heading} · {material['name']}{position} · {side}\n"
                        f"{TEXT['supporting_crops']} · {treatment} · {TEXT['version']} {version_id}"
                    )
                    pictures[item["region_id"]][item["role"]].append(self.picture(asset_id, caption))
        self.grouped_image_rows(pictures)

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

    def appendix(self):
        self.chapter(10)
        self.add(TEXT["coordinate_system"])
        self.add(TEXT["integrity"])
        self.add(TEXT["package_reference"])
        self.field(TEXT["event_count"], format_number(len(self.snapshot["events"])))
        rows = [
            [a["path"], a["sha256"], format_number(a["size"])] for a in self.snapshot["assets"].values()
        ]
        if rows:
            self.table([TEXT["asset"], TEXT["hash"], TEXT["bytes"]], rows, [65, 82, 23], padding=3)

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

    def build(self, target):
        self.add(TITLE, self.title)
        status = self.metadata["status"]
        self.add(label("report_status", status), self.warning)
        if status == "incomplete":
            self.add(label("report_status", "draft"), self.small)
        self.field(TEXT["number"], self.snapshot["number"], empty=True)
        self.field(TEXT["examiner"], self.snapshot["examiner"], empty=True)
        self.field(TEXT["report"], self.metadata["id"])
        self.field(TEXT["time"], format_time(self.metadata["created_at"]))
        self.field(TEXT["template"], REPORT_TEMPLATE_VERSION)
        self.field("Aktiver Arbeitsstand", format_number(history_index(self.snapshot["events"])[0]))
        sessions = list(self.snapshot["sessions"].values())
        primary = next((s for s in sessions if s["kind"] == "primary"), {})
        self.chapter(1)
        self.field(TEXT["assignment"], self.snapshot.get("assignment"), empty=True)
        self.field(TEXT["question"], self.snapshot.get("question"), empty=True)
        self.material()
        self.chapter(3)
        self.add(TEXT["methods"])
        self.add(TEXT["methods_models"])
        versions = [f"{TITLE} {__version__}", f"Python {sys.version.split()[0]}"]
        versions.extend([f"Pillow {pillow_version}", f"PySide6 {pyside_version}", f"ReportLab {reportlab_version}"])
        self.field(TEXT["software"], " · ".join(versions))
        catalog = self.snapshot["catalog"]
        self.field(TEXT["catalog"], f"{catalog.get('title') or catalog.get('label', '')} · {catalog['version']}")
        self.model_versions()
        self.preparation()
        self.chapter(5)
        self.findings(primary.get("id"))
        self.chapter(6)
        self.comparisons(primary.get("id"))
        self.chapter(7)
        self.conclusion(primary)
        self.chapter(8)
        self.field(TEXT["limitations"], primary.get("conclusion", {}).get("limitations"), empty=True)
        reviews = [s for s in sessions if s["kind"] == "review"]
        if reviews:
            self.chapter(9)
            for review in reviews:
                self.field(TEXT["session"], review["id"])
                self.field(TEXT["examiner"], review["examiner"])
                if review["status"] != "complete":
                    self.add(TEXT["review_incomplete"])
                self.findings(review["id"])
                self.comparisons(review["id"])
                self.conclusion(review)
                self.field(TEXT["limitations"], review.get("conclusion", {}).get("limitations"))
        self.appendix()
        document = SimpleDocTemplate(
            str(target), pagesize=A4, leftMargin=17 * mm, rightMargin=17 * mm,
            topMargin=16 * mm, bottomMargin=20 * mm, title=TITLE, author=self.snapshot["examiner"],
        )
        document.build(
            self.story, onFirstPage=self.page, onLaterPages=self.page,
            canvasmaker=partial(Canvas, initialFontName="FIC Vera", lang="de-CH"),
        )


def generate_pdf(
    root: Path, snapshot: dict, target: Path, *, outdated: bool = False,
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
        Report(Path(root), snapshot, report).build(temporary)
        report["size"] = temporary.stat().st_size
        with temporary.open("rb") as stream:
            checksum = file_digest(stream, "sha256")
        report["sha256"] = checksum.hexdigest()
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return report
