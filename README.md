# Invoice assistant

Reads a supplier invoice, fills the accounts entry, checks it, and waits for a person to approve it.

One task only. It does not import email, post to accounting software, or manage users.

**This repository runs on sample data.** Every invoice in `samples/` is invented: the suppliers, buyers,
addresses, tax ids and numbers are made up, and each page says "Sample document". Do not commit real
invoices or client data to it.

Last verified: 2026-12-05

## Demo

https://github.com/user-attachments/assets/cb4aa059-1ef9-4546-83af-786c8f4ee07d

The full demo, 62 seconds, sample data only. Also on YouTube: https://youtube.com/shorts/PbFyc8Vt36I

## What it does

1. You add an invoice (PDF, PNG or JPG), or pick one of the sample invoices.
2. The assistant reads it and fills the entry: supplier name, supplier tax id (GSTIN, VAT number or EIN),
   invoice number, invoice date, due date, PO number, currency, line items (description, HSN/SAC or code,
   quantity, rate, amount), subtotal, tax lines (CGST, SGST, IGST, VAT or sales tax, with rate and amount) and total.
3. Checks run on the entry and flag doubts, in words, next to the field:
   - required fields are filled
   - quantity x rate = amount on every line
   - the lines add up to the subtotal
   - each tax amount matches its rate, CGST comes with an equal SGST, IGST is not mixed with them
   - subtotal + tax = total
   - dates make sense (not in the future, not very old, due date not before the invoice date)
   - day and month order, when a date could be read both ways
   - duplicate: same supplier and invoice number as an earlier invoice
   - tax id format, including the GSTIN check digit
   - empty fields that an invoice usually has
   - a confidence mark for every field; low confidence is flagged
4. A person reviews the entry next to the page image, edits what is wrong, and clicks **Approve** or **Send back**.
   If checks are still open, approving needs a second, explicit click.
5. Only approved entries are exported, to `data/exports/approved_entries.csv` (one row per line item) and
   `approved_entries.json`. The audit log records who approved, when, which fields were changed by hand,
   and which open checks were accepted.

The **Batch test** page runs the reading engine and the checks on all sample invoices and compares every
field with the known right answer.

## Run it

You need Python 3.10 or newer.

1. Get the code (clone or download and unzip).
2. Start it:
   - Windows: double-click `run.bat` (or run it in a terminal)
   - Linux or macOS: `./run.sh`

Then open http://127.0.0.1:8000. The first start creates a `.venv` folder and installs the requirements.

Optional: install [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) and put it on your PATH to read
scanned pages and photos with the offline engine. Without it, only PDFs with a text layer can be read offline.

## How reading works

There are two reading engines behind one interface (`app/engines/`).

- **Offline engine** (default). Takes the words and their positions from the PDF text layer, or from Tesseract OCR
  when a page has no text layer, groups them into lines, and fills the entry with plain rules: known labels such as
  "Invoice No" or "Due date" (on the same line or just below), the line item table under a header row with
  description, quantity and amount columns, and total and tax lines by their labels. No key, no network, no cost.
- **Language model engine**. Sends the page images (and the PDF text, when there is one) to a hosted vision model
  through an OpenAI compatible API, and asks for the entry back as JSON that must match a schema, with a
  confidence for each field. It needs an API key and each invoice costs money. The evaluation report counts the
  tokens and the cost.

Measured on the 17 sample invoices on 2026-12-05 (reports in `reports/`):

| | Offline engine | Language model engine (default model) |
|---|---|---|
| Invoices with every field right | 14 of 17 | 14 of 17 |
| Fields right | 166 of 187 (89%) | 184 of 187 (98%) |
| Invoices with a wrong field that was not flagged | 1 | 0 |
| Planted problems caught by the checks | 7 of 7 | 6 of 7 |
| Low resolution photo (inv06) | 4 of 11 fields | 11 of 11 |
| Layout the rules were not written for (inv16, inv17) | 4 of 11 each | 11 and 10 of 11 |
| Seconds per invoice | 0.2 | 3.5 |
| Cost | none | $0.0426 for the 17, about $0.0025 per invoice |

