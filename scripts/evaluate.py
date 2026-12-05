"""Run a reading engine over every sample invoice and write a dated report.

    python scripts/evaluate.py                      # offline engine
    python scripts/evaluate.py --engine model       # language model engine (needs a key, costs money)
    python scripts/evaluate.py --engine model:<key from config/models.yaml>

Writes reports/<date>-<engine>.md and .json.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.evaluate import evaluate, to_markdown  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--engine", default="offline", help="offline, model or model:<key from config/models.yaml>")
    ap.add_argument("--out", default=str(ROOT / "reports"), help="folder for the report files")
    ap.add_argument("--max-usd", type=float, default=None, help="stop reading more invoices once this much is spent")
    a = ap.parse_args(argv)

    def progress(n, total, row):
        print(f"[{n:2}/{total}] {row['id']}  {row['fields_right']}/{row['fields_total']} fields right  "
              f"{'PASS' if row['pass'] else 'FAIL'}  {row['seconds']} s  "
              f"${(row['usage'] or {}).get('cost_usd', 0):.5f}", flush=True)

    rep = evaluate(a.engine, progress=progress, max_usd=a.max_usd)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = f"{date.today().isoformat()}-{re.sub(r'[^a-z0-9-]+', '-', a.engine.lower())}"
    (out / f"{stem}.json").write_text(json.dumps(rep, indent=2, ensure_ascii=False), encoding="utf-8")
    (out / f"{stem}.md").write_text(to_markdown(rep), encoding="utf-8")
    s = rep["summary"]
    print(f"\nTokens {s['tokens_in']} in, {s['tokens_out']} out, cost ${s['cost_usd']:.5f}")
    print(f"{s['all_fields_right']}/{s['invoices']} invoices fully right, {s['flagged']} flagged, "
          f"{s['wrong_and_not_flagged']} wrong and not flagged. Report: {out / stem}.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
