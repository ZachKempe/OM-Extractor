# OM Extractor

A Python tool that extracts rent roll and operating statement data from multifamily offering memorandum PDFs and runs institutional-grade validation checks on the extracted data.

Built to automate the most time-consuming manual task in acquisitions screening — pulling structured financial data out of broker PDFs and verifying internal consistency before underwriting begins.

## What it does

1. **Extracts** property summary, rent roll, and operating statement data from any multifamily OM PDF using pdfplumber and the Claude API
2. **Validates** the extracted data against eight reconciliation checks an analyst would run by hand
3. **Outputs** a formatted Excel workbook with four tabs: Property Summary, Rent Roll, Operating Statement (A.CRE format), and Validation Report

## Validation checks

| Check | Logic | Verdict |
|-------|-------|---------|
| Unit Count Tie | Stated unit count vs rent roll rows | Exact match → PASS |
| NOI Recompute | EGI − OpEx vs stated NOI | Within 0.5% → PASS, ≤2% → WARN |
| EGI Recompute | Income components vs stated EGI | Within 0.5% → PASS, ≤2% → WARN |
| Rental Income Tie | GPR less deductions vs stated rental income | Within 0.5% → PASS, >10% → WARN with explanation |
| Expense Ratio | OpEx / EGI | 30–60% → PASS, outside → WARN |
| Management Fee | Stated fee vs stated % × EGI | Within 10% → PASS |
| Rent Roll GPR Tie | Annualized rent roll vs stated GPR | Within 5% → PASS |
| Expense Per Unit Sanity | OpEx / units | $3,000–$20,000 → PASS |

## Tested on

Three real broker OMs across three formats:
- **Marcus & Millichap** — 1323 S Michigan Ave, Chicago IL (30 units, clean T-12)
- **Cushman & Wakefield** — 59 Thompson St, New York NY (33 residential + 2 retail, rent-regulated units)
- **Ellsbury Group** — Everett Apartments, Chicago IL (39 units, RUBS, multi-page rent roll)

**Extraction accuracy:** 100% unit count, 100% NOI, correct handling of $0 rent-controlled units, RUBS separated from base rent, multi-page rent rolls extracted completely.

## Key findings from validation

- **Thompson Street:** Tool flagged unit count mismatch — broker's stated count excluded 2 retail units present in the rent roll
- **Everett Apartments:** Tool identified broker used market rents as GPR base — 5.4% gap between annualized rent roll and stated GPR represents the loss-to-lease position

## Setup

```bash
git clone https://github.com/yourusername/om-extractor
cd om-extractor
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
export ANTHROPIC_API_KEY="your-key-here"
```

## Usage

```bash
python main.py path/to/offering-memo.pdf
```

Outputs a formatted Excel file in the same directory.

## Stack

- Python 3.9
- pdfplumber — PDF text and table extraction
- Anthropic Claude API — structured data extraction
- Pydantic — schema validation
- openpyxl — Excel output

## Why I built this

Acquisitions analysts spend significant time manually extracting rent rolls and operating statements from broker PDFs before underwriting can begin. This tool automates that extraction and adds a validation layer that catches internal inconsistencies — broker GPR that doesn't tie to the rent roll, NOI figures that don't reconcile, expense ratios outside plausible bands — before they propagate into a model.

The validation logic encodes the same tie-out checks an experienced analyst runs by hand. Building it required understanding not just how to extract data, but what the data means and where brokers commonly introduce inconsistencies, intentionally or otherwise.
