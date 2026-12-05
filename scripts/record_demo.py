"""Record the demo clips with Playwright at a 1000 x 1400 viewport.

    python scripts/record_demo.py --out recordings

Starts its own server on an empty data folder, drives the app at a human pace with a
visible pointer (demo mode), and writes for each clip an h264 mp4 at 30 fps plus PNG
stills, and facts.json with the measured numbers behind each clip.

Needs: pip install -r requirements-dev.txt, python -m playwright install chromium, ffmpeg.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.evaluate import field_match, load_truths  # noqa: E402
from app.schema import FIELDS  # noqa: E402

W, H, FPS = 1000, 1400, 30


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def start_server(port: int, data: Path) -> subprocess.Popen:
    env = {**os.environ, "IA_DATA": str(data)}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "--factory", "app.main:create_app", "--port", str(port)],
                            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(80):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/info", timeout=1)
            return proc
        except Exception:
            time.sleep(0.25)
    proc.kill()
    raise SystemExit("Server did not start.")


def get_json(url: str):
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.loads(r.read())


class Recorder:
    """Collects CDP screencast frames and writes a constant 30 fps h264 file."""

    def __init__(self, page, cdp):
        self.page, self.cdp, self.frames = page, cdp, []
        cdp.on("Page.screencastFrame", self._on)

    def _on(self, ev):
        self.frames.append((ev["metadata"]["timestamp"], ev["data"]))
        asyncio.ensure_future(self.cdp.send("Page.screencastFrameAck", {"sessionId": ev["sessionId"]}))

    async def start(self):
        self.frames = []
        self.t0 = time.time()
        await self.cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 92, "maxWidth": W, "maxHeight": H,
                                                     "everyNthFrame": 1})

    async def stop(self, out: Path):
        await self.page.wait_for_timeout(300)
        await self.cdp.send("Page.stopScreencast")
        self.t1 = time.time()
        import base64
        frames = sorted(self.frames)
        if not frames:
            raise SystemExit("No frames captured.")
        ff = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "image2pipe", "-framerate", str(FPS), "-c:v", "mjpeg",
                               "-i", "-", "-vf", f"scale={W}:{H}:flags=lanczos,format=yuv420p", "-c:v", "libx264",
                               "-preset", "medium", "-crf", "18", "-r", str(FPS), "-movflags", "+faststart", str(out)],
                              stdin=subprocess.PIPE)
        start, end = self.t0, self.t1
        n = int((end - start) * FPS)
        k = 0
        cur = base64.b64decode(frames[0][1])
        for i in range(n):
            t = start + i / FPS
            while k + 1 < len(frames) and frames[k + 1][0] <= t:
                k += 1
                cur = None
            if cur is None:
                cur = base64.b64decode(frames[k][1])
            ff.stdin.write(cur)
        ff.stdin.close()
        if ff.wait() != 0:
            raise SystemExit("ffmpeg failed")
        return round(n / FPS, 1)


class Human:
    def __init__(self, page):
        self.p = page
        self.x, self.y = W / 2, H / 2

    async def wait(self, ms):
        await self.p.wait_for_timeout(ms)

    async def move(self, x, y, ms=600):
        steps = max(8, int(ms / 16))
        await self.p.mouse.move(x, y, steps=steps)
        self.x, self.y = x, y

    async def to(self, sel, ms=600):
        loc = self.p.locator(sel).first
        await loc.scroll_into_view_if_needed()
        box = await loc.bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        await self.move(x, y, ms)
        return loc

    async def click(self, sel, ms=600, after=350):
        loc = await self.to(sel, ms)
        await self.wait(120)
        await loc.click(delay=90)  # re-reads the position, so a layout shift cannot make it miss
        await self.wait(after)

    async def type(self, sel, text, delay=55, clear=True):
        await self.click(sel, after=150)
        if clear:
            await self.p.keyboard.press("Control+A")
            await self.p.keyboard.press("Backspace")
        await self.p.keyboard.type(text, delay=delay)
        await self.wait(250)

    async def scroll(self, dy, ms=900):
        steps = max(6, int(ms / 30))
        for _ in range(steps):
            await self.p.mouse.wheel(0, dy / steps)
            await self.p.wait_for_timeout(30)


def compare(entry: dict, truth: dict) -> dict:
    right = [f for f in FIELDS if field_match(f, entry.get(f), truth.get(f))]
    return {"fields_right": len(right), "fields_total": len(FIELDS), "wrong_fields": [f for f in FIELDS if f not in right]}


async def run(out: Path, base: str, engine: str, batch_saved: bool = False, only: set | None = None,
              hard: str = "inv06"):
    from playwright.async_api import async_playwright

    truths = {t["id"]: t for t in load_truths()}
    old = json.loads((out / "facts.json").read_text(encoding="utf-8")) if only and (out / "facts.json").exists() else None
    facts = {"recorded_at": datetime.now().isoformat(timespec="seconds"), "engine": engine, "viewport": [W, H],
             "fps": FPS, "data": "invented sample invoices only", "clips": {}}
    stills = out / "stills"
    stills.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        ctx = await browser.new_context(viewport={"width": W, "height": H}, device_scale_factor=1)
        page = await ctx.new_page()
        cdp = await ctx.new_cdp_session(page)
        rec = Recorder(page, cdp)
        hu = Human(page)
        await page.goto(f"{base}/?demo=1#/")
        await page.evaluate(f"localStorage.setItem('ia_engine', '{engine}'); localStorage.removeItem('ia_who')")
        if only and "1" not in only:
            await page.evaluate("localStorage.setItem('ia_who', 'Pradeep')")
        await page.reload()
        await page.wait_for_selector("#addsample")
        await page.evaluate("document.fonts.ready")

        async def still(name):
            await page.screenshot(path=str(stills / f"{name}.png"))

        # ---------------------------------------------------------- clip 1: clean invoice
        if not only or "1" in only:
            clean = "inv01"
            await hu.move(500, 300, 10)
            await rec.start()
            await hu.wait(900)
            await hu.type("#who", "Pradeep", delay=90)
            await hu.wait(400)
            await hu.to("#sample")
            await page.select_option("#sample", clean)
            await hu.wait(700)
            await hu.click("#addsample", after=200)
            await page.wait_for_selector("#formside .reading", timeout=10000)
            await still("01a_reading")
            await page.wait_for_selector("#checks .checksum", timeout=60000)
            await hu.move(700, 820, 500)
            await hu.wait(1500)
            await still("01b_filled_checks_pass")
            await hu.scroll(560, 1400)
            await hu.wait(900)
            await hu.scroll(620, 1400)
            await hu.wait(1100)
            await still("01c_line_items")
            await hu.click("#approve", ms=700, after=200)
            await page.wait_for_selector(".done", timeout=10000)
            await page.evaluate("window.scrollTo({top: 0, behavior: 'smooth'})")
            await hu.move(600, 700, 500)
            await hu.wait(2600)
            await still("01d_approved_exported")
            dur1 = await rec.stop(out / "01_clean_invoice.mp4")
            inv_id = int(page.url.rsplit("/", 1)[-1])
            inv = get_json(f"{base}/api/invoices/{inv_id}")
            exp = get_json(f"{base}/api/export.json")
            facts["clips"]["01_clean_invoice"] = {
                "file": "01_clean_invoice.mp4", "seconds": dur1, "sample": clean, "note": truths[clean]["note"],
                "engine": inv["read"]["engine"], "model": (inv["read"].get("usage") or {}).get("model"),
                "cost_usd": (inv["read"].get("usage") or {}).get("cost_usd"), "read_from": inv["read"]["source"],
                "read_seconds": inv["read"]["seconds"], **compare(inv["read"]["entry"], truths[clean]["entry"]),
                "checks_open_after_read": (inv["checks"] or {}).get("failed", []),
                "approved_by": inv["decided_by"], "changed_by_hand": list(inv["audit"][-1]["detail"]["changed_by_hand"]),
                "export_entries_after_approve": len(exp),
            }

        # ---------------------------------------------------------- clip 2: hard invoice, fixed by a person
        if not only or "2" in only:
            t = truths[hard]["entry"]
            await page.goto(f"{base}/?demo=1#/")
            await page.wait_for_selector("#addsample")
            await rec.start()
            await hu.wait(700)
            await hu.to("#sample")
            await page.select_option("#sample", hard)
            await hu.wait(900)
            await hu.click("#addsample", after=200)
            await page.wait_for_selector("#checks .checksum", timeout=60000)
            await hu.wait(1800)
            await still("02a_flags")
            read_inv = get_json(f"{base}/api/invoices/{int(page.url.rsplit('/', 1)[-1])}")
            read_entry = read_inv["read"]["entry"]
            # look at the page, then fix what is wrong or missing
            await hu.move(560, 330, 700)
            await hu.wait(900)
            for f in ("supplier_name", "supplier_tax_id", "invoice_number", "po_number", "invoice_date", "due_date", "currency"):
                if not field_match(f, read_entry.get(f), t.get(f)):
                    await hu.type(f"#in_{f}", str(t[f]), delay=45)
                    await hu.wait(250)
            await still("02b_header_fixed")
            if not field_match("line_items", read_entry.get("line_items"), t["line_items"]):
                n_have = len(read_entry.get("line_items") or [])
                for _ in range(max(0, len(t["line_items"]) - n_have)):
                    await hu.click("#addline", after=250)
                for i, li in enumerate(t["line_items"]):
                    for k in ("description", "code", "quantity", "rate", "amount"):
                        v = li[k]
                        v = f"{v:g}" if isinstance(v, float) and k == "quantity" else (f"{v:.2f}" if isinstance(v, float) else str(v))
                        await hu.type(f'#items input[data-i="{i}"][data-k="{k}"]', v, delay=35)
            if not field_match("subtotal", read_entry.get("subtotal"), t["subtotal"]):
                await hu.type("#in_subtotal", f"{t['subtotal']:.2f}", delay=45)
            if not field_match("total", read_entry.get("total"), t["total"]):
                await hu.type("#in_total", f"{t['total']:.2f}", delay=45)
            await hu.wait(900)
            # confirm fields that were right but read with low confidence
            for _ in range(6):
                btn = page.locator("[data-confirm]").first
                if await btn.count() == 0:
                    break
                await hu.click("[data-confirm]", after=700)
            await page.evaluate("window.scrollTo({top: 0, behavior: 'smooth'})")
            await hu.wait(1400)
            await still("02c_after_fixes")
            await hu.click("#approve", ms=700, after=500)
            if await page.locator("#ackyes").count():
                await hu.wait(1600)
                await still("02d_open_checks_ack")
                await hu.click("#ackyes", after=300)
            await page.wait_for_selector(".done", timeout=10000)
            await page.evaluate("window.scrollTo({top: 0, behavior: 'smooth'})")
            await hu.wait(2600)
            await still("02e_approved")
            dur2 = await rec.stop(out / "02_hard_invoice.mp4")
            inv = get_json(f"{base}/api/invoices/{read_inv['id']}")
            last = inv["audit"][-1]["detail"]
            facts["clips"]["02_hard_invoice"] = {
                "file": "02_hard_invoice.mp4", "seconds": dur2, "sample": hard, "note": truths[hard]["note"],
                "engine": read_inv["read"]["engine"], "model": (read_inv["read"].get("usage") or {}).get("model"),
                "cost_usd": (read_inv["read"].get("usage") or {}).get("cost_usd"), "read_from": read_inv["read"]["source"],
                "read_seconds": read_inv["read"]["seconds"], **compare(read_entry, t),
                "checks_open_after_read": read_inv["checks"]["failed"],
                "fields_flagged_after_read": sorted(read_inv["checks"]["flags"]),
                "changed_by_hand": list(last["changed_by_hand"]), "confirmed_without_change": last["confirmed_without_change"],
                "approved_with_open_checks": last["open_flags_acknowledged"],
                "after_person": compare(inv["entry"], t),
            }

        # ---------------------------------------------------------- clip 3: batch
        if not only or "3" in only:
            await page.goto(f"{base}/?demo=1#/batch")
            await page.wait_for_selector("#run")
            await page.select_option("#beng", engine)
            await rec.start()
            await hu.wait(1000)
            await hu.click("#saved" if batch_saved else "#run", ms=800, after=200)
            await page.wait_for_selector(".stats", timeout=600000)
            await hu.move(820, 300, 600)
            await hu.wait(2600)
            await still("03a_batch_summary")
            await hu.scroll(500, 1500)
            await hu.wait(1500)
            await hu.scroll(600, 1500)
            await hu.wait(2000)
            await still("03b_batch_table")
            dur3 = await rec.stop(out / "03_batch_result.mp4")
        await browser.close()

    if only and "3" not in only:
        rep = None
    elif batch_saved:
        rep = get_json(f"{base}/api/reports/latest?engine={engine}")
        how = (f"The clip shows the saved report of the run at {rep['summary']['run_at']} "
               "(button 'Show the last saved run'), not a new run. Numbers below are that report.")
    else:
        from app.evaluate import evaluate
        rep = evaluate(engine)
        how = "Numbers below come from a second run of the same evaluation, right after the recording."
    if rep is None:
        _finish(out, facts, old)
        return
    s = rep["summary"]
    facts["model"] = s.get("model")
    facts["clips"]["03_batch_result"] = {
        "file": "03_batch_result.mp4", "seconds": dur3, "engine": s["engine_detail"], "model": s.get("model"),
        "note": how,
        "summary": s, "per_field_match_rate": rep["per_field"],
        "failed": [{"id": r["id"], "tags": r["tags"], "outcome": r["outcome"], "reasons": r["reasons"]}
                   for r in rep["invoices"] if not r["pass"]],
        "caveat": ("The offline rules were written while looking at these sample layouts (inv16 and inv17 excepted), "
                   "so the offline numbers are a best case.") if engine == "offline" else
                  "The model was not tuned on these samples; the prompt is generic.",
    }
    _finish(out, facts, old)


def _finish(out: Path, facts: dict, old: dict | None):
    if old:  # partial re-record: keep the clips that were not recorded again
        merged = {**old.get("clips", {}), **facts["clips"]}
        facts = {**old, **{k: v for k, v in facts.items() if k != "clips"}, "clips": merged}
    (out / "facts.json").write_text(json.dumps(facts, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: v.get("seconds") for k, v in facts["clips"].items()}))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default=str(ROOT / "recordings"))
    ap.add_argument("--engine", default="offline")
    ap.add_argument("--url", help="use a running server instead of starting one (its data must be empty)")
    ap.add_argument("--only", help="record only these clips, for example 2,3 (facts.json is merged)")
    ap.add_argument("--hard", default="inv06", help="sample used for clip 2")
    ap.add_argument("--batch-saved", action="store_true",
                    help="clip 3 shows the last saved report instead of a new (paid) run")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    proc = None
    if a.url:
        base = a.url.rstrip("/")
    else:
        port = free_port()
        proc = start_server(port, Path(tempfile.mkdtemp(prefix="ia-demo-")))
        base = f"http://127.0.0.1:{port}"
    try:
        only = set(a.only.split(",")) if a.only else None
        asyncio.run(run(out, base, a.engine, a.batch_saved, only, a.hard))
    finally:
        if proc:
            proc.terminate()


if __name__ == "__main__":
    main()
