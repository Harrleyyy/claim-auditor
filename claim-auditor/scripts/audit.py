#!/usr/bin/env python3
"""Claim Auditor: check numeric claims against SEC EDGAR XBRL data.

Standard library only. The verdict for every claim is computed here,
deterministically, so the language model that extracted the claims cannot
confirm its own numbers.

Usage:
    python audit.py claims.json [--out report.md] [--json report.json]
                                [--facts-dir DIR] [--fail-on-mismatch]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONCEPTS = {k: v for k, v in json.loads((HERE / "concepts.json").read_text(encoding="utf-8")).items()
            if not k.startswith("_")}

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
CACHE_TTL = 24 * 3600

SCALES = {"": 1, "unit": 1, "one": 1, "thousand": 1e3, "k": 1e3, "million": 1e6, "m": 1e6, "mn": 1e6,
          "mio": 1e6, "billion": 1e9, "b": 1e9, "bn": 1e9, "mrd": 1e9, "trillion": 1e12, "t": 1e12}

ANNUAL = (350, 380)
QUARTER = (80, 100)
NINE_MONTHS = (260, 285)

CONFIRMED, MISMATCH, NOT_FOUND, UNVERIFIABLE = "confirmed", "mismatch", "not_found", "unverifiable"
ICON = {CONFIRMED: "✅", MISMATCH: "⚠️", NOT_FOUND: "❌", UNVERIFIABLE: "➖"}
LABEL = {CONFIRMED: "confirmed", MISMATCH: "mismatch", NOT_FOUND: "not found", UNVERIFIABLE: "not verifiable"}

VALUE_REL_TOL = 0.005
APPROX_REL_TOL = 0.02
PCT_SLACK = 0.05  # percentage points on top of the claim's own rounding


class NotFound(Exception):
    pass


class Unverifiable(Exception):
    pass


# --------------------------------------------------------------------------- data access

def load_dotenv() -> None:
    for folder in (Path.cwd(), HERE.parent, HERE.parent.parent):
        env = folder / ".env"
        if env.is_file():
            for line in env.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, _, val = line.partition("=")
                    os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))
            return


def norm_ticker(t: str) -> str:
    return t.strip().upper().replace(".", "-").replace("/", "-")


class SecClient:
    """Fetches companyfacts from data.sec.gov with an on-disk cache."""

    def __init__(self, user_agent: str, cache_dir: Path | None = None):
        self.ua = user_agent
        self.cache = cache_dir or Path(os.environ.get("CLAIM_AUDITOR_CACHE", Path.home() / ".cache" / "claim-auditor"))
        self.cache.mkdir(parents=True, exist_ok=True)
        self._tickers: dict | None = None
        self._facts: dict = {}

    def _get(self, url: str, cache_name: str):
        path = self.cache / cache_name
        if path.is_file() and time.time() - path.stat().st_mtime < CACHE_TTL:
            return json.loads(path.read_text(encoding="utf-8"))
        req = urllib.request.Request(url, headers={"User-Agent": self.ua, "Accept-Encoding": "identity"})
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    data = json.load(resp)
                break
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return None
                if e.code in (429, 500, 502, 503) and attempt < 2:
                    time.sleep(2 ** attempt)
                    continue
                if e.code == 403:
                    raise SystemExit("SEC returned 403 Forbidden. Check that SEC_USER_AGENT contains a name "
                                     "and a real contact e-mail, e.g. 'Jane Doe jane@example.com'.")
                raise
        time.sleep(0.15)  # stay well under SEC's 10 requests/second
        path.write_text(json.dumps(data), encoding="utf-8")
        return data

    def companyfacts(self, ticker: str):
        t = norm_ticker(ticker)
        if t in self._facts:
            return self._facts[t]
        if self._tickers is None:
            raw = self._get(TICKERS_URL, "company_tickers.json") or {}
            self._tickers = {norm_ticker(r["ticker"]): int(r["cik_str"]) for r in raw.values()}
        cik = self._tickers.get(t)
        facts = self._get(FACTS_URL.format(cik=cik), f"CIK{cik:010d}.json") if cik else None
        self._facts[t] = facts
        return facts


class DirProvider:
    """Reads companyfacts JSON from <dir>/<TICKER>.json (offline tests, air-gapped use)."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)

    def companyfacts(self, ticker: str):
        path = self.folder / f"{norm_ticker(ticker)}.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


