import json
import os
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests
import yfinance as yf
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
FEED_PATH = ROOT / "market-feed.json"
IST = timezone(timedelta(hours=5, minutes=30))

DEFAULT_GMP_URLS = [
    "https://www.investorgain.com/report/live-ipo-gmp/331/",
    "https://www.chittorgarh.com/report/ipo-grey-market-premium-latest-ipo-gmp/87/",
]

STOCK_CONFIG = [
    {"id": "cipla", "name": "Cipla", "symbol": "CIPLA.NS"},
    {"id": "sbi", "name": "SBI", "symbol": "SBIN.NS"},
    {"id": "hindalco", "name": "Hindalco", "symbol": "HINDALCO.NS"},
    {"id": "trent", "name": "Trent", "symbol": "TRENT.NS"},
    {"id": "icici", "name": "ICICI Bank", "symbol": "ICICIBANK.NS"},
]

IPO_MATCH_KEYS = {
    "carlsberg": ["carlsberg"],
    "anjali": ["anjali labtech", "anjali"],
    "apar": ["apar advertisers", "apar"],
}


def load_existing_feed() -> dict:
    if FEED_PATH.exists():
        try:
            return json.loads(FEED_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "asOf": "Pending",
        "indices": {},
        "stocks": [],
        "ipoGmp": {},
        "ipoSub": {},
        "ipos": [],
        "updates": [],
    }


def compute_rsi(series, period: int = 14):
    delta = series.diff()
    gain = delta.clip(lower=0).rolling(window=period, min_periods=period).mean()
    loss = (-delta.clip(upper=0)).rolling(window=period, min_periods=period).mean()
    rs = gain / loss.replace(0, float("nan"))
    rsi = 100 - (100 / (1 + rs))
    val = rsi.dropna()
    return round(float(val.iloc[-1]), 1) if len(val) else None


def analyze_stock(cfg: dict, old: dict, now_ist: str) -> dict:
    sid = cfg["id"]
    name = cfg["name"]
    sym = cfg["symbol"]

    try:
        ticker = yf.Ticker(sym)
        hist = ticker.history(period="4mo", interval="1d")
        closes = hist["Close"].dropna()
        if len(closes) < 2:
            raise ValueError("Insufficient history")

        curr = round(float(closes.iloc[-1]), 2)
        prev = float(closes.iloc[-2])
        chg = round(curr - prev, 2)
        pct = round(((curr - prev) / prev * 100.0) if prev else 0.0, 2)

        ema20 = float(closes.ewm(span=20, adjust=False).mean().iloc[-1])
        ema50 = float(closes.ewm(span=50, adjust=False).mean().iloc[-1]) if len(closes) >= 50 else ema20
        rsi14 = compute_rsi(closes, 14)

        info = {}
        try:
            info = ticker.info or {}
        except Exception:
            info = {}

        pe = info.get("trailingPE")
        roe = info.get("returnOnEquity")
        de = info.get("debtToEquity")

        score = 0
        pros = []
        cons = []

        # 1. Trend (EMA 20 / 50)
        if curr > ema20 and ema20 >= ema50:
            score += 2
            pros.append(f"Bullish trend: Price (₹{curr}) EMA20 (₹{ema20:.1f}) aur EMA50 (₹{ema50:.1f}) ke upar hai.")
        elif curr > ema50:
            score += 1
            pros.append(f"Medium-term support hold: Price EMA50 (₹{ema50:.1f}) ke upar trade kar raha hai.")
        else:
            cons.append(f"Weak trend: Price EMA20 (₹{ema20:.1f}) / EMA50 (₹{ema50:.1f}) ke neeche hai.")

        # 2. RSI Momentum
        if rsi14 is not None:
            if 40 <= rsi14 <= 65:
                score += 1
                pros.append(f"Healthy RSI(14) at {rsi14} — na overbought hai, na weak.")
            elif rsi14 < 35:
                score += 1
                pros.append(f"RSI(14) at {rsi14} (oversold zone) — bounce ka chance, par confirmation zaroori.")
            elif rsi14 > 70:
                cons.append(f"RSI(14) at {rsi14} (overbought) — short-term profit booking risk.")
            else:
                cons.append(f"RSI(14) at {rsi14} — mixed momentum.")

        # 3. Valuation (P/E)
        if isinstance(pe, (int, float)) and pe > 0:
            if pe <= 30:
                score += 1
                pros.append(f"Reasonable valuation: Trailing P/E {pe:.1f}x.")
            elif pe > 50:
                cons.append(f"Expensive valuation: Trailing P/E {pe:.1f}x — earnings miss par correction risk.")
            else:
                pros.append(f"Moderate valuation: Trailing P/E {pe:.1f}x.")

        # 4. Fundamentals (ROE & Debt/Equity)
        if isinstance(roe, (int, float)):
            roe_pct = roe * 100
            if roe_pct >= 14:
                score += 1
                pros.append(f"Strong ROE: {roe_pct:.1f}%.")
            else:
                cons.append(f"Moderate/Low ROE: {roe_pct:.1f}%.")
        if isinstance(de, (int, float)) and de > 150:
            cons.append(f"Higher leverage: Debt/Equity {de:.0f}%.")

        if not pros:
            pros.append(f"Session move: {pct:+.2f}% (as of {now_ist}).")
        if not cons:
            cons.append("Market volatility aur sector-specific cues ke liye stop-loss rakhein.")

        if score >= 4:
            signal = "BUY"
        elif score <= 1:
            signal = "DON'T BUY"
        else:
            signal = "WAIT"

        rsi_txt = f"{rsi14}" if rsi14 is not None else "—"
        pe_txt = f"{pe:.1f}" if isinstance(pe, (int, float)) else "—"
        note = f"Score {score}/5 · RSI(14): {rsi_txt} · EMA20: ₹{ema20:.1f} · P/E: {pe_txt}"

        return {
            "id": sid,
            "name": name,
            "price": curr,
            "chg": pct,
            "absChg": chg,
            "signal": signal,
            "asOf": now_ist,
            "note": note,
            "pros": pros,
            "cons": cons,
        }
    except Exception:
        return {
            "id": sid,
            "name": name,
            "price": old.get("price"),
            "chg": old.get("chg", 0.0),
            "signal": old.get("signal", "WAIT"),
            "asOf": old.get("asOf", now_ist),
            "note": old.get("note", "Live feed pending — keeping last cached snapshot."),
            "pros": old.get("pros", []),
            "cons": old.get("cons", ["Feed temporarily unavailable — verify live broker data."]),
        }


