"""Offline Technical Compliance Matrix run — the app's TCM service on a local sample folder.

A **developer tool**, not part of the test suite: it makes a real LLM call and needs sample data.
It runs exactly the code the ``POST /projects/{id}/compliance-matrices`` endpoint uses
(``app.services.compliance``) without the UI, the database or Supabase Storage — outputs go to
the local ``--out`` directory only. Kept outside ``src/`` (like ``eval_rfq.py``) so the pre-commit
gates do not run against it.

Usage
-----
    cd backend
    uv run python scripts/eval_tcm.py <sample_dir> [--effort high] [--structured auto] [--dry-run]

Expected ``<sample_dir>`` layout::

    <sample_dir>/
      rfq/                     # exactly one RFQ file: an RFQ Package .xlsx, or PDF/Word/MD/...
      vendors/<VENDOR NAME>/   # one folder per vendor (folder name = vendor name in the matrix)
      project_rules.md         # optional, sent as <project_rules>

Writes ``tcm_result.json`` and ``tcm_matrix.xlsx`` (and ``tcm_raw.txt`` if the model's reply does
not parse) to ``--out``.
"""

import argparse
import asyncio
import sys
from pathlib import Path
from typing import get_args

from openrouter import OpenRouter

from app.agents.llm.capabilities import supports_structured_outputs
from app.core.config import LLMReasoningEffort, StructuredOutputMode, get_settings
from app.services.compliance.evaluator import TcmParseError, evaluate_compliance, summarize
from app.services.compliance.ingest import (
    SourceFile,
    VendorPackage,
    build_user_message,
    convert_offer_path,
    convert_rfq_xlsx,
)
from app.services.compliance.llm import build_tcm_router, load_tcm_prompt
from app.services.ingestion.validation import UploadValidationError

_CHARS_PER_TOKEN = 4  # rough average; good enough for a size estimate


def _tokens(text: str) -> int:
    return len(text) // _CHARS_PER_TOKEN


async def _report_structured_output(open_router: OpenRouter, models: list[str], mode: str) -> None:
    for model in models:
        if mode == "auto":
            used = await supports_structured_outputs(open_router, model)
            decision = "yes (supported)" if used else "no (not supported or lookup failed)"
        else:
            decision = "yes (forced)" if mode == "on" else "no (disabled)"
        print(f"Structured outputs for {model}: {decision}")


def _load_rfq(rfq_dir: Path, allowed: list[str]) -> SourceFile:
    files = [p for p in sorted(rfq_dir.iterdir()) if p.is_file() and p.suffix.lower() in allowed]
    if len(files) != 1:
        raise SystemExit(f"{rfq_dir} must contain exactly one RFQ file (found {len(files)})")
    path = files[0]
    if path.suffix.lower() == ".xlsx":
        return convert_rfq_xlsx(path.name, path.read_bytes())  # a generated RFQ Package
    # Any other format is converted exactly like an RFQ uploaded in the app.
    return convert_offer_path(str(path), path.name, path.suffix.lower())


def _load_vendors(vendors_dir: Path, allowed: list[str]) -> list[VendorPackage]:
    packages = []
    for folder in sorted(p for p in vendors_dir.iterdir() if p.is_dir()):
        files = [
            convert_offer_path(str(p), p.name, p.suffix.lower())
            for p in sorted(folder.iterdir())
            if p.is_file() and p.suffix.lower() in allowed
        ]
        if not files:
            raise SystemExit(f"vendor folder {folder.name!r} has no supported offer files")
        packages.append(VendorPackage(name=folder.name, files=files))
    if not packages:
        raise SystemExit(f"no vendor folders in {vendors_dir}")
    return packages