# --------------------------------------------------------------------------- period logic

def days(f: dict) -> int | None:
    if not f.get("start"):
        return None
    return (date.fromisoformat(f["end"]) - date.fromisoformat(f["start"])).days


def in_range(d: int | None, rng: tuple[int, int]) -> bool:
    return d is not None and rng[0] <= d <= rng[1]


def form_ok(form: str | None, fp: str) -> bool:
    form = (form or "").upper()
    if fp == "FY":
        return form.startswith(("10-K", "20-F", "40-F"))
    return form.startswith(("10-Q", "6-K"))


def resolve_spec(claim: dict, metric: str | None = None) -> dict:
    ccy = (claim.get("currency") or "USD").upper()
    if metric is None and claim.get("concept"):
        tag = claim["concept"] if ":" in claim["concept"] else "us-gaap:" + claim["concept"]
        spec = {"kind": claim.get("kind", "duration"), "unit": claim.get("unit", "{ccy}"), "tags": [tag],
                "additive": claim.get("additive", True)}
    else:
        name = metric or claim.get("metric")
        if name not in CONCEPTS:
            raise Unverifiable(f"unknown metric '{name}' (see concepts.json or use 'concept')")
        spec = dict(CONCEPTS[name])
    spec["unit"] = spec["unit"].replace("{ccy}", ccy)
    spec.setdefault("additive", True)
    return spec


def series(cf: dict, spec: dict) -> list[dict]:
    """All facts for the spec's tags, de-duplicated by period with tag priority."""
    out: list[dict] = []
    seen_periods: set = set()
    for prio, full_tag in enumerate(spec["tags"]):
        taxonomy, _, tag = full_tag.partition(":")
        node = cf.get("facts", {}).get(taxonomy, {}).get(tag)
        if not node:
            continue
        facts = node.get("units", {}).get(spec["unit"], [])
        periods_here = set()
        for f in facts:
            key = (f.get("start"), f["end"])
            if key in seen_periods:
                continue  # a higher-priority tag already covers this period
            out.append(dict(f, tag=full_tag, prio=prio))
            periods_here.add(key)
        seen_periods |= periods_here
    return out


def find_period(facts: list[dict], kind: str, fy: int | None, fp: str, period_end: str | None):
    rng = ANNUAL if fp == "FY" else QUARTER
    if kind == "duration":
        facts = [f for f in facts if in_range(days(f), rng)]
    if period_end:
        hits = [f for f in facts if f["end"] == period_end]
        if not hits:
            raise NotFound(f"no {fp} value with period end {period_end}")
        starts = sorted({f.get("start") for f in hits}, key=lambda s: s or "")
        return starts[-1], period_end
    if fy is None:
        raise NotFound("need fiscal_year or period_end")
    hits = [f for f in facts if f.get("fy") == fy and f.get("fp") == fp and form_ok(f.get("form"), fp)]
    if not hits:
        raise NotFound(f"no filing for fiscal {fp} {fy}")
    end = max(f["end"] for f in hits)
    start = next((f.get("start") for f in hits if f["end"] == end), None)
    return start, end


def pick(facts: list[dict], start, end, fy, fp) -> tuple[dict, list[float]]:
    matches = [f for f in facts if f["end"] == end and f.get("start") == start]
    if not matches:
        raise NotFound(f"no value for period {start or ''}..{end}")
    matches.sort(key=lambda f: (f["prio"], not (f.get("fy") == fy and f.get("fp") == fp), f.get("filed", "")))
    primary = matches[0]
    alts = sorted({f["val"] for f in matches if f["val"] != primary["val"]})
    return primary, alts


