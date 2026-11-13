# claims.json schema

```json
{
  "report": "NVDA deep dive, June 2024",
  "claims": [
    {
      "id": "c1",
      "quote": "Revenue grew 126% to $60.9 billion in fiscal 2024.",
      "ticker": "NVDA",
      "metric": "revenue",
      "type": "value",
      "fiscal_year": 2024,
      "fiscal_period": "FY",
      "value": 60.9,
      "scale": "billion"
    }
  ]
}
```

## Fields

| Field | Required | Meaning |
|---|---|---|
| `id` | yes | Any unique string, used in the report table. |
| `quote` | yes | The sentence from the report, verbatim. |
| `ticker` | yes | US ticker as listed on the SEC (`BRK.B` and `BRK-B` both work). |
| `metric` | one of | A key from `scripts/concepts.json`. |
| `concept` | one of | A raw XBRL tag such as `"us-gaap:InventoryNet"`. Needs `kind` (`"duration"` or `"instant"`) and `unit` (`"USD"`, `"USD/shares"`, `"shares"`). |
| `type` | no | `"value"` (default), `"growth"` (year-over-year change in %), `"margin"` (metric ÷ denominator in %). |
| `denominator` | no | For `margin` only. Default `"revenue"`. |
| `fiscal_year` | yes* | Company fiscal year, as in the filing. |
| `fiscal_period` | yes | `"FY"`, `"Q1"`, `"Q2"`, `"Q3"`, `"Q4"`. |
| `period_end` | no | `"YYYY-MM-DD"`. Overrides `fiscal_year` for finding the period. *Then `fiscal_year` may be omitted, except for `growth`. |
| `value` | yes | The number exactly as written. Percent claims: `126` for 126%. Negative numbers for losses. |
| `scale` | no | `"thousand"`, `"million"`, `"billion"`, `"trillion"` or omitted. Ignored for `growth` and `margin`. |
| `currency` | no | Default `"USD"`. Use the reporting currency for 20-F filers (e.g. `"EUR"`, `"TWD"`). |
| `approx` | no | `true` when the report says "about", "roughly", "~". Widens tolerance to 2%. |
| `unverifiable_reason` | no | Set for non-GAAP, segment, guidance, estimates, market data, non-SEC companies. The script then skips the lookup and reports ➖ with this reason. |

## Examples

```json
{"id": "g1", "quote": "Revenue grew 126%", "ticker": "NVDA", "metric": "revenue",
 "type": "growth", "fiscal_year": 2024, "fiscal_period": "FY", "value": 126}

{"id": "m1", "quote": "gross margin of 72.7%", "ticker": "NVDA", "metric": "gross_profit",
 "type": "margin", "fiscal_year": 2024, "fiscal_period": "FY", "value": 72.7}

{"id": "b1", "quote": "cash of $7.3B at year end", "ticker": "NVDA", "metric": "cash",
 "fiscal_year": 2024, "fiscal_period": "FY", "value": 7.3, "scale": "billion"}

{"id": "n1", "quote": "adjusted EPS of $5.16", "ticker": "NVDA", "metric": "eps_diluted",
 "fiscal_year": 2024, "fiscal_period": "FY", "value": 5.16,
 "unverifiable_reason": "non-GAAP figure"}

{"id": "x1", "quote": "Rheinmetall sales of EUR 9.8bn", "ticker": "RHM", "metric": "revenue",
 "fiscal_year": 2024, "fiscal_period": "FY", "value": 9.8, "scale": "billion", "currency": "EUR",
 "unverifiable_reason": "company does not file with the SEC"}
```
