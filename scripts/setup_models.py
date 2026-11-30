"""Get published weights explicitly, outside case processing."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fic.model_files import check_model, manifest


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Veröffentlichte Modelldateien separat herunterladen, lokal übernehmen oder prüfen.",
    )
    parser.add_argument("vorgang", choices=["herunterladen", "importieren", "pruefen"], metavar="VORGANG")
    parser.add_argument("--modellordner", type=Path, default=Path(".modelle"))
    parser.add_argument("--quelle", type=Path, help="Ordner mit bereits vorhandenen Modelldateien")
    parser.add_argument("--modell", choices=list(manifest()["models"]), action="append")
    options = parser.parse_args()
    if options.vorgang == "importieren" and options.quelle is None:
        parser.error("Für den Import bitte «--quelle» setzen.")
    if options.vorgang != "pruefen":
        options.modellordner.mkdir(parents=True, exist_ok=True)
    failed = False
    for model_id in options.modell or manifest()["models"]:
        entry = manifest()["models"][model_id]
        target = options.modellordner / entry["filename"]
        try:
            if options.vorgang != "pruefen":
                install(model_id, entry, options, target)
            check_model(model_id, target)
            print(f'«{entry["name"]}»: Hashwert (SHA-256) geprüft.')
        except (OSError, ValueError) as exc:
            print(f'«{entry["name"]}»: Einrichtung fehlgeschlagen. {exc}', file=sys.stderr)
            failed = True
    return int(failed)


def install(model_id: str, entry: dict, options, target: Path) -> None:
    if target.is_file():
        try:
            check_model(model_id, target)
        except ValueError:
            pass
        else:
            return
    temporary = None
    try:
        with NamedTemporaryFile(dir=target.parent, delete=False) as sink:
            temporary = Path(sink.name)
            if options.vorgang == "herunterladen":
                print(f'«{entry["name"]}»: Download der veröffentlichten Modelldatei.')
                request = Request(entry["download"], headers={"User-Agent": "FacialImageComparator"})
                source = urlopen(request, timeout=30)
            else:
                source = (options.quelle / entry["filename"]).open("rb")
            with source:
                remaining = entry["bytes"]
                while data := source.read(min(1_048_576, remaining + 1)):
                    remaining -= len(data)
                    if remaining < 0:
                        raise ValueError("Die Modelldatei überschreitet die erwartete Grösse.")
                    sink.write(data)
        check_model(model_id, temporary)
        os.replace(temporary, target)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
