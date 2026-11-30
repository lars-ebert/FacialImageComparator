"""Fachliche Austauschmodelle und deterministische Vergleichshinweise."""

from datetime import datetime
from math import isfinite
from typing import Annotated, Any, Literal
from unicodedata import normalize

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

Role = Literal["trace", "reference"]
Visibility = Literal["visible", "partial", "hidden", "unchecked"]
Assessability = Literal["assessable", "limited", "not_assessable", "unchecked"]
FindingStatus = Literal["unreviewed", "reviewed", "review_required"]
Side = Literal["left", "right", "midline", "bilateral", "unknown"]


def check_rectangle(value: tuple[float, float, float, float]):
    x0, y0, x1, y1 = value
    if not all(map(isfinite, value)) or not (0 <= x0 < x1 and 0 <= y0 < y1):
        raise ValueError("Ungültiges Auswahlrechteck.")
    return value


Rectangle = Annotated[tuple[float, float, float, float], AfterValidator(check_rectangle)]


def zoned_timestamp(value: str) -> str:
    if datetime.fromisoformat(value).utcoffset() is None:
        raise ValueError("Ein Anwendungsereignis benötigt eine eindeutige Zeitzone.")
    return value


Timestamp = Annotated[str, AfterValidator(zoned_timestamp)]


class Record(BaseModel):
    model_config = ConfigDict(extra="allow", allow_inf_nan=False)


class Option(Record):
    id: str
    label: str


class Question(Option):
    definition: str
    help: str
    type: Literal["single", "multiple", "text", "number"]
    options: list[Option] = Field(default_factory=list)
    views: list[str] = Field(default_factory=list)
    required: bool = False
    unit: str | None = None
    reference: str | None = None
    synonyms: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_question(self):
        if len({row.id for row in self.options}) != len(self.options):
            raise ValueError("Doppelte Antwortkennungen.")
        if self.type in ("single", "multiple") and not self.options:
            raise ValueError("Die Auswahlfrage benötigt Antwortmöglichkeiten.")
        if self.type == "number" and not (self.unit and self.reference):
            raise ValueError("Die Zahlenfrage benötigt Einheit und Bezug.")
        return self


class CatalogRegion(Option):
    side: Side
    definition: str
    synonyms: list[str] = Field(default_factory=list)
    questions: list[Question]
    sources: list[str] = Field(default_factory=list)


class Catalog(Record):
    version: str
    label: str
    regions: list[CatalogRegion] = Field(min_length=1)
    sources: dict[str, str] = Field(default_factory=dict)
    scale: list[Option] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_ids(self):
        if len({row.id for row in self.regions}) != len(self.regions):
            raise ValueError("Doppelte Regionskennungen.")
        for region in self.regions:
            if len({row.id for row in region.questions}) != len(region.questions):
                raise ValueError("Doppelte Fragenkennungen in einer Gesichtsregion.")
        if len({row.id for row in self.scale}) != len(self.scale):
            raise ValueError("Doppelte Kennungen in der Bewertungsskala.")
        return self


class Entity(Record):
    id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


class Asset(Entity):
    path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: int = Field(ge=0, strict=True)
    mime: str
    omitted: bool = False


class Material(Entity):
    role: Role
    name: str
    kind: Literal["image", "video"]
    asset_id: str


class Frame(Entity):
    material_id: str
    asset_id: str
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    metadata: dict = Field(default_factory=dict)


class Face(Entity):
    frame_id: str
    rect: Rectangle
    method: str


class Region(Entity):
    frame_id: str
    face_id: str | None = None
    region_id: str
    rect: Rectangle | None = None
    method: str
    previous_id: str | None = None
    crop_asset_id: str | None = None
    mask_asset_id: str | None = None
    original_mask_asset_id: str | None = None
    landmarks_asset_id: str | None = None
    side_assignment: Side | None = None


