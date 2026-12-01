"""Verbindliche deutsche Anzeigetexte, Locale und Merkmalskatalog."""

import json
import math
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

LOCALE = "de_CH"
TIME_ZONE = ZoneInfo("Europe/Zurich")
CATALOG_VERSION = "1.0.0"
TITLE = "Forensischer Gesichtsbildvergleich"
TABS = ("Vorbereitung", "Befunderhebung", "Bewertung", "Berichtserstellung")
RESOURCE_DIR = Path(__file__).parent / "resources"

TERMS = {
    "feature_status": {"open": "Offen", "recorded": "Erfasst", "reviewed": "Geprüft"},
    "presence": {"unknown": "Unbestimmt", "present": "Vorhanden", "absent": "Nicht vorhanden",
                 "not_applicable": "Nicht anwendbar"},
    "role": {"trace": "Spurenmaterial", "reference": "Referenzmaterial"},
    "image_role": {"trace": "Spurenbild", "reference": "Referenzbild"},
    "processing": {
        "pending": "Ausstehend", "running": "In Bearbeitung", "complete": "Abgeschlossen",
        "failed": "Fehlgeschlagen", "cancelled": "Abgebrochen",
    },
    "determination": {
        "automatic": "Automatisch vorgeschlagen", "manual": "Manuell festgelegt",
        "confirmed": "Fachlich bestätigt",
    },
    "visibility": {
        "visible": "Sichtbar", "partial": "Teilweise sichtbar",
        "hidden": "Nicht sichtbar", "unchecked": "Noch nicht geprüft",
    },
    "assessability": {
        "assessable": "Beurteilbar", "limited": "Eingeschränkt beurteilbar",
        "not_assessable": "Nicht beurteilbar", "unchecked": "Noch nicht geprüft",
    },
    "finding_status": {
        "unreviewed": "Noch nicht beurteilt", "reviewed": "Beurteilt",
        "review_required": "Erneute Prüfung erforderlich",
    },
    "comparison_result": {
        "agreement": "Morphologische Übereinstimmung",
        "explained_difference": "Unterschied mit dokumentierter Erklärung",
        "unexplained_difference": "Nicht erklärter Unterschied",
        "not_comparable": "Nicht vergleichbar", "pending": "Prüfung ausstehend",
    },
    "comparison_hint": {
        "open": "Befunderhebung offen",
        "unilateral": "Einseitig fehlende Angabe",
        "not_comparable": "Nicht vergleichbar",
        "text": "Freitext zur fachlichen Prüfung",
        "same": "Gleiche Merkmalsausprägung eingetragen",
        "different": "Unterschiedliche Merkmalsausprägungen eingetragen",
        "insufficient": "Keine ausreichenden Angaben für den Vergleich",
        "review": "Erneute Prüfung erforderlich",
    },
    "side": {
        "left": "Anatomisch links", "right": "Anatomisch rechts", "midline": "Mittig",
        "bilateral": "Beidseitig", "unknown": "Seitenzuordnung ungeklärt",
    },
    "view": {
        "front": "Frontalansicht", "oblique": "Schrägansicht", "profile": "Profilansicht",
        "below": "Untersicht", "detail": "Detailansicht",
    },
    "method": {
        "manual": "Manuell festgelegt", "automatic": "Automatisch vorgeschlagen",
        "landmarks": "Aus anatomischen Orientierungspunkten abgeleitet",
        "segmentation": "Aus Segmentierungsmaske abgeleitet",
    },
    "material_kind": {"image": "Bild", "video": "Video"},
    "session_kind": {"primary": "Erstuntersuchung", "review": "Unabhängige Überprüfung"},
    "session_status": {"draft": "Entwurf", "complete": "Abgeschlossen"},
    "report_status": {"draft": "Entwurf", "incomplete": "Unvollständige Untersuchung",
                      "superseded": "Überholter Berichtsstand", "complete": "Abgeschlossen"},
    "answer_status": {"not_visible": "Nicht erkennbar", "absent": "Nicht vorhanden"},
}


def label(group: str, key: str | None) -> str:
    return TERMS.get(group, {}).get(key, "Keine Angabe")


def load_catalog(path: Path | None = None) -> dict:
    from fic.domain import Catalog

    source = path or RESOURCE_DIR / "merkmalskatalog.json"
    return Catalog.model_validate_json(source.read_bytes()).model_dump(mode="json")


def format_time(value: str | datetime | None) -> str:
    if not value:
        return "Keine Angabe"
    timestamp = datetime.fromisoformat(value) if isinstance(value, str) else value
    if timestamp.tzinfo is None:
        return timestamp.strftime("%d.%m.%Y %H:%M:%S") + " (Zeitzone unbekannt)"
    return timestamp.astimezone(TIME_ZONE).strftime("%d.%m.%Y %H:%M:%S %Z")


def swiss_locale():
    from PySide6.QtCore import QLocale

    return QLocale(LOCALE)


def parse_number(value: str) -> float:
    locale = swiss_locale()
    group = re.escape(locale.groupSeparator())
    decimal = re.escape(locale.decimalPoint())
    integer = rf"(?:[0-9]+|[0-9]{{1,3}}(?:{group}[0-9]{{3}})+)"
    if not re.fullmatch(rf"[+-]?{integer}(?:{decimal}[0-9]+)?", value):
        raise ValueError("Ungültige Zahl. Verwenden Sie einen Dezimalpunkt.")
    number, valid = locale.toDouble(value)
    if not valid or not math.isfinite(number):
        raise ValueError("Die Zahl liegt ausserhalb des unterstützten Bereichs.")
    return number


def format_number(value: int | float) -> str:
    from PySide6.QtCore import QLocale

    locale = swiss_locale()
    if isinstance(value, int):
        return locale.toString(value)
    return locale.toString(value, "f", QLocale.FloatingPointShortest)
