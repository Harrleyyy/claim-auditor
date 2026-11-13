# claim-auditor

A Claude skill that fact-checks the numbers in financial research reports against the companies' own SEC filings.

AI-written stock analyses often sound right and are wrong in places that matter: a growth rate from the wrong fiscal year, millions read as billions, a non-GAAP figure presented as GAAP. `claim-auditor` checks every figure against the source and returns:

| Verdict | Meaning |
|---|---|
| ✅ confirmed | Matches the filed XBRL value within the claim's rounding |
| ⚠️ mismatch | Filed value differs (with deviation, likely scale errors flagged) |
| ❌ not found | The company or period exists, but no filed value was found |
| ➖ not verifiable | Non-GAAP, segment, guidance, market data, or a non-SEC company |

## Why a script decides, not the model

Other skills ask the model to "double-check" its numbers, which lets a model confirm its own mistakes. Here the work is split:

1. **Claude** extracts each number from the report into structured JSON (company, metric, period, value, scale) and copies it without correcting it.
2. **`audit.py`** downloads the SEC `companyfacts` data, resolves fiscal periods, recomputes growth rates, margins, free cash flow and Q4 values, and assigns the verdict with an explicit tolerance.

Every row in the report links to the filing it was checked against.

## Install

Requires Python 3.9+. No third-party packages.

```bash
git clone https://github.com/<you>/claim-auditor
cp -r claim-auditor/claim-auditor ~/.claude/skills/
```

Set a SEC User-Agent (the SEC requires a name and contact e-mail):

```bash
cp .env.example .env   # then edit it
```

## Use

In Claude Code: *"Audit the numbers in `nvda-deep-dive.md`."*

Or run the script directly on a claims file:

```bash
python claim-auditor/scripts/audit.py claim-auditor/examples/claims.example.json --out audit-report.md
```

## What it covers (v0.1)

- US GAAP and IFRS filers with XBRL data at the SEC (10-K, 10-Q, 20-F, 40-F)
- About 20 metrics: revenue, gross profit, operating and net income, EPS, cash flow, capex, free cash flow, R&D, SG&A, buybacks, dividends per share, assets, liabilities, equity, cash, long-term debt, inventory. Any other XBRL tag can be checked via `concept`.
- Value, year-over-year growth and margin claims
- Fiscal years that differ from calendar years, Q4 derivation, restated comparatives

Not covered: non-GAAP figures, segment data, guidance, share prices, companies that do not file with the SEC. Planned: Form 4 insider transactions.

## Tests

```bash
python -m unittest discover -s tests
```

## Disclaimer

A verification aid, not investment advice. XBRL data can contain filer errors; the linked filing is authoritative.
