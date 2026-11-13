---
name: claim-auditor
description: Audit a finished financial research report, stock analysis or AI-generated write-up by checking every number (revenue, EPS, cash flow, margins, growth rates, balance-sheet items) against the company's own SEC XBRL filings. A deterministic Python script decides each verdict (confirmed / mismatch / not found / not verifiable), not the model. Use when the user asks to fact-check, verify, audit or double-check figures in a report, analysis, memo, deep dive or thesis about US-listed companies, or says things like "are these numbers right", "check the numbers", "Zahlen prüfen", "verify against SEC".
---

# Claim Auditor

Checks the numbers in a report against SEC EDGAR XBRL data (`companyfacts` API). The split of work is the whole point of this skill:

- **You (Claude)** extract claims from the text into a structured JSON file. You do *not* judge whether they are correct.
- **The script** looks up the filed value, recomputes growth rates and margins, applies a rounding tolerance and assigns the verdict.

Never override, soften or "fix" a verdict the script produced. If you believe the script is wrong, say so separately and explain why, but leave its verdict in the report.

## Step 1: Extract claims

Read the report and write `claims.json` following `references/claims-schema.md`. Rules:

1. **One claim per number.** "Revenue grew 126% to $60.9B" is two claims: a `growth` claim (126) and a `value` claim (60.9 billion).
2. **Copy, never correct.** Record the number exactly as the report states it, including its rounding (`60.9`, not `60.922`). Keep the original sentence in `quote`.
3. **Fiscal periods as the report means them.** Use the company's own fiscal year (NVIDIA's FY2024 ends January 2024). If the report clearly means a calendar period or a specific balance-sheet date, set `period_end` instead of guessing.
4. **Use the metric names** from `scripts/concepts.json` (`revenue`, `net_income`, `eps_diluted`, `free_cash_flow`, ...). For a figure that has a known XBRL tag but no metric name, use `concept` (e.g. `"us-gaap:InventoryNet"`) with `kind` and `unit`.
5. **Include what cannot be checked, marked as such.** Non-GAAP figures (adjusted EPS, EBITDA unless the company tags it), segment data, guidance, analyst estimates, share prices, market cap, valuation multiples, and companies that do not file with the SEC (e.g. Rheinmetall, Siemens) get `"unverifiable_reason"`. They appear in the report as ➖, never as errors.
6. Skip numbers that are not factual claims about filings (price targets, your own scenarios, hypotheticals).

If a figure is ambiguous (which period? which share class?), note the ambiguity in `quote` context and pick the most literal reading. Do not drop it.

## Step 2: Run the audit

```bash
python <skill-dir>/scripts/audit.py claims.json --out audit-report.md --json audit-report.json
```

The script needs a SEC User-Agent with a name and contact e-mail. It reads `SEC_USER_AGENT` from the environment or from a `.env` file (current folder or the skill folder). If it is missing, the script stops with a message: ask the user to set it, e.g. `SEC_USER_AGENT="Jane Doe jane@example.com"`. Never invent one and never use an address the user has not given for this purpose.

Downloaded SEC data is cached for 24 hours in `~/.cache/claim-auditor`.

## Step 3: Present the result

1. Show the summary line and the table from `audit-report.md`.
2. For every ⚠️ mismatch, give the most likely cause in one sentence, labelled as your interpretation. Typical causes:
   - fiscal vs. calendar year mix-up
   - wrong scale (million vs. billion), which the script flags
   - the report used a non-GAAP or segment figure
   - the value was restated in a later filing (the script lists alternative filed values)
3. For ❌ not found, say what is missing (period not filed yet, tag not used by this company) and, if obvious, which `period_end` or `concept` would let a re-run check it.
4. Offer corrected wording for mismatched sentences, using the SEC value and the source link from the report.

## Limits (tell the user when relevant)

- Only companies filing XBRL with the SEC (10-K, 10-Q, 20-F, 40-F). Data starts around 2009.
- Q4 values are derived as full year minus the 9-month year-to-date value. This is not possible for per-share and average-share metrics, which are reported as ➖.
- Growth rates compare against the prior-year value as shown in the current filing (restated comparatives where available).
- Tolerance: the larger of the claim's own rounding and 0.5% for values; rounding plus 0.05 percentage points for percentages. `"approx": true` widens value tolerance to 2%.
- This is a verification aid, not investment advice.