def fetch_index(symbol: str):
    try:
        hist = yf.Ticker(symbol).history(period="5d", interval="1d")
        closes = hist["Close"].dropna()
        if len(closes) >= 2:
            prev, curr = float(closes.iloc[-2]), float(closes.iloc[-1])
            chg = curr - prev
            pct = (chg / prev * 100.0) if prev else 0.0
            return round(curr, 2), round(chg, 2), round(pct, 2)
    except Exception:
        pass
    return None, None, None


def scrape_gmp_source(url: str) -> dict:
    results = {}
    if not url:
        return results
    try:
        resp = requests.get(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                "Accept-Language": "en-US,en;q=0.9",
            },
            timeout=25,
        )
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        for row in soup.select("table tr"):
            cols = [c.get_text(" ", strip=True) for c in row.select("th, td")]
            if len(cols) < 2:
                continue
            row_text = " ".join(cols).lower()
            for ipo_id, aliases in IPO_MATCH_KEYS.items():
                if any(alias in row_text for alias in aliases):
                    gmp_val = next(
                        (c for c in cols[1:] if ("₹" in c or "%" in c or re.search(r"[+-]?\d", c)) and "x" not in c.lower()),
                        None,
                    )
                    sub_val = next((c for c in cols[1:] if re.search(r"\b\d+(?:\.\d+)?\s*x\b", c.lower())), None)
                    entry = results.setdefault(ipo_id, {})
                    if gmp_val and not entry.get("gmp"):
                        entry["gmp"] = f"{gmp_val} (unverified)" if "unverified" not in gmp_val.lower() else gmp_val
                    if sub_val and not entry.get("sub"):
                        entry["sub"] = sub_val
    except Exception:
        pass
    return results


def parse_sub_multiplier(sub_text: str):
    if not sub_text:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*x", str(sub_text).lower())
    return float(m.group(1)) if m else None


