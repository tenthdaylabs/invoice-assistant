"""The one interface every reading engine implements."""
from __future__ import annotations

from dataclasses import dataclass, field

from app.document import Document


@dataclass
class ReadResult:
    entry: dict
    confidence: dict  # field -> 0..1
    engine: str
    seconds: float = 0.0
    evidence: dict = field(default_factory=dict)  # field -> text the value was read from
    notes: list = field(default_factory=list)
    usage: dict = field(default_factory=dict)  # tokens_in, tokens_out, cost_usd
    source: str = ""  # text, ocr, image, mixed
    doubts: list = field(default_factory=list)  # [{"field": ..., "message": ...}] raised by the engine itself

    def to_dict(self) -> dict:
        return {
            "entry": self.entry, "confidence": self.confidence, "engine": self.engine,
            "seconds": round(self.seconds, 3), "evidence": self.evidence, "notes": self.notes,
            "usage": self.usage, "source": self.source, "doubts": self.doubts,
        }


class Engine:
    name = "base"

    def read(self, doc: Document) -> ReadResult:  # pragma: no cover - interface
        raise NotImplementedError


def get_engine(name: str | None = None, config: dict | None = None, **kwargs) -> Engine:
    from app.config import load_config

    cfg = config or load_config()
    name = name or cfg.get("default_engine", "offline")
    if name == "offline":
        from app.engines.offline import OfflineEngine
        return OfflineEngine()
    if name == "model" or name.startswith("model:"):
        from app.engines.llm import ModelEngine
        model_key = name.split(":", 1)[1] if ":" in name else None
        return ModelEngine(cfg, model_key=model_key, **kwargs)
    raise ValueError(f"Unknown engine: {name}")