def lookup(cf: dict, claim: dict, fy: int | None, fp: str, period_end: str | None = None,
           metric: str | None = None) -> dict:
    """Return {'value', 'alternatives', 'start', 'end', 'sources', 'notes'} for one metric and period."""
    spec = resolve_spec(claim, metric)
    facts = series(cf, spec)

    if not facts:
        fb = spec.get("fallback")
        if fb:
            return combine(cf, claim, fy, fp, period_end, fb)
        raise NotFound(f"company does not report {', '.join(spec['tags']) or metric} in {spec['unit']}")

    if fp == "Q4" and spec["kind"] == "duration":
        if not spec["additive"]:
            raise Unverifiable("Q4 is not filed separately and per-share/average metrics cannot be derived")
        full = lookup(cf, claim, fy, "FY", period_end, metric)
        nine = [f for f in facts if f.get("start") == full["start"] and in_range(days(f), NINE_MONTHS)]
        if not nine:
            raise NotFound("cannot derive Q4: no 9-month year-to-date value")
        nine.sort(key=lambda f: (f["prio"], f.get("filed", "")))
        n = nine[0]
        q4_start = (date.fromisoformat(n["end"]) + timedelta(days=1)).isoformat()
        return {"value": full["value"] - n["val"], "alternatives": [], "start": q4_start, "end": full["end"],
                "sources": full["sources"] + [n], "notes": ["Q4 derived as full year minus 9-month YTD"]}

    eff_fp = "FY" if fp == "Q4" else fp
    try:
        start, end = find_period(facts, spec["kind"], fy, eff_fp, period_end)
    except NotFound:
        if spec.get("fallback"):
            return combine(cf, claim, fy, fp, period_end, spec["fallback"])
        raise
    primary, alts = pick(facts, start, end, fy, eff_fp)
    notes = []
    if alts:
        notes.append("other filed values for this period: " + ", ".join(fmt(a, spec["unit"]) for a in alts))
        if spec["unit"].endswith("/shares") or spec["unit"] == "shares":
            for a in alts:
                if a and primary["val"]:
                    r = max(a, primary["val"]) / min(a, primary["val"])
                    if r >= 1.9 and abs(r - round(r)) < 0.03 * r:
                        notes.append(f"values differ by ~{round(r)}x: likely a stock split restatement")
                        break
    return {"value": primary["val"], "alternatives": alts, "start": start, "end": end,
            "sources": [primary], "notes": notes}


def combine(cf, claim, fy, fp, period_end, fb) -> dict:
    a = lookup(cf, claim, fy, fp, period_end, fb["args"][0])
    b = lookup(cf, claim, fy, fp, period_end, fb["args"][1])
    if fb["op"] != "sub":
        raise ValueError(fb["op"])
    return {"value": a["value"] - b["value"], "alternatives": [], "start": a["start"], "end": a["end"],
            "sources": a["sources"] + b["sources"],
            "notes": [f"computed as {fb['args'][0]} minus {fb['args'][1]}"] + a["notes"] + b["notes"]}


def prior_year(cf, claim, cur: dict, fy, fp, metric=None) -> dict:
    """Prior-year value, preferring the comparative shown in the current filing."""
    if fy is not None:
        try:
            prev = lookup(cf, claim, fy - 1, fp, None, metric)
        except NotFound:
            prev = None
        if prev is not None:
            # Companies compute growth against the comparative in the *current* filing (may be restated).
            cur_accn = cur["sources"][0].get("accn")
            if len(prev["sources"]) == 1 and cur_accn:
                same = [f for f in series(cf, resolve_spec(claim, metric))
                        if f.get("accn") == cur_accn and f["end"] == prev["end"]
                        and f.get("start") == prev["start"]]
                if same and same[0]["val"] != prev["value"]:
                    prev = dict(prev, value=same[0]["val"], sources=[same[0]],
                                notes=prev["notes"] + ["prior year as restated in the current filing"])
            return prev
    target = date.fromisoformat(cur["end"]) - timedelta(days=364)
    spec = resolve_spec(claim, metric)
    rng = ANNUAL if fp == "FY" else QUARTER
    for f in sorted(series(cf, spec), key=lambda f: f["prio"]):
        if abs((date.fromisoformat(f["end"]) - target).days) <= 10 and (
                spec["kind"] == "instant" or in_range(days(f), rng)):
            return lookup(cf, claim, None, fp, f["end"], metric)
    raise NotFound("no prior-year value to compute growth")


# --------------------------------------------------------------------------- comparison

def decimals(x: float) -> int:
    s = repr(float(x)).lower()
    if "e" in s:
        return 0
    frac = s.split(".")[1] if "." in s else ""
    return 0 if frac == "0" else len(frac)


