"""Lokaler Fallspeicher mit Einzel-Schreibinstanz und atomaren Dateiartefakten."""

import copy
import hashlib
import json
import os
import sqlite3
import stat
import tempfile
import threading
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath

from fic import __version__
from fic.domain import COLLECTIONS, CaseData
from fic.terms import load_catalog

DATABASE = "untersuchung.sqlite3"
SCHEMA_VERSION = 1
BLOCK_SIZE = 1024 * 1024
CASE_FIELDS = {"number", "examiner", "assignment", "question", "active_session_id", "settings"}


def new_id() -> str:
    return uuid.uuid4().hex


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def json_bytes(data) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def sha256_file(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def relative_path(value: str | Path) -> str:
    value = value.as_posix() if isinstance(value, Path) else value
    path = PurePosixPath(value)
    if (path.is_absolute() or not path.parts or path.as_posix() != value or "\\" in value
            or any(part in (".", "..") or PureWindowsPath(part).is_reserved()
                   or part.endswith((" ", ".")) or any(ord(c) < 32 or c in '<>:"|?*' for c in part)
                   for part in path.parts)):
        raise ValueError("Ungültiger relativer Dateipfad im Fall.")
    return value


def safe_path(root: Path, value: str | Path) -> Path:
    path = Path(root)
    for part in PurePosixPath(relative_path(value)).parts:
        path = path / part
        try:
            entry = path.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(entry.st_mode)
                or getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("Eine Dateiverknüpfung ist im Fallordner unzulässig.")
    return path


def write_asset(root: Path, relative: str | Path, content: bytes | Path, mime: str, **metadata) -> dict:
    """Ausgabe mit Hashwert und Grössenangabe veröffentlichen, ohne bestehende Bytes zu ersetzen."""
    name = relative_path(relative)
    target = safe_path(root, name)
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".tmp", delete=False) as output:
        temporary = Path(output.name)
        try:
            if isinstance(content, bytes):
                output.write(content)
                digest.update(content)
                size = len(content)
            else:
                with Path(content).open("rb") as source:
                    before = os.fstat(source.fileno())
                    for block in iter(lambda: source.read(BLOCK_SIZE), b""):
                        output.write(block)
                        digest.update(block)
                        size += len(block)
                    after = os.fstat(source.fileno())
                    if (size != before.st_size or before.st_size != after.st_size
                            or before.st_mtime_ns != after.st_mtime_ns):
                        raise ValueError("Die Quelldatei hat sich während der Übernahme verändert.")
            output.flush()
            os.fsync(output.fileno())
            output.close()
            os.link(temporary, target)
        finally:
            output.close()
            temporary.unlink(missing_ok=True)
    return {**metadata, "id": metadata.get("id") or new_id(), "path": name,
            "sha256": digest.hexdigest(), "size": size, "mime": mime}


def verify_assets(root: Path, assets: dict) -> list[str]:
    issues = []
    for asset in assets.values():
        try:
            path = safe_path(root, asset["path"])
            if asset.get("omitted") and not path.exists():
                continue
            if not path.is_file():
                issues.append(f"Datei fehlt: {asset['path']}")
            elif path.stat().st_size != asset["size"] or sha256_file(path) != asset["sha256"]:
                issues.append(f"Hashwert oder Dateigrösse weicht ab: {asset['path']}")
        except (ValueError, OSError):
            issues.append(f"Datei ist für die Integritätsprüfung nicht zugänglich: {asset['path']}")
    return issues


def validate_state(data):
    CaseData.model_validate(data)
    for asset in data["assets"].values():
        relative_path(asset["path"])


def matches_finding(finding, selector):
    support = {"frame_id": "supporting_frame_ids", "region_version_id": "supporting_region_ids"}
    return bool(selector) and all(
        finding.get(field) == value or value in finding.get(support.get(field), ())
        for field, value in selector.items()
    )


class CaseLock:
    def __init__(self, root):
        self.file = safe_path(root, ".untersuchung.fic-lock").open("a+b")
        self.file.seek(0, os.SEEK_END)
        if self.file.tell() == 0:
            self.file.write(b"0")
            self.file.flush()
        self.file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            self.file.close()
            raise ValueError("Der Fall ist bereits in einer anderen Sitzung geöffnet.") from error

    def close(self):
        self.file.close()