The model's three misses are all the same: it left the currency empty on Indian invoices that do not print it
(it was told not to guess). The checks flag that as a missing required field. In a later read of inv17 the same
model did fill in INR: answers can change from one run to the next, even at temperature 0.

Both engines feed the same checks and the same review screen. The checks do not trust either engine.

## Configuration

Everything about engines and models lives in one file: `config/models.yaml`.

- `default_engine`: `offline` or `model`.
- `checks`: tolerances and the low confidence threshold.
- `model_engine`: which model to use, timeout, how many pages to send, image resolution.
- `providers`: base URL and the name of the environment variable that holds the key. The default provider is
  OpenRouter (OpenAI compatible), so one key reaches many models.
- `models`: model ids with input and output prices per million tokens, and the date they were checked.
  The listed models are `google/gemini-3.5-flash-lite` (default), `openai/gpt-4.1-mini` and
  `mistralai/mistral-small-3.2-24b-instruct`, with prices from
  OpenRouter's public model list on 2026-12-05. Prices change; check them before you rely on them.

The key is read at run time from the environment, or from a `.env` file in the project folder, for example:

```
OPENROUTER_API_KEY=...
```

`.env` is git-ignored. The key is never printed, logged or returned by the app.

## Evaluate

```
python scripts/evaluate.py                    # offline engine
python scripts/evaluate.py --engine model     # language model engine: needs a key and costs money
```

This writes `reports/<date>-<engine>.md` and `.json`: match rate per field, pass or fail per invoice with the
reason, seconds per invoice, and for the model engine tokens and cost. Failures are listed, not hidden.

## Sample invoices

`samples/generate.py` makes the 17 sample invoices and a ground truth JSON for each (`samples/truth/`).
They include hard cases on purpose: a scanned and skewed page with no text layer, a low resolution phone photo,
a two page invoice, totals that do not add up, a missing invoice number, unusual date formats, US dollars with
a month-first date, euros with decimal commas, pounds with VAT, a duplicate, a wrong GSTIN check digit, wrong tax
maths, and two invoices in a layout the offline rules were not written for (inv16, inv17).

To make them again: `pip install -r requirements-dev.txt` then `python samples/generate.py`.

## Tests

```
pip install -r requirements-dev.txt
python -m pytest -q
```

The language model engine is tested against a fake provider, so the tests need no key and no network.
GitHub Actions runs the tests and the offline evaluation on every push and once a week.

## Known limits

- The offline rules were written while looking at the sample layouts. They read 14 of the 17 samples fully right,
  but they fail on the two layouts they were not tuned for (most fields empty, though flagged). Expect the same on
  real invoices from new suppliers. This is the main reason the language model engine exists.
- OCR on a low resolution photo gets many fields wrong. One error, a stray space inside an invoice number, is
  not flagged by any check: only the person comparing with the page can catch it.
- The language model engine was measured once, on 17 invented invoices, with one model (table above). That is a
  small test. Answers can change between runs and model versions, so keep the checks and the person in the loop.
- The language model engine leaves the currency empty when it is not printed, and it does not raise the
  day/month doubt: on the US invoice (inv10) it read 12/02/2026 right, but the planted "which order?" flag did not fire.
- Offline numbers depend on the Tesseract version: with Tesseract 4.1 the stray space in inv06 was flagged as low
  confidence, with 5.3 it was not.
- Day and month order is assumed from the currency: day first for INR, EUR and GBP, month first for USD (and flagged).
- Multi-rate GST invoices (different rates on different lines) will fail the tax maths check, because the check
  compares each tax line with the whole subtotal.
- Round-off lines, discounts, freight and TDS lines are not modelled yet.
- Duplicate detection only compares supplier and invoice number among invoices added to this app.
- No login: the name typed in the header is what goes into the audit log. Run it on one machine for one team.
- Files up to 20 MB, PDF, PNG and JPG. The model engine sends at most 4 pages.

## Open source

This project is completely open source. Use it, change it, or build on it.

To request a feature or report a wrong read, open an issue on this repository. Requests that make sense for this
tool get added.

## Licence

MIT. See `LICENSE`. Fonts in `app/static/fonts/` are under the SIL Open Font License (files included).
