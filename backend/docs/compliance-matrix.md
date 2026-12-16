# Technical Compliance Matrix (TCM)

Evaluates **vendor technical offers against one RFQ** and produces a Technical Compliance Matrix
(`.xlsx`). The RFQ is either a **generated RFQ Package** of the project or an **RFQ file uploaded
with the request**, for example a reviewed and corrected RFQ. An uploaded RFQ is converted in memory
like the offers and is never stored. For every RFQ row and every vendor it records the Vendor Offer, a Status
(`Comply` / `Review` / `Non-Comply` / `N/A`), Reasoning, Technical Remarks, the Vendor Source (file
plus PDF page) and a Confidence %.

The evaluator persona and its rules are the **TCM v5.2 system prompt**
(`src/app/agents/llm/tcm_system_prompt.md`). The output contract is
`src/app/services/compliance/tcm_matrix.schema.json`, mirrored by the Pydantic models in
`src/app/schemas/compliance.py`; a test keeps the two in step.

## Engineer workflow

1. Have an RFQ ready: generate an RFQ Package for the equipment (see `rfq-generation.md`), or use
   your own RFQ file, such as a generated package you downloaded and corrected.
2. On the project page, click **Compliance Matrix**. Choose **Generated RFQ Package** and pick one,
   or choose **Upload RFQ file** and drop the file. Then add each vendor with its offer files.
3. Wait for the single LLM evaluation, typically 10–30 minutes. The matrix appears in the project's
   Documents with `doc_type = "Compliance Matrix"`.

## API

`POST /api/v1/projects/{project_id}/compliance-matrices` (multipart) returns **201** with a
`ComplianceMatrixResponse`.

| Field | Type | Meaning |
|---|---|---|
| `rfq_document_id` | form, UUID, optional | A document of this project with `doc_type == "RFQ Package"` |
| `rfq_file` | file, optional | An RFQ uploaded for this run only (same formats as offers; never stored) |
| `offer_files` | files, 1..N | Every offer file of every vendor |
| `offer_vendors` | form, list[str] | The vendor of each file, **same count and order** as `offer_files` |
| `title` | form, optional | Matrix title requested from the model (max 200 characters) |

Vendors are grouped by name in order of first appearance; that order is the matrix column order.

Response:

```json
{
  "document": { "...": "DocumentRead of the stored matrix" },
  "summary": {
    "title": "...", "note": "...", "rows_total": 207,
    "vendors": [{"vendor": "AERZEN", "comply": 49, "review": 153, "non_comply": 2, "na": 3}],
    "coverage_repaired": false, "coverage_note": null
  }
}
```

| Status | Cause |
|---|---|
| 404 | Project missing; RFQ document missing or not in this project |
| 422 | Neither or both of `rfq_document_id` / `rfq_file`; not an RFQ Package; an unreadable uploaded RFQ (the detail names the file); `offer_files` / `offer_vendors` mismatch; blank, overlong (more than 100 characters) or unsafe (`"` `<` `>`) vendor name; two names that differ only by case; more than `TCM_MAX_VENDORS` vendors or `TCM_MAX_OFFER_FILES` files; an unreadable offer (scanned PDF, corrupt file, non-UTF-8 text, no text) — the detail names the file; an unreadable RFQ Package |
| 415 | Offer or uploaded-RFQ extension not in `ALLOWED_OFFER_EXTENSIONS` |
| 413 | An offer or uploaded RFQ over `MAX_UPLOAD_SIZE_MB`, or the assembled input over `TCM_MAX_INPUT_CHARS` |
| 503 / 400 | LLM unavailable (transient) / LLM rejected the request (fatal) |
| 502 | The model's JSON is not a valid matrix; storage read or write failed |

## Flow (`api/v1/compliance.py`)

1. **Validate the form.** Exactly one RFQ source must be given. Then the project is loaded, plus the
   RFQ Package when one was chosen. The DB session is closed before any long work, as in RFQ
   generation, so the pooled connection isn't reaped mid-run.
