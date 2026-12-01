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
SCHEMA_VERSION = 2
BLOCK_SIZE = 1024 * 1024
CASE_FIELDS = {"number", "examiner", "assignment", "question", "active_session_id", "settings"}


def new_id() -> str:
    return uuid.uuid4().hex


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def json_bytes(data) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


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


def history_index(events):
    active, parents, redo = 0, {0: None}, []
    latest = -1
    for event in events:
        revision = event["revision"]
        if type(revision) is not int or revision <= latest:
            raise ValueError("Die Reihenfolge der protokollierten Arbeitsschritte ist ungültig.")
        latest = revision
        if revision == 0:
            continue
        kind = event.get("history_kind", event["action"])
        if kind == "audit":
            continue
        if kind == "undo":
            redo.append(active)
            active = event.get("target_state", parents.get(active, 0))
        elif kind == "redo":
            previous = redo.pop() if redo else active
            active = event.get("target_state", previous)
        elif kind == "jump":
            active = event["target_state"]
            redo.clear()
        else:
            parent = event.get("parent_state", active)
            if parent not in parents:
                raise ValueError("Der Vorgänger des protokollierten Arbeitsstands fehlt.")
            parents[revision] = parent
            active = revision
            redo.clear()
        if active not in parents:
            raise ValueError("Der protokollierte Arbeitsstand fehlt.")
    return active, parents, redo


