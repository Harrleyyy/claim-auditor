"""Offline tests for claim-auditor. Run: python -m unittest discover -s tests"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "claim-auditor" / "scripts"))
import audit  # noqa: E402

K10_24 = dict(fy=2024, fp="FY", form="10-K", filed="2024-02-21", accn="0000000001-24-000010")
K10_23 = dict(fy=2023, fp="FY", form="10-K", filed="2023-02-24", accn="0000000001-23-000010")
Q3_24 = dict(fy=2024, fp="Q3", form="10-Q", filed="2023-11-21", accn="0000000001-23-000050")

FY24 = dict(start="2023-01-30", end="2024-01-28")
FY23 = dict(start="2022-01-31", end="2023-01-29")


def fact(val, period, filing):
    return {"val": val, **period, **filing}


def companyfacts():
    usd = lambda facts: {"units": {"USD": facts}}  # noqa: E731
    g = {
        "RevenueFromContractWithCustomerExcludingAssessedTax": usd([
            fact(26_974e6, FY23, K10_23),
            fact(26_974e6, FY23, K10_24),
            fact(60_922e6, FY24, K10_24),
            fact(38_819e6, dict(start="2023-01-30", end="2023-10-29"), Q3_24),
            fact(18_120e6, dict(start="2023-07-31", end="2023-10-29"), Q3_24),
        ]),
        "GrossProfit": usd([fact(44_301e6, FY24, K10_24)]),
        "NetCashProvidedByUsedInOperatingActivities": usd([fact(28_090e6, FY24, K10_24)]),
        "PaymentsToAcquirePropertyPlantAndEquipment": usd([fact(1_069e6, FY24, K10_24)]),
        "Assets": usd([
            {"val": 65_728e6, "end": "2024-01-28", **K10_24},
            {"val": 41_182e6, "end": "2023-01-29", **K10_24},
        ]),
        "EarningsPerShareDiluted": {"units": {"USD/shares": [fact(11.93, FY24, K10_24)]}},
    }
    return {"cik": 1, "entityName": "Test Corp", "facts": {"us-gaap": g}}


def claim(**kw):
    base = {"id": "x", "quote": "q", "ticker": "TEST", "metric": "revenue", "fiscal_year": 2024,
            "fiscal_period": "FY", "type": "value"}
    base.update(kw)
    return base


class AuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        Path(cls.tmp.name, "TEST.json").write_text(json.dumps(companyfacts()), encoding="utf-8")
        cls.provider = audit.DirProvider(Path(cls.tmp.name))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def verdict(self, **kw):
        return audit.audit_claim(claim(**kw), self.provider)

    def test_value_confirmed_with_rounding(self):
        self.assertEqual(self.verdict(value=60.9, scale="billion")["verdict"], audit.CONFIRMED)

    def test_value_mismatch(self):
        r = self.verdict(value=61.9, scale="billion")
        self.assertEqual(r["verdict"], audit.MISMATCH)

    def test_scale_error_flagged(self):
        r = self.verdict(value=60.9, scale="million")
        self.assertEqual(r["verdict"], audit.MISMATCH)
        self.assertTrue(any("scale" in n for n in r["notes"]))

    def test_growth_confirmed(self):
        self.assertEqual(self.verdict(type="growth", value=126)["verdict"], audit.CONFIRMED)

    def test_growth_mismatch(self):
        self.assertEqual(self.verdict(type="growth", value=136)["verdict"], audit.MISMATCH)

    def test_q4_derived(self):
        r = self.verdict(fiscal_period="Q4", value=22.1, scale="billion")
        self.assertEqual(r["verdict"], audit.CONFIRMED, r["notes"])
        self.assertAlmostEqual(r["actual"], 22_103e6)

    def test_quarter_three_month_value(self):
        self.assertEqual(self.verdict(fiscal_period="Q3", value=18.12, scale="billion")["verdict"], audit.CONFIRMED)

    def test_free_cash_flow_derived(self):
        r = self.verdict(metric="free_cash_flow", value=27.0, scale="billion")
        self.assertEqual(r["verdict"], audit.CONFIRMED, r["notes"])

    def test_gross_margin(self):
        self.assertEqual(self.verdict(metric="gross_profit", type="margin", value=72.7)["verdict"], audit.CONFIRMED)

    def test_instant_balance_sheet(self):
        self.assertEqual(self.verdict(metric="total_assets", value=65.7, scale="billion")["verdict"], audit.CONFIRMED)

    def test_period_end_override(self):
        r = self.verdict(metric="total_assets", fiscal_year=None, period_end="2023-01-29", value=41.2, scale="billion")
        self.assertEqual(r["verdict"], audit.CONFIRMED, r["notes"])

    def test_eps(self):
        self.assertEqual(self.verdict(metric="eps_diluted", value=11.93)["verdict"], audit.CONFIRMED)

    def test_eps_q4_unverifiable(self):
        self.assertEqual(self.verdict(metric="eps_diluted", fiscal_period="Q4", value=4.93)["verdict"],
                         audit.UNVERIFIABLE)

    def test_unknown_ticker_unverifiable(self):
        self.assertEqual(self.verdict(ticker="RHM", value=9.8, scale="billion")["verdict"], audit.UNVERIFIABLE)

    def test_missing_year_not_found(self):
        self.assertEqual(self.verdict(fiscal_year=2019, value=1, scale="billion")["verdict"], audit.NOT_FOUND)

    def test_marked_unverifiable(self):
        r = self.verdict(value=5.16, metric="eps_diluted", unverifiable_reason="non-GAAP figure")
        self.assertEqual(r["verdict"], audit.UNVERIFIABLE)

    def test_cli_report(self):
        claims_path = Path(self.tmp.name, "claims.json")
        out = Path(self.tmp.name, "report.md")
        claims_path.write_text(json.dumps({"report": "t", "claims": [claim(value=60.9, scale="billion")]}),
                               encoding="utf-8")
        code = audit.main([str(claims_path), "--facts-dir", self.tmp.name, "--out", str(out)])
        self.assertEqual(code, 0)
        self.assertIn("✅ 1 confirmed", out.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