async def _run(args: argparse.Namespace) -> None:
    settings = get_settings().model_copy(
        update={"TCM_REASONING_EFFORT": args.effort, "TCM_STRUCTURED_OUTPUT": args.structured}
    )
    sample: Path = args.sample_dir
    rfq = _load_rfq(sample / "rfq", settings.ALLOWED_OFFER_EXTENSIONS)
    vendors = _load_vendors(sample / "vendors", settings.ALLOWED_OFFER_EXTENSIONS)
    rules_path = sample / "project_rules.md"
    rules = rules_path.read_text("utf-8") if rules_path.is_file() else None
    message = build_user_message(rfq, vendors, project_rules=rules, title=args.title)

    print(f"RFQ: {rfq.name} (~{_tokens(rfq.markdown):,} tokens)")
    for vendor in vendors:
        print(f"Vendor {vendor.name!r}:")
        for f in vendor.files:
            pages = f"{f.pages} page(s)" if f.pages else "no pages"
            print(f"    {f.name} ({pages}, ~{_tokens(f.markdown):,} tokens)")
    print(
        f"Request: ~{_tokens(load_tcm_prompt()):,} system + ~{_tokens(message):,} user tokens"
        f" (limit {settings.TCM_MAX_INPUT_CHARS:,} chars; this is {len(message):,})"
    )
    async with OpenRouter(api_key=settings.OPENROUTER_API_KEY.get_secret_value()) as open_router:
        models = [settings.PRIMARY_MODEL, settings.FALLBACK_MODEL]
        await _report_structured_output(open_router, models, settings.TCM_STRUCTURED_OUTPUT)
        if args.dry_run:
            return

        out: Path = args.out
        out.mkdir(parents=True, exist_ok=True)
        print(f"Calling {settings.PRIMARY_MODEL} (effort={settings.TCM_REASONING_EFFORT}) ...")
        try:
            matrix, report, xlsx = await evaluate_compliance(
                llm=build_tcm_router(settings, open_router),
                user_message=message,
                vendors=[v.name for v in vendors],
            )
        except TcmParseError as exc:
            (out / "tcm_raw.txt").write_text(exc.raw, encoding="utf-8")
            raise SystemExit(f"{exc} (raw response saved to {out / 'tcm_raw.txt'})") from exc

    print(report.summary())
    (out / "tcm_result.json").write_text(matrix.model_dump_json(indent=2), encoding="utf-8")
    (out / "tcm_matrix.xlsx").write_bytes(xlsx)
    summary = summarize(matrix, report)
    print(f"Rows: {summary.rows_total}")
    for v in summary.vendors:
        counts = f"Comply={v.comply} Review={v.review} Non-Comply={v.non_comply} N/A={v.na}"
        print(f"  {v.vendor}: {counts}")
    print(f"Written: {out / 'tcm_result.json'} and {out / 'tcm_matrix.xlsx'}")


def main() -> None:
    """Parse args and run one offline TCM evaluation."""
    parser = argparse.ArgumentParser(description="Run the TCM evaluation on a local sample.")
    parser.add_argument("sample_dir", type=Path, help="Directory holding rfq/ and vendors/")
    parser.add_argument("--out", type=Path, default=Path("out/tcm"), help="Output directory")
    parser.add_argument(
        "--effort",
        choices=list(get_args(LLMReasoningEffort)),
        default=get_settings().TCM_REASONING_EFFORT,
        help="Reasoning effort (GLM supports low/high/max natively; default: app setting)",
    )
    parser.add_argument(
        "--structured",
        choices=list(get_args(StructuredOutputMode)),
        default=get_settings().TCM_STRUCTURED_OUTPUT,
        help="Enforce the matrix JSON schema: auto = only where OpenRouter lists support",
    )
    parser.add_argument("--title", default=None, help="Matrix title to request from the model")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Convert, size and check structured-output support only; no LLM call",
    )
    args = parser.parse_args()
    if not args.sample_dir.is_dir():
        sys.exit(f"not a directory: {args.sample_dir}")
    try:
        asyncio.run(_run(args))
    except UploadValidationError as exc:
        sys.exit(f"offer conversion failed: {exc.detail}")


if __name__ == "__main__":
    main()
