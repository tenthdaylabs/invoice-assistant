"""Load config/models.yaml and the optional .env file. Keys are never logged."""
from __future__ import annotations

import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.environ.get("IA_CONFIG", ROOT / "config" / "models.yaml"))


def load_config(path: Path | None = None) -> dict:
    with open(path or CONFIG_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_dotenv(path: Path | None = None) -> None:
    """Read KEY=value lines from .env into the environment, without overriding what is set."""
    p = path or ROOT / ".env"
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def data_dir() -> Path:
    d = Path(os.environ.get("IA_DATA", ROOT / "data"))
    d.mkdir(parents=True, exist_ok=True)
    return d
