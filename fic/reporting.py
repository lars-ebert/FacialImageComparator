"""Versionierter Datenaustausch mit geprüften relativen Pfaden und Hashwerten."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import file_digest, sha256
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from unicodedata import normalize
from uuid import uuid4
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
import json
import os
import re
import shutil
import stat

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .domain import CaseData
from .alignment import documented_reference
from .pdf_report import REPORT_TEMPLATE_VERSION, generate_pdf
from .terms import label


SCHEMA_VERSION = "1.0.0"
DATA_FILE = "untersuchung.json"
CHECKSUM_FILE = "pruefsummen.json"
PDF_FILE = "bericht.pdf"
EVENTS_FILE = "bearbeitungsprotokoll.jsonl"
CATALOG_FILE = "konfiguration/merkmalskatalog.json"
SETTINGS_FILE = "konfiguration/einstellungen.json"
TEMPLATE_FILE = "konfiguration/berichtsvorlage.json"
SUPPORT_FILES = {EVENTS_FILE, CATALOG_FILE, SETTINGS_FILE, TEMPLATE_FILE}
ASSET_DIRECTORIES = {"originale", "vorbereitung", "bilder", "berichte"}
MAX_ARCHIVE_BYTES = 8 * 1024**3
MAX_FILE_BYTES = 4 * 1024**3
MAX_JSON_BYTES = 64 * 1024**2
MAX_FILE_COUNT = 20_000
BUFFER_BYTES = 1024**2
SHA_PATTERN = r"^[0-9a-f]{64}$"
WINDOWS_DEVICES = re.compile(r"^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])$")
UNSAFE_CHARACTERS = set('<>:"\\|?*')


class PackageError(ValueError):
    """Ein Untersuchungspaket ist unvollständig oder kann nicht geprüft werden."""


class FileEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    path: str = Field(min_length=1)
    sha256: str = Field(pattern=SHA_PATTERN)
    size: int = Field(ge=0, le=MAX_FILE_BYTES)
    mime: str = Field(min_length=1)
    kind: Literal["asset", "document", "configuration", "audit", "report"]
    asset_id: str | None = None


class OmittedVideo(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    asset_id: str
    material_id: str
    original_name: str
    path: str
    sha256: str = Field(pattern=SHA_PATTERN)
    size: int = Field(ge=0)
    mime: str


class ChecksumList(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal["1.0.0"]
    files: list[FileEntry] = Field(max_length=MAX_FILE_COUNT)


class PackageDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0.0"]
    locale: Literal["de_CH"]
    created_at: datetime
    snapshot: CaseData
    display: dict
    files: list[FileEntry] = Field(max_length=MAX_FILE_COUNT)
    omitted_assets: list[OmittedVideo] = Field(max_length=MAX_FILE_COUNT)


def _json_bytes(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _reject_dupes(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise PackageError("Eine JSON-Datei enthält einen mehrfach definierten Schlüssel.")
        result[key] = value
    return result


def _reject_constant(value):
    raise PackageError("Eine JSON-Datei enthält eine ungültige Zahl.")


def _parse_float(value):
    result = float(value)
    if not isfinite(result):
        _reject_constant(value)
    return result


def _parse_json(raw):
    try:
        return json.loads(
            raw.decode("utf-8"), object_pairs_hook=_reject_dupes,
            parse_constant=_reject_constant, parse_float=_parse_float,
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError, ValueError) as exc:
        if isinstance(exc, PackageError):
            raise
        raise PackageError("Eine JSON-Datei ist ungültig.") from exc


def _path_parts(name: str) -> tuple[str, ...]:
    if not isinstance(name, str) or len(name) > 1024:
        raise PackageError("Das Untersuchungspaket enthält einen unzulässigen Dateipfad.")
    parts = tuple(name.split("/"))
    for part in parts:
        if (
            part in {"", ".", ".."}
            or len(part) > 255
            or part[-1] in {".", " "}
            or any(ch in UNSAFE_CHARACTERS or ord(ch) < 32 or ord(ch) == 127 for ch in part)
            or WINDOWS_DEVICES.fullmatch(part.split(".")[0].rstrip(" ").upper())
        ):
            raise PackageError("Das Untersuchungspaket enthält einen unzulässigen Dateipfad.")
    return parts


def _portable_key(parts):
    return tuple(normalize("NFC", part).casefold() for part in parts)


def _check_names(names):
    all_files = set()
    all_directories = {}
    for name in names:
        raw = _path_parts(name)
        canonical = _portable_key(raw)
        if canonical in all_files or canonical in all_directories:
            raise PackageError("Das Untersuchungspaket enthält widersprüchliche Pfade.")
        all_files.add(canonical)
        for index in range(1, len(canonical)):
            prefix = canonical[:index]
            if prefix in all_files or all_directories.setdefault(prefix, raw[:index]) != raw[:index]:
                raise PackageError("Das Untersuchungspaket enthält widersprüchliche Pfade.")


def _no_link(path: Path):
    info = path.lstat()
    reparse_point = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & reparse_point:
        raise PackageError("Verknüpfungen sind im Untersuchungspaket unzulässig.")
    return info


def _regular(root, name):
    position = root
    for part in _path_parts(name):
        position /= part
        info = _no_link(position)
    if not stat.S_ISREG(info.st_mode):
        raise PackageError("Im Untersuchungspaket wurde eine gewöhnliche Datei erwartet.")
    return position


def _source_assets(snapshot):
    assets = dict(snapshot.get("archived_assets", {}))
    assets.update(snapshot["assets"])
    for own_id, asset in assets.items():
        path = asset["path"]
        parts = _path_parts(path)
        if own_id != asset["id"] or len(parts) < 2 or parts[0] not in ASSET_DIRECTORIES:
            raise PackageError("Eine Datei der Untersuchung hat eine ungültige Kennung oder einen ungültigen Pfad.")
    _check_names(asset["path"] for asset in assets.values())
    return assets


def _entry(path, checksum, size, mime, kind, asset_id=None):
    return {
        "path": path, "sha256": checksum, "size": size, "mime": mime, "kind": kind, "asset_id": asset_id,
    }


def _file_entry(path, content, mime, kind):
    return _entry(path, sha256(content).hexdigest(), len(content), mime, kind)


def _asset_entry(asset):
    return _entry(asset["path"], asset["sha256"], asset["size"], asset["mime"], "asset", asset["id"])


def _stream(source, entry, target=None):
    digest = sha256()
    written = 0
    while chunk := source.read(BUFFER_BYTES):
        written += len(chunk)
        if written > entry["size"] or written > MAX_FILE_BYTES:
            raise PackageError("Eine Datei überschreitet ihre deklarierte Grösse.")
        digest.update(chunk)
        if target is not None:
            target.write(chunk)
    if written != entry["size"] or digest.hexdigest() != entry["sha256"]:
        raise PackageError(f"Die Integritätsprüfung ist fehlgeschlagen ({entry['path']}).")


def _folder_inventory(root):
    sizes = {}
    for folder, dirs, files in os.walk(root, followlinks=False):
        for directory in dirs:
            directory_path = Path(folder) / directory
            if not stat.S_ISDIR(_no_link(directory_path).st_mode):
                raise PackageError("Das Untersuchungspaket enthält einen ungültigen Ordner.")
            _path_parts(directory_path.relative_to(root).as_posix())
        for filename in files:
            path = Path(folder) / filename
            info = _no_link(path)
            if not stat.S_ISREG(info.st_mode):
                raise PackageError("Das Untersuchungspaket enthält eine unzulässige Datei.")
            sizes[path.relative_to(root).as_posix()] = info.st_size
            if len(sizes) > MAX_FILE_COUNT:
                raise PackageError("Das Untersuchungspaket enthält zu viele Dateien.")
    return sizes


def _zip_inventory(archive):
    sizes = {}
    for info in archive.infolist():
        mode = stat.S_IFMT(info.external_attr >> 16)
        if (
            info.orig_filename != info.filename
            or info.filename in sizes
            or info.is_dir()
            or mode not in {0, stat.S_IFREG}
            or info.flag_bits & 1
            or info.compress_type not in {ZIP_STORED, ZIP_DEFLATED}
        ):
            raise PackageError("Das Archiv enthält eine unzulässige oder mehrfach vorhandene Datei.")
        sizes[info.filename] = info.file_size
        if len(sizes) > MAX_FILE_COUNT:
            raise PackageError("Das Untersuchungspaket enthält zu viele Dateien.")
    return sizes


def _read_sidecar(archive, checksum_path):
    if not checksum_path.exists() and not checksum_path.is_symlink():
        return
    if not stat.S_ISREG(_no_link(checksum_path).st_mode) or checksum_path.stat().st_size > 1024:
        raise PackageError("Der externe Archivhash ist ungültig.")
    try:
        content = checksum_path.read_text(encoding="utf-8")
    except UnicodeError as exc:
        raise PackageError("Der externe Archivhash ist ungültig.") from exc
    match = re.fullmatch(r"([0-9a-f]{64})  ([^\r\n]+)\n?", content)
    if not match or match.group(2) != archive.name:
        raise PackageError("Der externe Archivhash ist ungültig.")
    with archive.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != match.group(1):
            raise PackageError("Der externe Archivhash stimmt nicht mit dem Archiv überein.")


@contextmanager
def _inventory(source):
    source = Path(source)
    info = _no_link(source)
    if stat.S_ISDIR(info.st_mode) or (stat.S_ISREG(info.st_mode) and source.name == DATA_FILE):
        directory = source if stat.S_ISDIR(info.st_mode) else source.parent
        _no_link(directory)
        sizes = _folder_inventory(directory)
        yield sizes, lambda name: _regular(directory, name).open("rb")
    elif stat.S_ISREG(info.st_mode) and source.suffix.lower() == ".zip":
        if info.st_size > MAX_ARCHIVE_BYTES:
            raise PackageError("Das Archiv überschreitet die zulässige Grösse.")
        _read_sidecar(source, source.with_name(source.name + ".sha256"))
        with ZipFile(source) as archive:
            yield _zip_inventory(archive), archive.open
    else:
        raise PackageError("Wählen Sie eine ZIP-Datei oder den Ordner mit «untersuchung.json».")


def _json_from(open_file, sizes, name):
    if not 0 < sizes.get(name, 0) <= MAX_JSON_BYTES:
        raise PackageError(f"Die Datei «{name}» fehlt oder überschreitet die zulässige Grösse.")
    with open_file(name) as stream:
        raw = stream.read(MAX_JSON_BYTES + 1)
    if len(raw) != sizes[name]:
        raise PackageError(f"Die Grösse der Datei «{name}» stimmt nicht.")
    return _parse_json(raw)


def _map_files(entries):
    entries = list(entries)
    _check_names(entry["path"] for entry in entries)
    return {entry["path"]: entry for entry in entries}


def _check_relations(snapshot):
    assets = snapshot["assets"]
    questions = {
        region["id"]: {q["id"]: q for q in region["questions"]}
        for region in snapshot["catalog"]["regions"]
    }

    def require(condition):
        if not condition:
            raise PackageError("Das Untersuchungspaket enthält widersprüchliche Herkunftsangaben oder Kennungen.")

    def has_asset(asset_id):
        return asset_id in assets and not assets[asset_id].get("omitted", False)

    def require_artifacts(record):
        for key, value in record.items():
            if key.endswith("_asset_id") and value is not None:
                require(isinstance(value, str) and has_asset(value))

    for material in snapshot["materials"].values():
        if assets[material["asset_id"]].get("omitted", False):
            require(material["kind"] == "video")
    for group in ("frames", "faces", "regions", "findings"):
        for item in snapshot[group].values():
            require_artifacts(item)
    for frame in snapshot["frames"].values():
        require(has_asset(frame["asset_id"]))
    for finding in snapshot["findings"].values():
        region = questions[finding["region_id"]]
        for question_id, value in finding.get("answers", {}).items():
            require(question_id in region)
            question = region[question_id]
            option_ids = {option["id"] for option in question.get("options", [])}
            if value in (None, "", []):
                continue
            if question["type"] == "single":
                require(isinstance(value, str) and value in option_ids)
            elif question["type"] == "multiple":
                require(isinstance(value, list) and all(isinstance(v, str) and v in option_ids for v in value))
            elif question["type"] == "number":
                require(type(value) is int or (type(value) is float and isfinite(value)))
            else:
                require(isinstance(value, str))
        view = finding.get("view") or {}
        for key in ("asset_id", "render_asset_id"):
            if view.get(key) is not None:
                require(isinstance(view[key], str) and has_asset(view[key]))
    for report in snapshot["reports"].values():
        require(has_asset(report["asset_id"]) and assets[report["asset_id"]]["mime"] == "application/pdf")


def _check_snapshot_shape(snapshot):
    required = {
        "assets", "materials", "frames", "faces", "regions", "findings", "comparisons",
        "sessions", "reports", "events", "catalog", "settings", "created_at",
    }
    if not required <= snapshot.keys():
        raise PackageError("Der festgehaltene Untersuchungsstand ist unvollständig.")
    stamps = [snapshot["created_at"]]
    stamps.extend(event.get("timestamp") for event in snapshot["events"])
    stamps.extend(report["created_at"] for report in snapshot["reports"].values())
    try:
        if any(datetime.fromisoformat(stamp).tzinfo is None for stamp in stamps):
            raise ValueError()
    except (ValueError, TypeError) as exc:
        raise PackageError("Eine protokollierte Zeitangabe ist ungültig oder enthält keine Zeitzone.") from exc


def _envelope(open_file, sizes):
    raw_manifest = _json_from(open_file, sizes, CHECKSUM_FILE)
    raw_document = _json_from(open_file, sizes, DATA_FILE)
    try:
        checksums = ChecksumList.model_validate(raw_manifest)
        document = PackageDocument.model_validate_json(_json_bytes(raw_document), strict=True)
    except (ValidationError, TypeError, UnicodeError) as exc:
        raise PackageError("Das Schema des Untersuchungspakets ist ungültig oder wird nicht unterstützt.") from exc
    if document.created_at.tzinfo is None:
        raise PackageError("Das Untersuchungspaket enthält eine Erstellungszeit ohne Zeitzone.")
    manifest = _map_files(item.model_dump() for item in checksums.files)
    declared = _map_files(item.model_dump() for item in document.files)
    if manifest.keys() != (sizes.keys() - {CHECKSUM_FILE}) or declared != {
        key: value for key, value in manifest.items() if key != DATA_FILE
    }:
        raise PackageError("Dateiliste und Prüfsummenliste stimmen nicht überein.")
    if manifest.get(DATA_FILE, {}).get("kind") != "document":
        raise PackageError("Die Untersuchungsdaten fehlen in der Prüfsummenliste.")
    if any(entry["size"] != sizes[path] for path, entry in manifest.items()):
        raise PackageError("Dateigrössen und Prüfsummenliste stimmen nicht überein.")
    snapshot = raw_document["snapshot"]
    _check_snapshot_shape(snapshot)
    from .store import history_index
    try:
        history_index(snapshot["events"])
    except (KeyError, TypeError, ValueError) as exc:
        raise PackageError("Die protokollierten Arbeitsstände sind ungültig.") from exc
    assets = _source_assets(snapshot)
    omitted = {item.asset_id: item.model_dump() for item in document.omitted_assets}
    if len(omitted) != len(document.omitted_assets):
        raise PackageError("Die Liste der ausgelassenen Originalvideos enthält doppelte Kennungen.")
    expected_omitted = _omissions(snapshot)
    if omitted != expected_omitted:
        raise PackageError("Die Liste der ausgelassenen Originalvideos stimmt nicht mit der Untersuchung überein.")
    expected_assets = {asset["path"]: _asset_entry(asset) for asset in assets.values() if asset["id"] not in omitted}
    manifest_assets = {path: entry for path, entry in declared.items() if entry["kind"] == "asset"}
    if expected_assets != manifest_assets:
        raise PackageError("Die Dateiobjekte der Untersuchung stimmen nicht mit der Prüfsummenliste überein.")
    support = {path: entry for path, entry in declared.items() if entry["kind"] != "asset"}
    for path, entry in support.items():
        expected_kind = "report" if path == PDF_FILE else "audit" if path == EVENTS_FILE else "configuration"
        if path not in SUPPORT_FILES | {PDF_FILE} or entry["asset_id"] is not None or entry["kind"] != expected_kind:
            raise PackageError("Das Untersuchungspaket enthält unerwartete Begleitdateien.")
    if not SUPPORT_FILES <= support.keys():
        raise PackageError("Eine Begleitdatei des Untersuchungspakets fehlt.")
    for path, expected in ((CATALOG_FILE, snapshot["catalog"]), (SETTINGS_FILE, snapshot["settings"])):
        if _json_from(open_file, sizes, path) != expected:
            raise PackageError("Konfiguration und Untersuchungsdaten stimmen nicht überein.")
    with open_file(EVENTS_FILE) as audit:
        for event in snapshot["events"]:
            line = audit.readline(MAX_JSON_BYTES + 1)
            if not line or len(line) > MAX_JSON_BYTES or _parse_json(line) != event:
                raise PackageError("Bearbeitungsprotokoll und Untersuchungsdaten stimmen nicht überein.")
        if audit.read(1):
            raise PackageError("Bearbeitungsprotokoll und Untersuchungsdaten stimmen nicht überein.")
    if PDF_FILE in support and not any(
        support[PDF_FILE]["sha256"] == assets[report["asset_id"]]["sha256"]
        and support[PDF_FILE]["size"] == assets[report["asset_id"]]["size"]
        for report in snapshot["reports"].values()
    ):
        raise PackageError("Der Berichtsstand stimmt nicht mit der PDF-Datei überein.")
    _check_relations(snapshot)
    return snapshot, manifest


def _read_package(source, staging=None):
    try:
        with _inventory(source) as (sizes, open_file):
            _check_names(sizes)
            if sum(sizes.values()) > MAX_ARCHIVE_BYTES or any(size > MAX_FILE_BYTES for size in sizes.values()):
                raise PackageError("Das Untersuchungspaket überschreitet die zulässige Entpackgrösse.")
            if staging is not None and shutil.disk_usage(staging).free < sum(sizes.values()):
                raise PackageError("Der freie Speicherplatz genügt für den Import nicht.")
            snapshot, entries = _envelope(open_file, sizes)
            for path, entry in entries.items():
                with open_file(path) as stream:
                    if staging is None or entry["kind"] != "asset":
                        _stream(stream, entry)
                    else:
                        destination = staging.joinpath(*_path_parts(path))
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        with destination.open("xb") as output:
                            _stream(stream, entry, output)
            return snapshot
    except PackageError:
        raise
    except (BadZipFile, OSError, RuntimeError, NotImplementedError, EOFError) as exc:
        raise PackageError("Das Untersuchungspaket konnte nicht vollständig gelesen oder geprüft werden.") from exc


def _occupancy(target):
    if target.exists() or target.is_symlink():
        info = _no_link(target)
        if not stat.S_ISDIR(info.st_mode) or any(target.iterdir()):
            raise PackageError("Wählen Sie für den Import oder Export einen leeren Zielordner.")
        return True
    return False


def _publish(staging, target):
    if _occupancy(target):
        target.rmdir()
    staging.rename(target)


def verify_package(source: Path) -> dict:
    """Prüft Schema, Dateistruktur, Zuordnung und Hashwerte eines Pakets."""
    return _read_package(source)


def import_package(source: Path, target_dir: Path) -> dict:
    """Übernimmt geprüfte Dateiobjekte atomar und liefert den SQLite-Importstand."""
    target = Path(target_dir)
    _occupancy(target)
    _no_link(target.parent)
    with TemporaryDirectory(prefix=".untersuchung-import-", dir=target.parent) as temp:
        staging = Path(temp) / "daten"
        staging.mkdir()
        snapshot = _read_package(source, staging)
        _publish(staging, target)
    return snapshot


def _omissions(snapshot):
    by_asset = {}
    for material in snapshot["materials"].values():
        if material["kind"] == "video":
            by_asset.setdefault(material["asset_id"], []).append(material)
    result = {}
    for asset in snapshot["assets"].values():
        if not asset.get("omitted", False):
            continue
        videos = by_asset.get(asset["id"], [])
        if len(videos) != 1:
            raise PackageError("Nur eindeutig zugeordnete Originalvideos können ausgelassen werden.")
        material = videos[0]
        result[asset["id"]] = {
            "asset_id": asset["id"], "material_id": material["id"], "original_name": material["name"],
            "path": asset["path"], "sha256": asset["sha256"], "size": asset["size"], "mime": asset["mime"],
        }
    return result


def report_is_current(report: dict, snapshot: dict) -> bool:
    """Ein weiterer Bericht ändert den untersuchten Sachstand nicht."""
    revision = report["case_revision"]
    if revision > snapshot["revision"]:
        return False
    for event in snapshot["events"]:
        if (event.get("revision", 0) <= revision or event.get("history_kind") == "audit"
                or event.get("action") in {"navigation", "synchronization", "alignment_guides", "tree_visibility", "selection"}):
            continue
        changes = event.get("changes", [])
        if not changes or any(
            change.get("collection") not in {"reports", "assets"}
            or (change.get("collection") == "assets"
                and (change.get("after") or {}).get("mime") != "application/pdf")
            for change in changes
        ):
            return False
    return True


def _display(snapshot):
    regions = {region["id"]: region for region in snapshot["catalog"]["regions"]}
    display = {
        "catalog_version": snapshot["catalog"]["version"],
        "materials": {},
        "regions": {},
        "findings": {},
        "comparisons": {},
        "sessions": {},
        "reports": {},
    }
    for item in snapshot["materials"].values():
        display["materials"][item["id"]] = {"role": label("role", item["role"])}
    for item in snapshot["regions"].values():
        region = regions[item["region_id"]]
        formatted = {"region": region["label"], "side": label("side", item.get("side_assignment") or region["side"])}
        for key in ("method", "visibility", "assessability", "determination", "processing"):
            if item.get(key):
                formatted[key] = label(key, item[key])
        display["regions"][item["id"]] = formatted
    for item in snapshot["findings"].values():
        region = regions[item["region_id"]]
        questions = {question["id"]: question for question in region["questions"]}
        answers = {}
        for question_id, value in item.get("answers", {}).items():
            question = questions[question_id]
            options = {option["id"]: option["label"] for option in question.get("options", [])}
            translated = value
            if options and isinstance(value, list):
                translated = [options[option] for option in value]
            elif options and isinstance(value, str) and value and question["type"] == "single":
                translated = options[value]
            answers[question_id] = {"label": question["label"], "value": translated}
        display["findings"][item["id"]] = {
            "role": label("role", item["role"]),
            "region": region["label"], "visibility": label("visibility", item.get("visibility", "unchecked")),
            "assessability": label("assessability", item.get("assessability", "unchecked")),
            "status": label("finding_status", item.get("status", "unreviewed")), "answers": answers,
        }
    for item in snapshot["comparisons"].values():
        region = regions[item["region_id"]]
        question = next(q for q in region["questions"] if q["id"] == item["question_id"])
        display["comparisons"][item["id"]] = {
            "region": region["label"], "question": question["label"],
            "result": label("comparison_result", item.get("result", "pending")),
        }
    for item in snapshot["sessions"].values():
        display["sessions"][item["id"]] = {
            "kind": label("session_kind", item["kind"]), "status": label("session_status", item.get("status", "draft")),
        }
    for item in snapshot["reports"].values():
        status = item["status"] if report_is_current(item, snapshot) else "superseded"
        display["reports"][item["id"]] = {"status": label("report_status", status)}
    display["normalization"] = documented_reference(snapshot)
    return display


def _write_file(staging, relative, content, mime, kind):
    path = staging.joinpath(*_path_parts(relative))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return _file_entry(relative, content, mime, kind)


def _prepare_export(root, snapshot, staging, include_original_videos, pdf):
    frozen = deepcopy(snapshot)
    from .store import historical_assets
    archived = {key: asset for key, asset in historical_assets(frozen).items() if key not in frozen["assets"]}
    if archived:
        available = {}
        unavailable = {}
        for key, asset in archived.items():
            try:
                _regular(root, asset["path"])
            except FileNotFoundError:
                unavailable[key] = asset
            else:
                available[key] = asset
        if available:
            frozen["archived_assets"] = available
        else:
            frozen.pop("archived_assets", None)
        if unavailable:
            frozen["unavailable_history_assets"] = unavailable
    try:
        CaseData.model_validate(frozen)
    except ValidationError as exc:
        raise PackageError("Der Untersuchungsstand entspricht dem Exportschema nicht.") from exc
    _check_snapshot_shape(frozen)
    assets = _source_assets(frozen)
    if not include_original_videos:
        for item in frozen["materials"].values():
            if item["kind"] == "video":
                assets[item["asset_id"]]["omitted"] = True
    omissions = _omissions(frozen)
    _check_relations(frozen)
    entries = []
    for asset in assets.values():
        if asset["id"] in omissions:
            continue
        entry = _asset_entry(asset)
        if entry["size"] > MAX_FILE_BYTES:
            raise PackageError("Eine Datei überschreitet die zulässige Grösse.")
        destination = staging.joinpath(*_path_parts(entry["path"]))
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            source = _regular(root, entry["path"])
            with source.open("rb") as stream, destination.open("xb") as target:
                _stream(stream, entry, target)
        except OSError as exc:
            raise PackageError(f"Eine gespeicherte Datei konnte nicht gelesen werden ({entry['path']}).") from exc
        entries.append(entry)
    audit = "\n".join(json.dumps(event, ensure_ascii=False, allow_nan=False, sort_keys=True) for event in frozen["events"])
    if audit:
        audit += "\n"
    template = Path(__file__).parent / "resources" / "report.de_CH.json"
    entries.extend([
        _write_file(staging, EVENTS_FILE, audit.encode("utf-8"), "application/x-ndjson", "audit"),
        _write_file(staging, CATALOG_FILE, _json_bytes(frozen["catalog"]), "application/json", "configuration"),
        _write_file(staging, SETTINGS_FILE, _json_bytes(frozen["settings"]), "application/json", "configuration"),
        _write_file(staging, TEMPLATE_FILE, template.read_bytes(), "application/json", "configuration"),
    ])
    if pdf:
        report = next(
            (record for record in reversed(list(frozen["reports"].values()))
             if report_is_current(record, frozen) and record["template_version"] == REPORT_TEMPLATE_VERSION
             and record["status"] != "superseded"
             and record.get("attachment_digest") == _attachment_digest(entries, record["asset_id"])),
            None,
        )
        if report:
            asset = assets[report["asset_id"]]
            shutil.copyfile(staging / asset["path"], staging / PDF_FILE)
            entries.append(_entry(PDF_FILE, asset["sha256"], asset["size"], "application/pdf", "report"))
        else:
            fresh = generate_pdf(staging, frozen, staging / PDF_FILE, attachments=entries)
            asset_id = uuid4().hex
            relative = f"berichte/{fresh['id']}.pdf"
            destination = staging / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(staging / PDF_FILE, destination)
            asset = {"id": asset_id, "path": relative, "sha256": fresh["sha256"],
                     "size": fresh["size"], "mime": "application/pdf"}
            assets[asset_id] = asset
            frozen["assets"][asset_id] = asset
            frozen["reports"][fresh["id"]] = {
                "id": fresh["id"], "asset_id": asset_id, "case_revision": fresh["case_revision"],
                "created_at": fresh["created_at"], "template_version": fresh["template_version"], "status": fresh["status"],
                "attachment_digest": _attachment_digest(entries),
            }
            entries.append(_asset_entry(asset))
            entries.append(_entry(PDF_FILE, fresh["sha256"], fresh["size"], "application/pdf", "report"))
    document = {
        "schema_version": SCHEMA_VERSION, "locale": "de_CH",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "snapshot": frozen, "display": _display(frozen), "files": entries, "omitted_assets": list(omissions.values()),
    }
    try:
        PackageDocument.model_validate(document)
    except ValidationError as exc:
        raise PackageError("Der Untersuchungsstand entspricht dem Exportschema nicht.") from exc
    entries = [*entries, _write_file(staging, DATA_FILE, _json_bytes(document), "application/json", "document")]
    checksum_bytes = _json_bytes({"schema_version": SCHEMA_VERSION, "files": entries})
    (staging / CHECKSUM_FILE).write_bytes(checksum_bytes)
    if (
        len(entries) + 1 > MAX_FILE_COUNT
        or len(checksum_bytes) > MAX_JSON_BYTES
        or (staging / DATA_FILE).stat().st_size > MAX_JSON_BYTES
        or sum(entry["size"] for entry in entries) + len(checksum_bytes) > MAX_ARCHIVE_BYTES
    ):
        raise PackageError("Der Untersuchungsstand überschreitet die zulässige Paketgrösse.")


def _attachment_digest(entries, report_asset_id=None):
    inventory = sorted((entry["path"], entry["sha256"]) for entry in entries
                       if report_asset_id is None or entry.get("asset_id") != report_asset_id)
    return sha256(_json_bytes(inventory)).hexdigest()


def export_data(root: Path, snapshot: dict, target_dir: Path, *, include_original_videos: bool = True) -> Path:
    """Schreibt Untersuchungsdaten als UTF-8-JSON und zugehörige Dateien."""
    target = Path(target_dir)
    _occupancy(target)
    with TemporaryDirectory(prefix=".untersuchung-export-", dir=target.parent) as temp:
        staging = Path(temp) / "daten"
        staging.mkdir()
        _prepare_export(Path(root), snapshot, staging, include_original_videos, pdf=False)
        _publish(staging, target)
    return target / DATA_FILE


def export_package(root: Path, snapshot: dict, target: Path, *, include_original_videos: bool = True) -> Path:
    """Schreibt ein vollständiges ZIP und legt dessen SHA-256 daneben ab."""
    target = Path(target)
    target_sidecar = target.with_name(target.name + ".sha256")
    for destination in (target, target_sidecar):
        if destination.exists() or destination.is_symlink():
            if not stat.S_ISREG(_no_link(destination).st_mode):
                raise PackageError("Der Zielpfad ist keine gewöhnliche Datei.")
    with TemporaryDirectory(prefix=".untersuchung-export-", dir=target.parent) as temp:
        temporary = Path(temp)
        staging = temporary / "daten"
        staging.mkdir()
        _prepare_export(Path(root), snapshot, staging, include_original_videos, pdf=True)
        archive_path = temporary / "untersuchung.zip"
        with ZipFile(archive_path, mode="x", compression=ZIP_DEFLATED, compresslevel=4, allowZip64=True) as archive:
            for name in sorted(_folder_inventory(staging)):
                path = staging / name
                compression = ZIP_DEFLATED if path.suffix in {".json", ".jsonl", ".txt"} else ZIP_STORED
                archive.write(path, arcname=name, compress_type=compression)
        if archive_path.stat().st_size > MAX_ARCHIVE_BYTES:
            raise PackageError("Das Archiv überschreitet die zulässige Grösse.")
        with archive_path.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
        sidecar = temporary / "untersuchung.sha256"
        sidecar.write_text(f"{digest}  {target.name}\n", encoding="utf-8")
        archive_path.replace(target)
        sidecar.replace(target_sidecar)
    return target