def evaluate_ipo(ipo: dict, gmp_text: str, sub_text: str, now_ist: str) -> dict:
    sub_x = parse_sub_multiplier(sub_text)
    issue_size = str(ipo.get("issueSize", "")).upper()
    is_pure_ofs = "OFS" in issue_size and "FRESH" not in str(ipo.get("financials", "")).upper()

    pros = list(ipo.get("pros") or [])
    cons = list(ipo.get("cons") or [])

    if sub_x is not None:
        pros = [p for p in pros if not p.startswith("Live Subscription:")]
        cons = [c for c in cons if not c.startswith("Live Subscription:")]
        if sub_x >= 3.0:
            pros.append(f"Live Subscription: Strong demand ({sub_x:.2f}x as of {now_ist}).")
        elif sub_x >= 1.5:
            pros.append(f"Live Subscription: Decent demand ({sub_x:.2f}x as of {now_ist}).")
        else:
            cons.append(f"Live Subscription: Weak/moderate demand ({sub_x:.2f}x as of {now_ist}).")

    # Rule-based hourly signal update
    if ipo.get("status", "OPEN").upper() == "UPCOMING":
        signal = "WAIT"
        reason = "Issue abhi open nahi hua — RHP aur final QIB book ka wait karein."
    elif sub_x is not None and sub_x >= 3.0 and not is_pure_ofs:
        signal = "APPLY"
        reason = f"Strong subscription ({sub_x:.2f}x) with fresh capital growth component ({now_ist})."
    elif sub_x is not None and sub_x < 1.0:
        signal = "DON'T APPLY"
        reason = f"Under-subscribed ({sub_x:.2f}x as of {now_ist}) — demand weak hai."
    else:
        signal = "WAIT"
        reason = f"Check QIB cutoff & valuation ({'100% OFS' if is_pure_ofs else f'Sub {sub_text}'}) — updated {now_ist}."

    ipo["gmp"] = gmp_text
    ipo["sub"] = sub_text
    ipo["signal"] = signal
    ipo["reason"] = reason
    ipo["pros"] = pros
    ipo["cons"] = cons
    return ipo


def main():
    feed = load_existing_feed()
    now_ist = datetime.now(IST).strftime("%d %b %Y %H:%M IST")

    # 1. Indices
    indices = dict(feed.get("indices") or {})
    for key, sym in [("nifty", "^NSEI"), ("sensex", "^BSESN")]:
        px, chg, pct = fetch_index(sym)
        if px is not None:
            indices[key] = px
            indices[f"{key}Chg"] = chg
            indices[f"{key}Pct"] = pct

    # 2. Stocks with hourly RSI/EMA/PE/ROE analysis
    prev_stocks = {s.get("id"): s for s in (feed.get("stocks") or []) if s.get("id")}
    updated_stocks = []
    for cfg in STOCK_CONFIG:
        s = analyze_stock(cfg, prev_stocks.get(cfg["id"], {}), now_ist)
        if cfg["id"] == "trent" and s.get("price") is not None:
            indices["trent"] = s["price"]
            indices["trentChg"] = s.get("absChg", indices.get("trentChg"))
            indices["trentPct"] = s["chg"]
        updated_stocks.append(s)

    # 3. IPO GMP + Sub scrape & hourly re-evaluation
    env_url = os.getenv("GMP_SOURCE_URL", "").strip()
    source_urls = [u.strip() for u in ([env_url] + DEFAULT_GMP_URLS) if u.strip()]
    scraped = {}
    for url in source_urls:
        parsed = scrape_gmp_source(url)
        for ipo_id, vals in parsed.items():
            entry = scraped.setdefault(ipo_id, {})
            if vals.get("gmp") and not entry.get("gmp"):
                entry["gmp"] = vals["gmp"]
            if vals.get("sub") and not entry.get("sub"):
                entry["sub"] = vals["sub"]

    ipo_gmp = dict(feed.get("ipoGmp") or {})
    ipo_sub = dict(feed.get("ipoSub") or {})
    for ipo_id, vals in scraped.items():
        if vals.get("gmp"):
            ipo_gmp[ipo_id] = vals["gmp"]
        if vals.get("sub"):
            ipo_sub[ipo_id] = vals["sub"]

    ipos = list(feed.get("ipos") or [])
    for idx, ipo in enumerate(ipos):
        iid = ipo.get("id")
        gmp_val = ipo_gmp.get(iid, ipo.get("gmp", "Feed pending"))
        sub_val = ipo_sub.get(iid, ipo.get("sub", "Feed pending"))
        ipos[idx] = evaluate_ipo(ipo, gmp_val, sub_val, now_ist)

    feed["asOf"] = now_ist
    feed["indices"] = indices
    feed["stocks"] = updated_stocks
    feed["ipoGmp"] = ipo_gmp
    feed["ipoSub"] = ipo_sub
    feed["ipos"] = ipos
    feed["updates"] = [
        f"Nifty 50: {indices.get('nifty')} ({indices.get('niftyPct', 0):+.2f}%)",
        f"Sensex: {indices.get('sensex')} ({indices.get('sensexPct', 0):+.2f}%)",
        f"Carlsberg GMP: {ipo_gmp.get('carlsberg', '—')} · Sub: {ipo_sub.get('carlsberg', '—')}",
        f"Anjali GMP: {ipo_gmp.get('anjali', '—')} · Sub: {ipo_sub.get('anjali', '—')}",
    ]

    FEED_PATH.write_text(json.dumps(feed, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