class Finding(Entity):
    session_id: str
    role: Role
    region_id: str
    region_version_id: str | None = None
    frame_id: str | None = None
    answers: dict[str, Any] = Field(default_factory=dict)
    visibility: Visibility = "unchecked"
    assessability: Assessability = "unchecked"
    status: FindingStatus = "unreviewed"
    observations: str = ""
    limitations: str = ""
    view: dict = Field(default_factory=dict)
    supporting_frame_ids: list[str] = Field(default_factory=list)
    supporting_region_ids: list[str] = Field(default_factory=list)


class Comparison(Entity):
    session_id: str
    region_id: str
    question_id: str
    trace_finding_id: str | None = None
    reference_finding_id: str | None = None
    result: Literal["agreement", "explained_difference", "unexplained_difference",
                    "not_comparable", "pending"] = "pending"
    explanation: str = ""


class Session(Entity):
    examiner: str
    kind: Literal["primary", "review"]
    conclusion: dict = Field(default_factory=dict)
    status: Literal["draft", "complete"] = "draft"


class Report(Entity):
    asset_id: str
    case_revision: int = Field(ge=0)
    template_version: str
    created_at: Timestamp
    status: str


COLLECTIONS = {
    "assets": Asset, "materials": Material, "frames": Frame, "faces": Face, "regions": Region,
    "findings": Finding, "comparisons": Comparison, "sessions": Session, "reports": Report,
}