def fmt(v: float, unit: str = "USD") -> str:
    if v is None:
        return "–"
    if unit == "%":
        return f"{v:.2f}%"
    if "/" in unit:
        return f"{v:,.2f} {unit.split('/')[0]}/share"
    a = abs(v)
    for div, suf in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if a >= div:
            s = f"{v / div:,.3f}{suf}"
            break
    else:
        s = f"{v:,.2f}"
    return f"{s} {unit}" if unit != "shares" else f"{s} shares"


def scale_hint(claimed: float, actual: float) -> str | None:
    if not claimed or not actual:
        return None
    ratio = abs(claimed / actual)
    for k, word in ((1e3, "1,000x too high"), (1e6, "1,000,000x too high"),
                    (1e-3, "1,000x too low"), (1e-6, "1,000,000x too low")):
        if abs(ratio / k - 1) < 0.02:
            return f"claim is {word}: probably a unit/scale error"
    return None


def audit_claim(claim: dict, provider) -> dict:
    res = {"id": claim.get("id"), "quote": claim.get("quote", ""), "ticker": claim.get("ticker"),
           "metric": claim.get("metric") or claim.get("concept"), "type": claim.get("type", "value"),
           "claimed": claim.get("value"), "actual": None, "unit": None, "verdict": None,
           "period": None, "sources": [], "notes": []}
    try:
        if claim.get("unverifiable_reason"):
            raise Unverifiable(claim["unverifiable_reason"] + " (marked during extraction)")
        if claim.get("value") is None:
            raise Unverifiable("claim has no value")
        cf = provider.companyfacts(claim["ticker"])
        if not cf:
            raise Unverifiable(f"{claim['ticker']} not found in SEC EDGAR (non-SEC filer or wrong ticker)")
        res["entity"] = cf.get("entityName")
        res["cik"] = cf.get("cik")
        fy, fp, pe = claim.get("fiscal_year"), (claim.get("fiscal_period") or "FY").upper(), claim.get("period_end")
        ctype = res["type"]

        cur = lookup(cf, claim, fy, fp, pe)
        res["period"] = f"{cur['start'] or ''}..{cur['end']}".lstrip(".")
        res["sources"] = cur["sources"]
        res["notes"] += cur["notes"]

        claimed = float(claim["value"])
        if ctype == "value":
            unit = resolve_spec(claim)["unit"]
            scale = SCALES.get(str(claim.get("scale") or "").lower().strip())
            if scale is None:
                raise Unverifiable(f"unknown scale '{claim.get('scale')}'")
            actual = cur["value"]
            claimed_abs = claimed * scale
            rounding = 0.5 * 10 ** (-decimals(claimed)) * scale
            rel = APPROX_REL_TOL if claim.get("approx") else VALUE_REL_TOL
            tol = max(rounding, abs(actual) * rel)
            res.update(actual=actual, unit=unit, claimed_abs=claimed_abs)
            ok = abs(claimed_abs - actual) <= tol * 1.000001
            if not ok and any(abs(claimed_abs - a) <= tol for a in cur["alternatives"]):
                ok = True
                res["notes"].append("matches another filed value for this period (original or restated)")
            if not ok:
                hint = scale_hint(claimed_abs, actual)
                if hint:
                    res["notes"].append(hint)
                if actual:
                    res["notes"].append(f"off by {(claimed_abs / actual - 1) * 100:+.1f}%")
        else:
            if ctype == "growth":
                prev = prior_year(cf, claim, cur, fy, fp)
                if not prev["value"]:
                    raise Unverifiable("prior-year value is zero")
                actual = (cur["value"] / prev["value"] - 1) * 100
                res["sources"] = cur["sources"] + prev["sources"]
                res["notes"].append(f"{fmt(cur['value'], resolve_spec(claim)['unit'])} vs. prior year "
                                    f"{fmt(prev['value'], resolve_spec(claim)['unit'])} ({prev['end']})")
            elif ctype == "margin":
                den_metric = claim.get("denominator", "revenue")
                den = lookup(cf, claim, fy, fp, pe, den_metric)
                if den["end"] != cur["end"]:
                    raise NotFound("numerator and denominator periods differ")
                if not den["value"]:
                    raise Unverifiable("denominator is zero")
                actual = cur["value"] / den["value"] * 100
                res["sources"] = cur["sources"] + den["sources"]
                res["notes"].append(f"{fmt(cur['value'])} / {den_metric} {fmt(den['value'])}")
            else:
                raise Unverifiable(f"unknown claim type '{ctype}'")
            tol = 0.5 * 10 ** (-decimals(claimed)) + PCT_SLACK
            res.update(actual=actual, unit="%", claimed_abs=claimed)
            ok = abs(claimed - actual) <= tol
            if not ok:
                res["notes"].append(f"off by {claimed - actual:+.2f} percentage points")
        res["verdict"] = CONFIRMED if ok else MISMATCH
    except Unverifiable as e:
        res["verdict"] = UNVERIFIABLE
        res["notes"].append(str(e))
    except NotFound as e:
        res["verdict"] = NOT_FOUND
        res["notes"].append(str(e))
    return res


