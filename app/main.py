"""Web app: add an invoice, read it, check it, let a person approve it, export approved entries only."""
from __future__ import annotations

import json
import re
import shutil
import time
import uuid
from datetime import date
from pathlib import Path

from fastapi import Body, FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from app import document
from app.checks import run_checks
from app.config import ROOT, data_dir, load_config
from app.engines.base import get_engine
from app.schema import FIELDS, LABELS, coerce_entry
from app.store import Store

STATIC = Path(__file__).parent / "static"
SAMPLES = ROOT / "samples"
ALLOWED = {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp"}
MAX_BYTES = 20 * 1024 * 1024


def create_app(data: Path | None = None) -> FastAPI:
    cfg = load_config()
    store = Store(data or data_dir())
    app = FastAPI(title="Invoice assistant", docs_url=None, redoc_url=None)
    app.state.store = store
    settings = cfg.get("checks", {})

    def checks_for(iid: int, entry: dict, conf: dict, doubts: list, confirmed: list | None = None) -> dict:
        return run_checks(entry, conf, doubts, lambda s, n: store.find_duplicate(iid, s, n), settings=settings,
                          confirmed=confirmed)

    def must(iid: int) -> dict:
        r = store.get(iid)
        if not r:
            raise HTTPException(404, "No such invoice.")
        return r

    def render_pages(iid: int, path: Path) -> int:
        if path.suffix.lower() == ".pdf":
            imgs = document.render_pdf(path, dpi=150)
        else:
            from PIL import Image, ImageOps
            imgs = [ImageOps.exif_transpose(Image.open(path)).convert("RGB")]
        for n, img in enumerate(imgs, 1):
            img.save(store.dir / "pages" / f"{iid}_{n}.png")
        return len(imgs)

    def add_file(src: Path, name: str, who: str) -> dict:
        ext = Path(name).suffix.lower()
        if ext not in ALLOWED:
            raise HTTPException(400, "Use a PDF, PNG or JPG file.")
        dest = store.dir / "uploads" / f"{uuid.uuid4().hex[:10]}{ext}"
        shutil.copyfile(src, dest)
        iid = store.add(name, str(dest), 0, who)
        n = render_pages(iid, dest)
        with store._conn() as c:
            c.execute("UPDATE invoices SET pages=? WHERE id=?", (n, iid))
        return summary(store.get(iid))

    def summary(r: dict) -> dict:
        e = r.get("entry") or {}
        ck = r.get("checks") or {}
        return {"id": r["id"], "file_name": r["file_name"], "status": r["status"], "added_at": r["added_at"],
                "engine": r["engine"], "pages": r["pages"], "supplier_name": e.get("supplier_name"),
                "invoice_number": e.get("invoice_number"), "total": e.get("total"), "currency": e.get("currency"),
                "flag_count": len([c for c in ck.get("checks", []) if c["status"] in ("warn", "fail")]),
                "decided_by": r.get("decided_by"), "decided_at": r.get("decided_at")}

    # ------------------------------------------------------------------ API

    @app.get("/api/info")
    def info():
        me = cfg.get("model_engine", {})
        return {"default_engine": cfg.get("default_engine", "offline"), "ocr": document.tesseract_available(),
                "fields": FIELDS, "labels": LABELS, "model_name": me.get("model"),
                "engines": ["offline", "model"]}

    @app.get("/api/samples")
    def samples():
        out = []
        for p in sorted((SAMPLES / "truth").glob("*.json")):
            t = json.loads(p.read_text(encoding="utf-8"))
            out.append({"id": t["id"], "file": t["file"], "note": t["note"], "tags": t.get("tags", [])})
        return out

    @app.post("/api/samples/{sid}")
    def add_sample(sid: str, who: str = "Reviewer"):
        if not re.fullmatch(r"[a-z0-9_-]+", sid):
            raise HTTPException(400, "Bad sample id.")
        t = SAMPLES / "truth" / f"{sid}.json"
        if not t.exists():
            raise HTTPException(404, "No such sample.")
        f = json.loads(t.read_text(encoding="utf-8"))["file"]
        return add_file(SAMPLES / "invoices" / f, f, who)

    @app.post("/api/invoices")
    async def upload(file: UploadFile = File(...), who: str = "Reviewer"):
        data = await file.read()
        if len(data) > MAX_BYTES:
            raise HTTPException(400, "File is larger than 20 MB.")
        tmp = store.dir / "uploads" / f"tmp_{uuid.uuid4().hex}"
        tmp.write_bytes(data)
        try:
            return add_file(tmp, Path(file.filename or "invoice.pdf").name, who)
        finally:
            tmp.unlink(missing_ok=True)

    @app.get("/api/invoices")
    def list_invoices():
        rows = store.list()
        counts = {s: 0 for s in ("New", "Read", "Needs review", "Approved", "Sent back")}
        for r in rows:
            counts[r["status"]] = counts.get(r["status"], 0) + 1
        return {"invoices": [summary(r) for r in rows], "counts": counts}

    @app.get("/api/invoices/{iid}")
    def get_invoice(iid: int):
        r = must(iid)
        r.pop("stored_path", None)
        r["audit"] = store.audit(iid)
        return r

    @app.get("/api/invoices/{iid}/page/{n}.png")
    def page(iid: int, n: int):
        must(iid)
        p = store.dir / "pages" / f"{iid}_{n}.png"
        if not p.exists():
            raise HTTPException(404, "No such page.")
        return FileResponse(p, media_type="image/png")

    @app.post("/api/invoices/{iid}/read")
    def read(iid: int, engine: str | None = None):
        r = must(iid)
        if r["status"] == "Approved":
            raise HTTPException(409, "Already approved.")
        try:
            eng = get_engine(engine, cfg)
            t0 = time.perf_counter()
            res = eng.read(document.load(r["stored_path"]))
            res.seconds = time.perf_counter() - t0
        except Exception as exc:
            raise HTTPException(502, f"Reading failed: {exc}") from None
        rd = res.to_dict()
        ck = checks_for(iid, res.entry, res.confidence, res.doubts)
        store.save_read(iid, res.engine, rd, ck)
        return get_invoice(iid)

    @app.post("/api/invoices/{iid}/check")
    def check(iid: int, payload: dict = Body(...)):
        r = must(iid)
        raw = payload.get("entry", {})
        confirmed = raw.get("_confirmed", []) if isinstance(raw.get("_confirmed"), list) else []
        entry_c = {**coerce_entry(raw), "_confirmed": confirmed}
        return checks_for(iid, coerce_entry(raw), person_confidence(r, entry_c), doubts_left(r, entry_c), confirmed)

    def person_confidence(r: dict, entry: dict) -> dict:
        """Fields a person changed count as checked (confidence 1)."""
        rd = (r.get("read") or {})
        conf = dict(rd.get("confidence") or {})
        orig = (rd.get("entry") or {})
        for f in FIELDS:
            if json.dumps(orig.get(f), sort_keys=True) != json.dumps(entry.get(f), sort_keys=True):
                conf[f] = 1.0
        for f in payload_confirmed(entry):
            conf[f] = 1.0
        return conf

    def payload_confirmed(entry: dict) -> list:
        return entry.get("_confirmed", []) if isinstance(entry.get("_confirmed"), list) else []

    def doubts_left(r: dict, entry: dict) -> list:
        rd = (r.get("read") or {})
        orig = rd.get("entry") or {}
        return [d for d in rd.get("doubts", []) if orig.get(d["field"]) == entry.get(d["field"])
                and d["field"] not in entry.get("_confirmed", [])]

    @app.post("/api/invoices/{iid}/approve")
    def approve(iid: int, payload: dict = Body(...)):
        r = must(iid)
        who = (payload.get("who") or "").strip()
        if not who:
            raise HTTPException(400, "Type your name before you approve.")
        if r["status"] == "Approved":
            raise HTTPException(409, "Already approved.")
        if r["status"] == "New":
            raise HTTPException(409, "Read the invoice first.")
        raw = payload.get("entry", {})
        confirmed = raw.get("_confirmed", []) if isinstance(raw.get("_confirmed"), list) else []
        entry = coerce_entry(raw)
        entry_c = {**entry, "_confirmed": confirmed}
        conf = person_confidence(r, entry_c)
        ck = checks_for(iid, entry, conf, doubts_left(r, entry_c), confirmed)
        open_flags = [c for c in ck["checks"] if c["status"] in ("warn", "fail")]
        if open_flags and not payload.get("acknowledge_flags"):
            return JSONResponse({"needs_ack": True, "open_flags": open_flags}, status_code=409)
        orig = (r.get("read") or {}).get("entry") or {}
        changed = {f: {"from": orig.get(f), "to": entry.get(f)} for f in FIELDS
                   if json.dumps(orig.get(f), sort_keys=True) != json.dumps(entry.get(f), sort_keys=True)}
        detail = {"changed_by_hand": changed, "open_flags_acknowledged": [c["id"] for c in open_flags],
                  "confirmed_without_change": confirmed}
        store.decide(iid, "Approved", who, entry, ck, detail)
        ex = store.write_exports()
        return {"status": "Approved", "changed_fields": list(changed), "export": ex,
                "audit": store.audit(iid)[-1]}

    @app.post("/api/invoices/{iid}/send-back")
    def send_back(iid: int, payload: dict = Body(...)):
        r = must(iid)
        who = (payload.get("who") or "").strip()
        if not who:
            raise HTTPException(400, "Type your name first.")
        if r["status"] == "Approved":
            raise HTTPException(409, "Already approved.")
        note = (payload.get("note") or "").strip() or "Sent back without a note."
        store.decide(iid, "Sent back", who, r.get("entry") or {}, r.get("checks") or {}, {"note": note}, note)
        return {"status": "Sent back"}

    @app.get("/api/audit")
    def audit():
        return store.audit()

    @app.get("/api/export.json")
    def export_json():
        return JSONResponse(store.approved(), headers={"Content-Disposition": "attachment; filename=approved_entries.json"})

    @app.get("/api/export.csv")
    def export_csv():
        store.write_exports()
        p = store.dir / "exports" / "approved_entries.csv"
        return PlainTextResponse(p.read_text(encoding="utf-8"), media_type="text/csv",
                                 headers={"Content-Disposition": "attachment; filename=approved_entries.csv"})

    @app.post("/api/evaluate")
    def run_eval(engine: str = "offline"):
        from app.evaluate import evaluate
        try:
            rep = evaluate(engine)
        except Exception as exc:
            raise HTTPException(502, f"Evaluation failed: {exc}") from None
        for r in rep["invoices"]:
            r.pop("fields", None)
        return rep

    @app.get("/api/reports/latest")
    def latest_report(engine: str = "offline"):
        best = None
        for p in (ROOT / "reports").glob("*.json"):
            try:
                rep = json.loads(p.read_text(encoding="utf-8"))
                if rep["summary"]["engine"] != engine.split(":")[0]:
                    continue
            except Exception:
                continue
            if best is None or rep["summary"]["run_at"] > best["summary"]["run_at"]:
                best = rep
        if not best:
            raise HTTPException(404, "No saved report for this engine. Run scripts/evaluate.py first.")
        for r in best["invoices"]:
            r.pop("fields", None)
        best["saved"] = True
        return best

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    return app
