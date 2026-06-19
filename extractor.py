"""Extract structured rent roll and operating statement data from OM PDFs.

The pipeline is:
  1. Pull raw text (and tables) out of the PDF with pdfplumber.
  2. Hand that text to the Anthropic API with the OfferingMemorandum schema.
  3. Parse the model's JSON response back into Pydantic models.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pdfplumber
from anthropic import Anthropic

from schema import OfferingMemorandum

# Latest, most capable model as of the knowledge cutoff.
MODEL = "claude-opus-4-8"

SYSTEM_PROMPT = """\
You are a commercial real estate analyst extracting data from multifamily offering memoranda. Follow these rules exactly:

- Return ONLY valid JSON matching the schema. No prose, no markdown fences, no commentary.
- Capture every unit in the rent roll. If the rent roll spans multiple pages, extract ALL units — do not stop early.
- Keep base_rent and RUBS as separate fields. Never combine them into one number.
- For units with $0 rent, return 0.0 — not null.
- For unsigned or pending leases, return null for lease_expiration — do not fabricate a date.
- Tag each unit's asset_type as 'residential' or 'retail'.
- Capture tenant regulatory status exactly as written: FM, RS, or RC.
- If an operating statement has multiple time periods (e.g. T-12 Actuals, Year One, Year Two), capture the T-12 actuals column first. Set period_basis to describe which column you captured.
- Every operating statement line item MUST have its category set to exactly one of 'income', 'expense', or 'subtotal'. Never leave category null or empty. Use 'subtotal' for aggregate lines such as Total Rental Income, Effective Gross Income, Total Operating Expenses, and Net Operating Income.
- If a field is absent from the document, return null. Never infer or fabricate values.
- NOI must equal EGI minus total operating expenses. If the document states a NOI figure, capture it exactly.
"""


def extract_pdf_text(pdf_path: str | Path) -> str:
    """Return the concatenated text and tables of every page in the PDF.

    For each page we capture both the plain text (via extract_text) and any
    tables (via extract_tables). Tables are rendered as pipe-delimited rows so
    the column structure survives into the prompt — rent rolls and T-12s are
    almost always tables, and flattened text alone loses their alignment.
    """
    pages: list[str] = []
    with pdfplumber.open(pdf_path) as pdf:
        for i, page in enumerate(pdf.pages, start=1):
            text = page.extract_text() or ""
            sections = [f"--- Page {i} ---", text]

            tables = page.extract_tables() or []
            for t_idx, table in enumerate(tables, start=1):
                sections.append(f"[Table {i}.{t_idx}]")
                sections.append(_format_table(table))

            pages.append("\n".join(sections))
    return "\n\n".join(pages)


def _format_table(table: list[list[str | None]]) -> str:
    """Render a pdfplumber table as pipe-delimited rows, one row per line."""
    rows: list[str] = []
    for row in table:
        cells = [(cell or "").replace("\n", " ").strip() for cell in row]
        rows.append(" | ".join(cells))
    return "\n".join(rows)


def extract_om(pdf_path: str | Path, client: Anthropic | None = None) -> OfferingMemorandum:
    """Extract a structured OfferingMemorandum from a PDF file."""
    client = client or Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY"))
    document_text = extract_pdf_text(pdf_path)

    schema_json = json.dumps(OfferingMemorandum.model_json_schema(), indent=2)
    user_prompt = (
        "Extract the rent roll and operating statement from the following "
        "offering memorandum. Respond with a single JSON object that conforms "
        f"to this JSON schema:\n\n{schema_json}\n\n"
        "Respond with JSON only — no prose, no markdown fences.\n\n"
        f"=== OFFERING MEMORANDUM TEXT ===\n{document_text}"
    )

    message = client.messages.create(
        model=MODEL,
        max_tokens=16000,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_prompt}],
    )

    raw = "".join(block.text for block in message.content if block.type == "text")
    return OfferingMemorandum.model_validate_json(_strip_fences(raw))


def _strip_fences(text: str) -> str:
    """Remove ```json fences if the model wrapped its response."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text
        text = text.rsplit("```", 1)[0]
    return text.strip()