# --------------------------------------------------------------------------- report

def source_link(src: dict, cik) -> str:
    accn = src.get("accn", "")
    label = f"{src.get('form', '?')} filed {src.get('filed', '?')}"
    if cik and accn:
        return f"[{label}](https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accn.replace('-', '')}/) `{src['tag']}`"
    return f"{label} `{src.get('tag', '')}`"


def esc(s) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


def render_markdown(title: str, results: list[dict]) -> str:
    counts = {v: sum(r["verdict"] == v for r in results) for v in ICON}
    lines = [f"# Claim audit: {esc(title)}", "",
             f"**{len(results)} claims:** " + " · ".join(f"{ICON[v]} {counts[v]} {LABEL[v]}" for v in ICON), "",
             "Source: SEC EDGAR XBRL companyfacts. Verdicts computed by script, not by the model.", "",
             "| # | Claim | Claimed | SEC value | Verdict | Period | Source | Notes |",
             "|---|---|---|---|---|---|---|---|"]
    for r in results:
        unit = r.get("unit") or ""
        claimed = fmt(r.get("claimed_abs"), unit) if r.get("claimed_abs") is not None else esc(r.get("claimed"))
        actual = fmt(r["actual"], unit) if r.get("actual") is not None else "–"
        src = "<br>".join(source_link(s, r.get("cik")) for s in r["sources"]) or "–"
        lines.append(f"| {esc(r['id'])} | {esc(r['ticker'])} {esc(r['metric'])} ({esc(r['type'])}): "
                     f"\"{esc(r['quote'])}\" | {claimed} | {actual} | {ICON[r['verdict']]} {LABEL[r['verdict']]} | "
                     f"{esc(r.get('period') or '–')} | {src} | {esc('; '.join(r['notes']))} |")
    lines += ["", "_Verification aid only, not investment advice. Non-GAAP, segment and non-SEC figures "
                  "cannot be checked with this method._", ""]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Verify numeric claims against SEC XBRL data.")
    ap.add_argument("claims", help="claims.json (see references/claims-schema.md)")
    ap.add_argument("--out", help="write Markdown report here (default: stdout)")
    ap.add_argument("--json", dest="json_out", help="also write machine-readable results here")
    ap.add_argument("--facts-dir", help="read <TICKER>.json companyfacts from this folder instead of the SEC")
    ap.add_argument("--fail-on-mismatch", action="store_true", help="exit with code 1 if any claim is a mismatch")
    args = ap.parse_args(argv)

    doc = json.loads(Path(args.claims).read_text(encoding="utf-8"))
    claims = doc["claims"] if isinstance(doc, dict) else doc
    title = doc.get("report", Path(args.claims).stem) if isinstance(doc, dict) else Path(args.claims).stem

    if args.facts_dir:
        provider = DirProvider(Path(args.facts_dir))
    else:
        load_dotenv()
        ua = os.environ.get("SEC_USER_AGENT", "").strip()
        if "@" not in ua:
            print("SEC_USER_AGENT is not set. The SEC requires a name and contact e-mail, e.g.\n"
                  '  SEC_USER_AGENT="Jane Doe jane@example.com"\n'
                  "Set it as an environment variable or in a .env file.", file=sys.stderr)
            return 2
        provider = SecClient(ua)

    results = [audit_claim(c, provider) for c in claims]
    md = render_markdown(title, results)
    if args.out:
        Path(args.out).write_text(md, encoding="utf-8")
        print(f"Report written to {args.out}")
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        print(md)
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    if args.fail_on_mismatch and any(r["verdict"] == MISMATCH for r in results):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
