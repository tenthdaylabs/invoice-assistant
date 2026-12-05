"""Language model engine: send page images (and the text layer, if any) to a hosted
vision model through an OpenAI compatible API and get the entry back as JSON.

Provider, model, prices and timeout come from config/models.yaml. The key is read
at run time from the environment variable named there (or the .env file). It is
never logged or returned.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import time

import httpx

from app.config import load_dotenv
from app.document import Document, group_lines
from app.engines.base import Engine, ReadResult
from app.parsing import parse_date
from app.schema import ENTRY_JSON_SCHEMA, FIELDS, coerce_entry

SYSTEM_PROMPT = (
    "You read supplier invoices for an accounts team. Fill the JSON entry from the invoice pages. "
    "Rules: copy values exactly as printed; dates as YYYY-MM-DD; amounts as plain numbers without "
    "thousands separators or currency symbols; tax rate as a percent number (9 for 9%). "
    "supplier_tax_id is the SELLER's GSTIN, VAT number or EIN, never the buyer's. "
    "If a value is not printed, use null. Never guess or calculate a missing value. "
    "If the printed total does not add up, still copy the printed total. "
    "For each field give a confidence from 0 to 1 for how sure you are that you read it correctly."
)


class ModelEngineError(RuntimeError):
    pass


def _model_schema() -> dict:
    schema = json.loads(json.dumps(ENTRY_JSON_SCHEMA))
    schema["properties"]["confidence"] = {
        "type": "object", "additionalProperties": False, "required": FIELDS,
        "properties": {f: {"type": "number"} for f in FIELDS},
    }
    schema["required"] = FIELDS + ["confidence"]
    return schema


class ModelEngine(Engine):
    name = "model"

    def __init__(self, config: dict, model_key: str | None = None, transport: httpx.BaseTransport | None = None,
                 api_key: str | None = None):
        me = config.get("model_engine", {})
        self.model_key = model_key or me.get("model")
        models = config.get("models", {})
        if self.model_key not in models:
            raise ModelEngineError(f"Model '{self.model_key}' is not listed under 'models' in config/models.yaml.")
        self.model = models[self.model_key]
        pname = self.model.get("provider") or me.get("provider")
        self.provider = config.get("providers", {}).get(pname)
        if not self.provider:
            raise ModelEngineError(f"Provider '{pname}' is not listed under 'providers' in config/models.yaml.")
        self.timeout = float(me.get("timeout_seconds", 60))
        self.max_pages = int(me.get("max_pages", 4))
        self.dpi = int(me.get("image_dpi", 130))
        self.send_text = bool(me.get("send_text_layer", True))
        self.transport = transport
        self._api_key = api_key
        self.detail = f"model ({self.model_key})"

    # -------------------------------------------------------------- helpers

    def _key(self) -> str:
        if self._api_key:
            return self._api_key
        load_dotenv()
        env = self.provider.get("api_key_env", "")
        key = os.environ.get(env, "").strip()
        if not key:
            raise ModelEngineError(f"No API key. Set {env} in the environment or in a .env file next to run.sh.")
        return key

    def _images(self, doc: Document) -> list[str]:
        out = []
        for p in doc.pages[: self.max_pages]:
            img = p.image.copy()
            k = (self.dpi / 150) if doc.path.suffix.lower() == ".pdf" else 1.0
            if k != 1.0:
                img = img.resize((int(img.width * k), int(img.height * k)))
            if img.width > 1600:
                img = img.resize((1600, int(img.height * 1600 / img.width)))
            buf = io.BytesIO()
            img.convert("RGB").save(buf, "JPEG", quality=85)
            out.append("data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode())
        return out

    def build_request(self, doc: Document) -> dict:
        parts = [{"type": "text", "text": "Read this invoice and return the entry as JSON."}]
        if self.send_text and any(p.source == "text" for p in doc.pages):
            text = "\n".join(l.text for i, p in enumerate(doc.pages[: self.max_pages]) if p.source == "text"
                             for l in group_lines(p.words, i))
            parts.append({"type": "text", "text": "Text layer of the PDF (may help with exact characters):\n" + text})
        for url in self._images(doc):
            parts.append({"type": "image_url", "image_url": {"url": url}})
        body = {
            "model": self.model["id"],
            "temperature": 0,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": parts}],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "invoice_entry", "strict": True, "schema": _model_schema()}},
        }
        body.update(self.provider.get("extra_body", {}) or {})
        return body

    def _post(self, body: dict) -> dict:
        headers = {"Authorization": f"Bearer {self._key()}", "Content-Type": "application/json"}
        headers.update(self.provider.get("extra_headers", {}) or {})
        url = self.provider["base_url"].rstrip("/") + "/chat/completions"
        last = None
        with httpx.Client(transport=self.transport, timeout=self.timeout) as client:
            for attempt in range(2):
                try:
                    r = client.post(url, headers=headers, json=body)
                except httpx.TimeoutException:
                    last = f"timed out after {self.timeout:g} s"
                    continue
                except httpx.HTTPError as exc:
                    last = f"network error ({type(exc).__name__})"
                    continue
                if r.status_code in (429, 500, 502, 503, 504) and attempt == 0:
                    last = f"HTTP {r.status_code}"
                    time.sleep(1.5)
                    continue
                if r.status_code >= 400:
                    msg = ""
                    try:
                        msg = r.json().get("error", {}).get("message", "")
                    except Exception:
                        msg = r.text[:200]
                    raise ModelEngineError(f"Provider returned HTTP {r.status_code}: {msg}")
                return r.json()
        raise ModelEngineError(f"Model call failed: {last}")

    @staticmethod
    def parse_content(content: str) -> dict:
        c = content.strip()
        m = re.search(r"```(?:json)?\s*(.*?)```", c, re.S)
        if m:
            c = m.group(1)
        try:
            return json.loads(c)
        except json.JSONDecodeError as exc:
            raise ModelEngineError(f"Model did not return valid JSON ({exc.msg}).") from None

    # -------------------------------------------------------------- read

    def read(self, doc: Document) -> ReadResult:
        t0 = time.perf_counter()
        resp = self._post(self.build_request(doc))
        try:
            content = resp["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise ModelEngineError("Response has no message content.") from None
        if isinstance(content, list):
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        raw = self.parse_content(content or "")
        conf_raw = raw.pop("confidence", {}) or {}
        entry = coerce_entry(raw)
        notes = []
        for f in ("invoice_date", "due_date"):
            v = entry.get(f)
            if v and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
                iso, _ = parse_date(v, entry.get("currency") == "USD")
                notes.append(f"Model gave {f.replace('_', ' ')} as '{v}', converted to {iso}.")
                entry[f] = iso
        conf = {}
        for f in FIELDS:
            try:
                conf[f] = max(0.0, min(1.0, float(conf_raw.get(f, 0.5))))
            except (TypeError, ValueError):
                conf[f] = 0.5
        u = resp.get("usage") or {}
        tin, tout = int(u.get("prompt_tokens", 0) or 0), int(u.get("completion_tokens", 0) or 0)
        est = tin / 1e6 * float(self.model.get("usd_per_million_input", 0)) + \
            tout / 1e6 * float(self.model.get("usd_per_million_output", 0))
        usage = {"tokens_in": tin, "tokens_out": tout, "cost_usd_from_config": round(est, 6), "model": self.model["id"]}
        if isinstance(u.get("cost"), (int, float)):
            usage["cost_usd"] = round(float(u["cost"]), 6)  # the cost the provider reports
            usage["cost_source"] = "provider"
        else:
            usage["cost_usd"] = round(est, 6)
            usage["cost_source"] = "config prices"
        return ReadResult(entry, conf, self.detail, time.perf_counter() - t0, {}, notes, usage, "image")
