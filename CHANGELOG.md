# Changelog

## 0.2.0 - 2026-12-05

- First live evaluation of the language model engine on the 17 samples (default model): 184 of 187 fields right,
  14 of 17 invoices fully right, 0 wrong fields left unflagged, $0.0426 for the run. Report in `reports/`.
- Evaluation reports now have a section on the three hardest samples and say which engine they describe.
- Model engine: record the cost the provider reports for each call (falls back to config prices).
- Evaluation: `--max-usd` stops a paid run once the budget is spent; a run stops at once if the first call fails.
- Batch test page: "Show the last saved run" displays the newest saved report without a new paid run.

## 0.1.0 - 2026-12-05

First version.

- Add an invoice (PDF, PNG, JPG) or a sample, read it, review it next to the page image, approve or send back.
- Offline reading engine: PDF text layer, Tesseract OCR when installed, plain rules.
- Language model engine for OpenAI compatible providers, configured in `config/models.yaml`, tested against a fake provider.
- Checks: required fields, line maths, lines add up, tax maths and GST rules, total, dates, day and month order,
  duplicates, tax id format with the GSTIN check digit, empty fields, confidence per field.
- Export of approved entries only (CSV and JSON) and an audit log of who approved what and what was changed by hand.
- 17 invented sample invoices with ground truth, an evaluation command with dated reports, and a batch test page.
