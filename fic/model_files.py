"""Read and verify the pinned model manifest without native dependencies."""

from functools import lru_cache
from hashlib import file_digest, sha256
import json
from pathlib import Path


@lru_cache(maxsize=1)
def manifest() -> dict:
    return json.loads(Path(__file__).with_name("resources").joinpath("models.json").read_text(encoding="utf-8"))


class ModelFileError(ValueError):
    pass


def _entry(model_id: str, path: Path) -> dict:
    entry = manifest()["models"][model_id]
    if not path.is_file():
        raise FileNotFoundError(f'«{entry["name"]}»: Modelldatei fehlt ({entry["filename"]}).')
    return entry


def _check_digest(entry: dict, size: int, hash_value: str) -> None:
    if size != entry["bytes"] or hash_value != entry["sha256"]:
        raise ModelFileError(f'«{entry["name"]}»: Hashwert oder Dateigrösse der Modelldatei stimmt nicht.')


def check_model(model_id: str, path: Path) -> dict:
    entry = _entry(model_id, path)
    with path.open("rb") as stream:
        size = path.stat().st_size
        hash_value = file_digest(stream, "sha256").hexdigest() if size == entry["bytes"] else ""
        _check_digest(entry, size, hash_value)
    return entry


def read_model(model_id: str, path: Path) -> tuple[bytes, dict]:
    """Verify the exact buffer passed to the native runtime."""
    entry = _entry(model_id, path)
    with path.open("rb") as stream:
        data = stream.read(entry["bytes"] + 1)
    _check_digest(entry, len(data), sha256(data).hexdigest())
    return data, entry