def historical_assets(snapshot):
    assets = dict(snapshot.get("archived_assets", {}))
    assets.update(snapshot["assets"])
    for event in snapshot["events"]:
        for change in event.get("changes", []):
            if change.get("collection") == "assets":
                for value in (change.get("before"), change.get("after")):
                    if value:
                        assets.setdefault(value["id"], value)
    return assets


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
        if not number.strip():
            raise ValueError("Die Fallnummer ist erforderlich.")
        timestamp = now()
        session = new_id()
        initial = {
            "schema_version": 1, "id": new_id(), "number": number, "examiner": examiner,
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
        if version == 1:
            with connection:
                connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            version = SCHEMA_VERSION
        if version != SCHEMA_VERSION:
            raise ValueError("Die Version des Fallspeichers wird nicht unterstützt.")
        exists = connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'journal'").fetchone()
        if not exists:
            state = json.loads(connection.execute("SELECT data FROM current_case WHERE id = 1").fetchone()[0])
            active, _, _ = history_index(state["events"])
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute("CREATE TABLE journal (revision INTEGER PRIMARY KEY, event TEXT NOT NULL)")
                connection.execute("CREATE TABLE working_state (id INTEGER PRIMARY KEY CHECK(id = 1), active_state INTEGER NOT NULL)")
                connection.executemany("INSERT INTO journal VALUES (?, ?)", (
                    (event["revision"], json_bytes(event).decode()) for event in state["events"]
                ))
                connection.execute("INSERT INTO working_state VALUES (1, ?)", (active,))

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

    def batch(self, records, *, action=None, invalidate=None, fields=None):
        self._check_writer()
        state = self.snapshot()
        revision = state["revision"] + 1
        timestamp = now()
        effect = {}
        saved = []
        affected = set()
        if fields and set(fields) - CASE_FIELDS:
            raise ValueError("Unbekannte Fallangabe.")
        if "number" in (fields or {}) and not fields["number"].strip():
            raise ValueError("Die Fallnummer ist erforderlich.")
        for key, value in (fields or {}).items():
            if state.get(key) != value:
                self._record_change(state, effect, None, key, copy.deepcopy(value))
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
                    for field in ("answers", "features", "special_features", "visibility", "assessability", "status", "observations",
                                  "limitations", "supporting_frame_ids", "supporting_region_ids")
                ):
                    affected.add(key)
            item["created_at"] = (previous or {}).get("created_at") or item.get("created_at") or timestamp
            item["updated_at"] = timestamp
            item["revision"] = revision
            self._record_change(state, effect, collection, key, item)
            if collection == "findings" and not previous:
                affected.add(key)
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
        sessions = {state["findings"][key]["session_id"] for key in affected}
        sessions.update(delta["after"]["session_id"] for (group, _), delta in effect.items()
                        if group == "comparisons")
        sessions.difference_update(key for (group, key) in effect if group == "sessions")
        for key in sessions:
            session = state["sessions"][key]
            if session.get("conclusion", {}).get("text"):
                self._record_change(state, effect, "sessions", key, {
                    **session, "status": "draft", "conclusion_review_required": True,
                    "updated_at": timestamp, "revision": revision,
                })
        if effect:
            self._persist(state, effect.values(), action or "save_records", timestamp,
                          direction="audit" if action == "create_report" else "forward")
        return saved

    def update_case(self, *, action="update_case", **fields):
        records = []
        if "examiner" in fields:
            primary = next((row for row in self.data["sessions"].values() if row["kind"] == "primary"), None)
            if primary and primary["examiner"] != fields["examiner"]:
                records.append(("sessions", {**primary, "examiner": fields["examiner"]}))
        self.batch(records, fields=fields, action=action)

    def audit(self, action, details):
        self._persist(self.snapshot(), [], action, now(), direction="audit", details=details)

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

    def _persist(self, state, changes, action, timestamp, direction="forward", related=None, details=None):
        active, _, _ = history_index(state["events"])
        state["revision"] += 1
        changes = list(changes)
        session = state["sessions"].get(state["active_session_id"], {})
        event = {
            "id": new_id(), "timestamp": timestamp, "action": action, "revision": state["revision"],
            "actor": session.get("examiner", state["examiner"]), "session_id": state["active_session_id"],
            "software_version": __version__, "changes": changes, "related_revision": related,
            "history_kind": direction, "parent_state": active,
            "target_state": state["revision"] if direction == "forward" else active if direction == "audit" else related,
            **({"details": details} if details is not None else {}),
        }
        state["events"].append(event)
        validate_state(state)
        with self._connection:
            self._connection.execute("UPDATE current_case SET data = ? WHERE id = 1", (json_bytes(state).decode(),))
            self._connection.execute("INSERT INTO journal VALUES (?, ?)", (state["revision"], json_bytes(event).decode()))
            self._connection.execute("UPDATE working_state SET active_state = ? WHERE id = 1", (event["target_state"],))
        self.data = state

    def active_history(self):
        active, parents, _ = history_index(self.data["events"])
        chain = set()
        while active is not None:
            chain.add(active)
            active = parents[active]
        return chain

    def snapshot_at(self, revision):
        state = self.snapshot()
        events = state["events"]
        if revision not in {event["revision"] for event in events}:
            raise ValueError("Der gewählte Arbeitsschritt fehlt.")
        for event in reversed(events):
            if event["revision"] <= revision:
                break
            for change in reversed(event.get("changes", [])):
                group, key, value = change["collection"], change["id"], change["before"]
                collection = state[group] if group else state
                if value is None:
                    collection.pop(key, None)
                else:
                    collection[key] = copy.deepcopy(value)
        state["revision"] = revision
        state["events"] = [event for event in events if event["revision"] <= revision]
        return state

    def jump(self, revision):
        active, parents, _ = history_index(self.data["events"])
        if revision not in parents:
            revision = history_index(self.snapshot_at(revision)["events"])[0]
        return self._switch_state(revision, "jump") if revision != active else False

    def _switch_state(self, revision, direction):
        state = self.snapshot()
        target = self.snapshot_at(revision)
        effect = {}
        published = {report["asset_id"] for report in state["reports"].values()}
        for group in COLLECTIONS:
            if group == "reports":
                continue
            for key in sorted(state[group].keys() | target[group].keys()):
                if group == "assets" and key in published:
                    continue
                old, new = state[group].get(key), target[group].get(key)
                if old != new:
                    self._record_change(state, effect, group, key, new)
        for key in sorted(CASE_FIELDS):
            if state.get(key) != target.get(key):
                self._record_change(state, effect, None, key, target.get(key))
        self._persist(state, effect.values(), direction, now(), direction, revision)
        return True

    def _replay(self, is_undo):
        self._check_writer()
        active, parents, undone = history_index(self.data["events"])
        target = parents[active] if is_undo else undone[-1] if undone else None
        return self._switch_state(target, "undo" if is_undo else "redo") if target is not None else False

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