2. **Convert the RFQ.** It is converted before the offers, so a bad RFQ fails fast. No other project
   document is read.
   - **Generated RFQ Package:** its stored `.xlsx` is downloaded and converted to Markdown
     (`services/compliance/ingest.convert_rfq_xlsx`).
   - **Uploaded RFQ file:** converted exactly like an offer (`ingest.convert_offer(…, kind="RFQ")`,
     step 3). A PDF RFQ therefore gets page markers. The file is never stored.
3. **Convert the offers on the fly** (`ingest.convert_offer`, at most 4 at a time). Each upload is
   spooled to a temp file by `ingestion.validation.spool_upload`, which enforces the size cap and,
   for binary types, the magic-byte check. It is converted and the temp file is deleted.
   **Offers are never stored, classified or persisted.**
   - **PDF:** converted per page (`pdf_text.extract_pdf_pages`), with each page preceded by
     `<<<DOC id="<file>" PAGE="<n>">>>`, so the model can cite `<file> – PDF p.<n>`.
   - **DOCX / XLSX / XLS:** the intake parsers, plus one page-less `<<<DOC id="<file>">>>` marker.
   - **MD / TXT:** a strict UTF-8 decode (BOM allowed; NUL bytes rejected).
4. **Assemble the message** (`ingest.build_user_message`): `<rfq>…</rfq>`, then one
   `<vendor name="…">…</vendor>` block per vendor, then the optional title instruction. It is
   checked against `TCM_MAX_INPUT_CHARS`.
