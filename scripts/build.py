"""Erstellt auf dem aktuellen Betriebssystem eine lokale Desktopdistribution."""

from pathlib import Path
from runpy import run_path
from sys import platform

import PyInstaller.__main__


def main():
    root = Path(__file__).resolve().parents[1]
    system = "windows" if platform == "win32" else "linux"
    version = run_path(root / "fic" / "__init__.py")["__version__"]
    work = root / "build" / system / version
    work.mkdir(parents=True, exist_ok=True)
    libraries = ("PySide6", "numpy", "opencv-contrib-python", "Pillow", "av", "mediapipe",
                 "onnxruntime", "pydantic", "reportlab", "tzdata")
    PyInstaller.__main__.run([
        "--name", "Gesichtsbildvergleich",
        "--noconfirm", "--windowed", "--onedir",
        "--paths", str(root),
        "--workpath", str(work),
        "--specpath", str(work),
        "--distpath", str(root / "dist" / system / version),
        "--add-data", f"{root / 'fic' / 'resources'}:fic/resources",
        "--collect-all", "mediapipe",
        "--collect-binaries", "onnxruntime",
        "--collect-binaries", "av",
        "--collect-data", "reportlab",
        "--collect-data", "tzdata",
        *(argument for library in libraries for argument in ("--copy-metadata", library)),
        str(root / "fic" / "__main__.py"),
    ])


if __name__ == "__main__":
    main()