class CaseData(Record):
    schema_version: Literal[1]
    id: str
    number: str
    examiner: str
    created_at: Timestamp
    assignment: str = ""
    question: str = ""
    revision: int = Field(ge=0)
    catalog: Catalog
    assets: dict[str, Asset] = Field(default_factory=dict)
    materials: dict[str, Material] = Field(default_factory=dict)
    frames: dict[str, Frame] = Field(default_factory=dict)
    faces: dict[str, Face] = Field(default_factory=dict)
    regions: dict[str, Region] = Field(default_factory=dict)
    findings: dict[str, Finding] = Field(default_factory=dict)
    comparisons: dict[str, Comparison] = Field(default_factory=dict)
    sessions: dict[str, Session] = Field(default_factory=dict)
    reports: dict[str, Report] = Field(default_factory=dict)
    events: list[dict] = Field(default_factory=list)
    active_session_id: str
    settings: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_references(self):
        for group in COLLECTIONS:
            if any(key != row.id for key, row in getattr(self, group).items()):
                raise ValueError("Ein Datensatz hat eine widersprüchliche Kennung.")
        if self.active_session_id not in self.sessions:
            raise ValueError("Die aktive Untersuchungssitzung fehlt.")
        if len({normalize("NFC", row.path).casefold() for row in self.assets.values()}) != len(self.assets):
            raise ValueError("Mehrere Objekte verwenden denselben Dateipfad.")
        for material in self.materials.values():
            if material.asset_id not in self.assets:
                raise ValueError("Die Originaldatei eines Materials fehlt im Fall.")
        for frame in self.frames.values():
            if frame.material_id not in self.materials or frame.asset_id not in self.assets:
                raise ValueError("Die Herkunft eines Einzelbildes fehlt.")
        for face in self.faces.values():
            if face.frame_id not in self.frames:
                raise ValueError("Das Einzelbild zur Gesichtsauswahl fehlt.")
            self.check_bounds(face.frame_id, face.rect)
        regions = {region.id: region for region in self.catalog.regions}
        for region in self.regions.values():
            if region.frame_id not in self.frames or region.region_id not in regions:
                raise ValueError("Die Quelle oder Definition einer Gesichtsregion fehlt.")
            self.check_bounds(region.frame_id, region.rect)
            if region.face_id and (region.face_id not in self.faces
                                   or self.faces[region.face_id].frame_id != region.frame_id):
                raise ValueError("Das ausgewählte Gesicht gehört zu einem anderen Einzelbild.")
            if region.previous_id:
                previous = self.regions.get(region.previous_id)
                if previous is None or previous.id == region.id or previous.region_id != region.region_id:
                    raise ValueError("Ungültiger Bezug zur früheren Regionsversion.")
                previous_revision = getattr(previous, "revision", None)
                current_revision = getattr(region, "revision", None)
                if (type(previous_revision) is int and type(current_revision) is int
                        and previous_revision >= current_revision):
                    raise ValueError("Die frühere Regionsversion hat keine ältere Fallrevision.")
            self.check_assets(region.crop_asset_id, region.mask_asset_id, region.original_mask_asset_id,
                              region.landmarks_asset_id, getattr(region, "display_asset_id", None),
                              getattr(region, "model_output_asset_id", None))
        for finding in self.findings.values():
            if finding.session_id not in self.sessions or finding.region_id not in regions:
                raise ValueError("Sitzung oder Merkmalskatalog eines Befunds fehlt.")
            frame_ids = [finding.frame_id, *finding.supporting_frame_ids]
            for frame_id in filter(None, frame_ids):
                frame = self.frames.get(frame_id)
                if frame is None or self.materials[frame.material_id].role != finding.role:
                    raise ValueError("Ein Befund verweist auf ein materialfremdes Einzelbild.")
            if finding.region_version_id:
                region = self.regions.get(finding.region_version_id)
                if region is None or region.region_id != finding.region_id or region.frame_id != finding.frame_id:
                    raise ValueError("Ein Befund verweist auf eine abweichende Regionsversion.")
            for region_id in finding.supporting_region_ids:
                region = self.regions.get(region_id)
                if region is None or region.region_id != finding.region_id or region.frame_id not in frame_ids:
                    raise ValueError("Ein unterstützender Bildausschnitt passt nicht zum Befund.")
            self.check_assets(finding.view.get("asset_id"), finding.view.get("render_asset_id"))
        for comparison in self.comparisons.values():
            region = regions.get(comparison.region_id)
            if comparison.session_id not in self.sessions or region is None or not any(
                question.id == comparison.question_id for question in region.questions
            ):
                raise ValueError("Ein Vergleichsbefund verweist auf eine unbekannte Frage.")
            for role, finding_id in (("trace", comparison.trace_finding_id),
                                     ("reference", comparison.reference_finding_id)):
                if finding_id:
                    finding = self.findings.get(finding_id)
                    if (finding is None or finding.role != role or finding.session_id != comparison.session_id
                            or finding.region_id != comparison.region_id):
                        raise ValueError("Ein Vergleichsbefund verweist auf einen unpassenden Befund.")
        for report in self.reports.values():
            self.check_assets(report.asset_id)
        for event in self.events:
            zoned_timestamp(event["timestamp"])
        return self

    def check_assets(self, *identifiers):
        if any(value and value not in self.assets for value in identifiers):
            raise ValueError("Eine referenzierte Ergebnisdatei fehlt im Fall.")

    def check_bounds(self, frame_id, rect):
        if rect:
            frame = self.frames[frame_id]
            if rect[2] > frame.width or rect[3] > frame.height:
                raise ValueError("Das Auswahlrechteck reicht über das Einzelbild hinaus.")


def comparable_value(value, question):
    kind = question.get("type")
    if kind == "number":
        return value if type(value) in (int, float) and isfinite(value) else None
    options = {row["id"] for row in question.get("options", [])}
    if kind == "single" and isinstance(value, str) and value in options and value != "not_visible":
        return value
    if kind == "multiple" and isinstance(value, list) and value and all(
        isinstance(item, str) and item in options and item != "not_visible" for item in value
    ):
        return frozenset(value)
    return None


def comparison_hint(trace_finding, reference_finding, question) -> str:
    findings = (trace_finding or {}, reference_finding or {})
    if any(item.get("status") == "review_required" for item in findings):
        return "review"
    if any(item.get("assessability") not in ("assessable", "limited")
           or item.get("visibility") not in ("visible", "partial") for item in findings):
        return "insufficient"
    if any(item.get("status") != "reviewed" for item in findings):
        return "insufficient"
    left, right = (comparable_value(item.get("answers", {}).get(question["id"]), question) for item in findings)
    if left is None or right is None:
        return "insufficient"
    return "same" if left == right else "different"