5. **Evaluate** (`evaluator.evaluate_compliance`) with **one** LLM call for all vendors, as the
   prompt is designed (rows are extracted once, and its self-audit compares rule consistency across
   vendors). Where the model supports it, the reply is constrained to the matrix JSON schema (see
   [Structured outputs](#structured-outputs)). Either way it is parsed with the same tolerant
   `raw_decode` scan as RFQ generation, then validated as `TcmMatrix`.
6. **Coverage check** (`evaluator.check_coverage`, deterministic). Every row ends up with exactly
   one evaluation per supplied vendor, in vendor order:
   - Wrong order is fixed.
   - Duplicates and unknown vendors are dropped.
   - A missing evaluation becomes an application-marked `Review` with confidence 0 and the remark
     "Re-run evaluation: …". It is never a guessed verdict.
   - Any repair is appended to the matrix note and returned as `coverage_note`.
7. **Render** (`renderer.render_tcm`, off the event loop). It fills the South MED TCM layout:
   - Rows 1–2 hold the title and note; rows 3–4 the block and column headers.
   - Columns A–D are the RFQ, E is a separator, then each vendor gets 6 columns plus a separator,
     with at least 4 vendor slots.
   - Status cells are coloured and confidence is shown as a percentage. The template is built in
     code (`build_default_template`).
8. **Store** (`services/outputs.store_generated_xlsx`, shared with RFQ generation). The file is
   uploaded as `projects/{pid}/documents/{did}/TCM_<rfq stem>.xlsx` and a persistent `documents`
   row is inserted with `doc_type="Compliance Matrix"`. If the row fails to persist, the uploaded
   object is removed.

Generated documents (`RFQ Package`, `Compliance Matrix`) are excluded from RFQ-generation source
context (`outputs.GENERATED_DOC_TYPES`).

## LLM configuration

A dedicated router (`services/compliance/llm.build_tcm_router`, `app.state.tcm_router`) uses the
same `PRIMARY_MODEL` / `FALLBACK_MODEL` as RFQ generation. The TCM prompt is the **only** system
rule: the F-04 RFQ-extraction rules are not sent.

`TCM_REASONING_EFFORT` defaults to **`high`**. OpenRouter silently remaps a level a model does not
support, so pick a native one. As listed on OpenRouter's `/api/v1/models` (2026-10):

| Model | Native efforts | Notes |
|---|---|---|
| `z-ai/glm-5.3-flash` | `low`, `high`, `max` | Reasoning is mandatory (default `max`). `medium` is not native; `none` omits the parameter, so it runs at `max`. |
| `anthropic/claude-opus-4.8` | `none` … `xhigh`, `max` | Default `high`. |

A real run on a 3-sheet blower RFQ (207 rows) with two vendors and about 20k input tokens took
about 24 minutes on GLM 5.3 Flash at `high`.

### Structured outputs

Both TCM clients carry `tcm_matrix.schema.json` (already in the `{name, strict, schema}` shape
OpenRouter expects). Whether it is sent depends on `TCM_STRUCTURED_OUTPUT`:

| Mode | Behaviour |
|---|---|
| `auto` (default) | Look the model up in OpenRouter's catalogue (`models.list_async(supported_parameters="structured_outputs")`, cached for an hour). Send the schema only if the model is listed. |
| `on` | Always send the schema. |
| `off` | Never send it (free-text JSON, as before). |

When the schema is sent, the request carries
`response_format={"type": "json_schema", "json_schema": …}` and `provider.require_parameters=true`.
The second makes OpenRouter route only to endpoints that enforce the schema; without it,
OpenRouter silently drops `response_format` on endpoints that don't support it. Primary and
fallback decide independently, and each call logs whether the schema was enforced.

Safety nets:
- **Lookup failure.** If the catalogue can't be reached, the model is treated as unsupported and
  the free-text path is used. Failures aren't cached, so the next call tries again.
- **Rejected request.** If a structured request is refused with 400 or 404 (for example the
  model's endpoints changed since the lookup), the call is retried once without the schema, and
  that client stops sending it.

What the schema guarantees: well-formed JSON with no surrounding prose, every field present, no
extra keys, `status` limited to the four values, and `confidence` an integer.

What the code still checks:
- `confidence` is 0–100. Strict schemas don't allow `minimum`/`maximum`.
- Each row has exactly one evaluation per supplied vendor (`check_coverage`).

The schema shapes the output; it doesn't change the verdicts. Their consistency still depends on
the prompt and the model.

## Settings

| Setting | Default | Purpose |
|---|---|---|
| `TCM_REASONING_EFFORT` | `high` | Reasoning effort for the TCM call |
| `TCM_STRUCTURED_OUTPUT` | `auto` | Enforce the matrix JSON schema: `auto` / `on` / `off` (see above) |
| `TCM_MAX_VENDORS` | `6` | Vendors per matrix |
| `TCM_MAX_OFFER_FILES` | `30` | Offer files per matrix |
| `TCM_MAX_INPUT_CHARS` | `2000000` | Assembled RFQ + offers (about 500k tokens; both models have 1M context) |
| `ALLOWED_OFFER_EXTENSIONS` | `.pdf,.docx,.xlsx,.xls,.md,.txt` | Offer formats |

## PDF conversion fix: pages dropped by pymupdf4llm

Some vendor PDFs (for example ERP-exported quotations) draw the page background as vector graphics.
`pymupdf4llm` then treats the text as part of the graphic and returns an empty page although the
text layer is intact. A Robuschi quotation lost 9 of its 12 pages, including all its technical data.

`pdf_text.extract_pdf_pages` compares each converted page with the raw text layer. When less than
half the text survived, it re-converts that page with `ignore_graphics=True`, and falls back to the
plain text layer if that also fails. `extract_pdf_markdown` is built on it, so **normal document
uploads get the fix too**. Documents uploaded before the fix keep their stored Markdown; re-upload
them to benefit.

## Offline runs

`scripts/eval_tcm.py <sample_dir> [--effort high] [--structured auto] [--dry-run]` runs the same
service code on a local folder (`rfq/` holding one RFQ file: an RFQ Package `.xlsx`, or any offer
format, converted as an uploaded RFQ would be; plus `vendors/<NAME>/`) without
the UI, the database or storage, and writes `tcm_result.json` and `tcm_matrix.xlsx` to `--out`.
`--dry-run` converts and sizes the request and reports whether structured outputs would be used for
the primary and fallback models. It calls only the model catalogue, not the LLM.

## Limits and follow-ups

- **Synchronous request.** The call stays open for the whole run; there is no background-job
  endpoint (the same as RFQ generation).
- **Structured outputs depend on the model.** On a model OpenRouter doesn't list as supporting
  them, the schema is enforced only by validation after the reply.
- **No OCR.** Scanned offers are rejected with a 422 that names the file.
- **No real styled template.** A real "TCM Template.xlsx" can be passed to `render_tcm(matrix,
  template)` once one is available.