class CaseStore:
    def __init__(self, root: Path, initial: dict | None = None):
        self.root = Path(root).resolve()
        self._thread = threading.get_ident()
        self._connection = None
        db = safe_path(self.root, DATABASE)
        if initial is not None:
            validate_state(initial)
            self.root.mkdir(parents=True, exist_ok=True)
        elif not db.is_file():
            raise ValueError("In diesem Ordner befindet sich kein Fall.")
        self._lock = CaseLock(self.root)
        try:
            if initial is not None and db.exists():
                raise ValueError("In diesem Ordner befindet sich bereits ein Fall.")
            for suffix in ("-wal", "-shm", "-journal"):
                safe_path(self.root, DATABASE + suffix)
            self._connection = sqlite3.connect(db)
            self._connection.execute("PRAGMA journal_mode=WAL")
            self._connection.execute("PRAGMA synchronous=FULL")
            self._migrate(initial)
            row = self._connection.execute("SELECT data FROM current_case WHERE id = 1").fetchone()
            if row is None:
                raise ValueError("Der Fallspeicher enthält keine Untersuchung.")
            self.data = json.loads(row[0])
            validate_state(self.data)
        except BaseException:
            self.close()
            raise

    @classmethod
    def create(cls, root, number, examiner, catalog=None, **fields):
        if not number.strip() or not examiner.strip():
            raise ValueError("Fallnummer und untersuchende Fachperson sind erforderlich.")
        timestamp = now()
        session = new_id()
        initial = {
            "schema_version": SCHEMA_VERSION, "id": new_id(), "number": number, "examiner": examiner,
            "created_at": timestamp, "assignment": "", "question": "", "revision": 0,
            "catalog": catalog or load_catalog(), "active_session_id": session, "settings": {},
            **{group: {} for group in COLLECTIONS},
            "events": [{"id": new_id(), "revision": 0, "action": "create_case", "actor": examiner,
                        "session_id": session, "timestamp": timestamp, "changes": [],
                        "software_version": __version__}],
        }
        initial.update({key: value for key, value in fields.items() if key in ("assignment", "question", "settings")})
        initial["sessions"][session] = {
            "id": session, "examiner": examiner, "kind": "primary", "conclusion": {}, "status": "draft",
            "created_at": timestamp, "revision": 0,
        }
        return cls(root, initial)

    @classmethod
    def open(cls, root):
        return cls(root)

    @classmethod
    def restore(cls, root, snapshot):
        return cls(root, copy.deepcopy(snapshot))

    def _migrate(self, initial):
        connection = self._connection
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version == 0 and initial is not None:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute("CREATE TABLE current_case (id INTEGER PRIMARY KEY CHECK(id = 1), data TEXT NOT NULL)")
                connection.execute("CREATE TABLE history (revision INTEGER PRIMARY KEY, direction TEXT NOT NULL, "
                                   "related_revision INTEGER, changes TEXT NOT NULL)")
                connection.execute("INSERT INTO current_case VALUES (1, ?)", (json_bytes(initial).decode(),))
                connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
            version = SCHEMA_VERSION
        if version != SCHEMA_VERSION:
            raise ValueError("Die Version des Fallspeichers wird nicht unterstützt.")

    def snapshot(self) -> dict:
        self._check_writer()
        return copy.deepcopy(self.data)

    def close(self):
        if self._connection is not None:
            self._connection.close()
            self._connection = None
        self._lock.close()

    def _check_writer(self):
        if self._connection is None or threading.get_ident() != self._thread:
            raise RuntimeError("Schreibzugriff nur in der geöffneten Fallsitzung.")

    def put(self, collection, record, action=None, *, invalidate=None):
        return self.batch([(collection, record)], action=action, invalidate=invalidate)[0]

    def batch(self, records, *, action=None, invalidate=None):
        self._check_writer()
        state = self.snapshot()
        revision = state["revision"] + 1
        timestamp = now()
        effect = {}
        saved = []
        affected = set()
        for collection, record in records:
            if collection not in COLLECTIONS:
                raise ValueError("Unbekannte Datensatzgruppe.")
            item = copy.deepcopy(record)
            key = item.setdefault("id", new_id())
            previous = state[collection].get(key)
            if previous:
                if collection == "assets" and item != previous:
                    raise ValueError("Eine bestehende Ergebnisdatei kann nicht ersetzt werden.")
                if collection == "findings" and any(
                    previous.get(field) != item.get(field)
                    for field in ("session_id", "role", "region_id", "region_version_id", "frame_id")
                ):
                    raise ValueError("Bei einer neuen Befundgrundlage ist eine neue Kennung erforderlich.")
                if previous == item:
                    saved.append(previous)
                    continue
                if collection == "findings" and any(
                    previous.get(field) != item.get(field)
                    for field in ("answers", "visibility", "assessability", "status", "observations",
                                  "limitations", "supporting_frame_ids", "supporting_region_ids")
                ):
                    affected.add(key)
            item["created_at"] = (previous or {}).get("created_at") or item.get("created_at") or timestamp
            item["updated_at"] = timestamp
            item["revision"] = revision
            self._record_change(state, effect, collection, key, item)
            saved.append(item)
        if invalidate:
            selectors = [invalidate] if isinstance(invalidate, dict) else invalidate
            for key, finding in state["findings"].items():
                if finding.get("status") != "review_required" and any(
                    matches_finding(finding, selector) for selector in selectors
                ):
                    self._record_change(state, effect, "findings", key, {
                        **finding, "status": "review_required", "updated_at": timestamp, "revision": revision,
                    })
                    affected.add(key)
        for key, row in state["comparisons"].items():
            if not row.get("requires_review") and ({row.get("trace_finding_id"), row.get("reference_finding_id")} & affected):
                self._record_change(state, effect, "comparisons", key,
                                    {**row, "requires_review": True, "revision": revision, "updated_at": timestamp})
        if effect:
            self._persist(state, effect.values(), action or "save_records", timestamp)
        return saved

    def update_case(self, **fields):
        self._check_writer()
        if set(fields) - CASE_FIELDS:
            raise ValueError("Unbekannte Fallangabe.")
        state = self.snapshot()
        effect = {}
        for key, value in fields.items():
            if state.get(key) != value:
                self._record_change(state, effect, None, key, copy.deepcopy(value))
        if effect:
            self._persist(state, effect.values(), "update_case", now())

    @staticmethod
    def _record_change(state, effect, collection, key, value):
        records = state[collection] if collection else state
        change = effect.get((collection, key), {
            "collection": collection, "id": key, "before": records.get(key),
        })
        change["after"] = value
        effect[(collection, key)] = change
        if value is None:
            records.pop(key, None)
        else:
            records[key] = value

    def _persist(self, state, changes, action, timestamp, direction="forward", related=None):
        state["revision"] += 1
        changes = list(changes)
        session = state["sessions"].get(state["active_session_id"], {})
        state["events"].append({
            "id": new_id(), "timestamp": timestamp, "action": action, "revision": state["revision"],
            "actor": session.get("examiner", state["examiner"]), "session_id": state["active_session_id"],
            "software_version": __version__, "changes": changes, "related_revision": related,
        })
        validate_state(state)
        with self._connection:
            self._connection.execute("UPDATE current_case SET data = ? WHERE id = 1", (json_bytes(state).decode(),))
            self._connection.execute("INSERT INTO history VALUES (?, ?, ?, ?)",
                                     (state["revision"], direction, related, json_bytes(changes).decode()))
        self.data = state

    def _history(self):
        applied = []
        undone = []
        for revision, direction, _, changes in self._connection.execute(
            "SELECT revision, direction, related_revision, changes FROM history ORDER BY revision"
        ):
            if direction == "forward":
                applied.append((revision, changes))
                undone.clear()
            elif direction == "undo":
                undone.append(applied.pop())
            elif direction == "redo":
                applied.append(undone.pop())
        return applied, undone

    def _replay(self, is_undo):
        self._check_writer()
        applied, undone = self._history()
        stack = applied if is_undo else undone
        if not stack:
            return False
        revision, original = stack[-1]
        state = self.snapshot()
        effect = {}
        for change in json.loads(original):
            self._record_change(state, effect, change["collection"], change["id"],
                                change["before" if is_undo else "after"])
        direction = "undo" if is_undo else "redo"
        self._persist(state, effect.values(), direction, now(), direction, revision)
        return True

    def undo(self):
        return self._replay(True)

    def redo(self):
        return self._replay(False)

    def backup(self, destination: Path):
        self._check_writer()
        with closing(sqlite3.connect(destination)) as backup:
            self._connection.backup(backup)

    def verify(self):
        return verify_assets(self.root, self.data["assets"])
