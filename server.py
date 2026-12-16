from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import yfinance as yf
import requests
import pandas as pd
from datetime import datetime, timedelta
from urllib.parse import quote
import time, io, math

app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

TICKER_MAP = {
    "NIFTY": "^NSEI",
    "BANKNIFTY": "^NSEBANK",
    "SENSEX": "^BSESN"
}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/option-chain"
}

_cache = {"fii_net": 0, "fii_ts": 0, "vix": 13.8, "vix_chg": 0.0, "vix_ts": 0, "oc": {}, "oc_ts": {}}

def fetch_vix():
    now = time.time()
    if now - _cache["vix_ts"] < 60 and _cache["vix_ts"] > 0:
        return _cache["vix"], _cache["vix_chg"]
    try:
        df = yf.Ticker("^INDIAVIX").history(period="5d", interval="1d").dropna()
        if len(df) >= 2:
            prev_c = float(df["Close"].iloc[-2])
            curr_c = float(df["Close"].iloc[-1])
            chg = ((curr_c - prev_c) / prev_c) * 100.0 if prev_c > 0 else 0.0
            _cache["vix"], _cache["vix_chg"], _cache["vix_ts"] = round(curr_c, 2), round(chg, 2), now
    except Exception:
        pass
    return _cache["vix"], _cache["vix_chg"]

def fetch_fii_net():
    now = time.time()
    if now - _cache["fii_ts"] < 1800 and _cache["fii_ts"] > 0:
        return _cache["fii_net"]
    for d in range(0, 10):
        dt = datetime.now() - timedelta(days=d)
        d_str = dt.strftime("%d%m%Y")
        for host in ("nsearchives.nseindia.com", "archives.nseindia.com"):
            url = f"https://{host}/content/nsccl/fao_participant_oi_{d_str}.csv"
            try:
                r = requests.get(url, headers={"User-Agent": HEADERS["User-Agent"]}, timeout=8)
                if r.status_code == 200 and "Client Type" in r.text:
                    df = pd.read_csv(io.StringIO(r.text), skiprows=1)
                    df.columns = [c.strip() for c in df.columns]
                    fii = df[df["Client Type"].str.strip() == "FII"].iloc[0]
                    net = int(fii["Future Index Long"]) - int(fii["Future Index Short"])
                    _cache["fii_net"], _cache["fii_ts"] = net, now
                    return net
            except Exception:
                continue
    return _cache["fii_net"]

def fetch_option_chain_full(symbol):
    empty = {"oiDiffL": 0.0, "optionChain": [], "atmStrike": None, "pcr": 0.0, "expiry": "--", "ocSource": "Unavailable (NSE Cloud Block)"}
    if symbol == "SENSEX":
        empty["ocSource"] = "BSE Sensex (No NSE OC)"
        return empty
    now = time.time()
    if now - _cache["oc_ts"].get(symbol, 0) < 45 and symbol in _cache["oc"]:
        return _cache["oc"][symbol]
    try:
        s = requests.Session()
        s.get("https://www.nseindia.com/option-chain", headers=HEADERS, timeout=6)
        time.sleep(0.35)
        enc = quote(symbol)
        expiry, res = None, None

        info_r = s.get(f"https://www.nseindia.com/api/option-chain-contract-info?symbol={enc}", headers=HEADERS, timeout=6)
        if info_r.status_code == 200 and info_r.text.strip().startswith("{"):
            expiries = info_r.json().get("expiryDates", [])
            if expiries:
                expiry = expiries[0]
                oc_type = "Indices" if symbol in ("NIFTY", "BANKNIFTY") else "Equity"
                oc_r = s.get(f"https://www.nseindia.com/api/option-chain-v3?type={oc_type}&symbol={enc}&expiry={quote(expiry)}", headers=HEADERS, timeout=8)
                if oc_r.status_code == 200 and oc_r.text.strip().startswith("{"):
                    res = oc_r.json()

        if not res:
            dd_r = s.get(f"https://www.nseindia.com/api/NextApi/apiClient/GetQuoteApi?functionName=getOptionChainDropdown&symbol={enc}", headers=HEADERS, timeout=6)
            if dd_r.status_code == 200 and dd_r.text.strip().startswith("{"):
                expiries = dd_r.json().get("expiryDates", [])
                if expiries:
                    expiry = expiries[0]
                    oc_r2 = s.get(f"https://www.nseindia.com/api/NextApi/apiClient/GetQuoteApi?functionName=getOptionChainData&symbol={enc}&params=expiryDate={quote(expiry)}", headers=HEADERS, timeout=8)
                    if oc_r2.status_code == 200 and oc_r2.text.strip().startswith("{"):
                        res = oc_r2.json()

        if not res:
            return _cache["oc"].get(symbol, empty)

        records = res.get("records", {})
        data = res.get("filtered", records).get("data", [])
        all_strikes = sorted({x["strikePrice"] for x in data if "strikePrice" in x})
        if not all_strikes:
            return _cache["oc"].get(symbol, empty)

        spot = records.get("underlyingValue") or 0
        atm = min(all_strikes, key=lambda x: abs(x - spot)) if spot else all_strikes[len(all_strikes)//2]
        atm_idx = all_strikes.index(atm)
        near_set = set(all_strikes[max(0, atm_idx - 3) : min(len(all_strikes), atm_idx + 4)])

        tot_ce_oi, tot_pe_oi, ce_chg_near, pe_chg_near = 0, 0, 0, 0
        chain_rows = []
        for row in data:
            st = row.get("strikePrice")
            ce, pe = row.get("CE", {}), row.get("PE", {})
            tot_ce_oi += ce.get("openInterest", 0) or 0
            tot_pe_oi += pe.get("openInterest", 0) or 0
            if st in near_set:
                c_chg = int(ce.get("changeinOpenInterest", 0) or 0)
                p_chg = int(pe.get("changeinOpenInterest", 0) or 0)
                ce_chg_near += c_chg
                pe_chg_near += p_chg
                chain_rows.append({
                    "strike": st,
                    "ceOi": int(ce.get("openInterest", 0) or 0),
                    "ceChg": c_chg,
                    "ceLtp": round(float(ce.get("lastPrice", 0) or 0), 2),
                    "peLtp": round(float(pe.get("lastPrice", 0) or 0), 2),
                    "peChg": p_chg,
                    "peOi": int(pe.get("openInterest", 0) or 0)
                })

        chain_rows.sort(key=lambda r: r["strike"])
        pcr = round(tot_pe_oi / tot_ce_oi, 2) if tot_ce_oi > 0 else 0.0
        diff_lakhs = round((pe_chg_near - ce_chg_near) / 100000.0, 1)

        out = {"oiDiffL": diff_lakhs, "optionChain": chain_rows, "atmStrike": atm, "pcr": pcr, "expiry": expiry or "--", "ocSource": "NSE Live"}
        _cache["oc"][symbol], _cache["oc_ts"][symbol] = out, now
        return out
    except Exception:
        return _cache["oc"].get(symbol, empty)

@app.get("/")
def health():
    return {"status": "OptFlow Pro v2 Backend Live (300 Candles + Equity Options)"}

@app.get("/api/live/{symbol}")
def get_live(symbol: str, tf: str = "5m"):
    sym = symbol.upper()
    yf_ticker = TICKER_MAP.get(sym, f"{sym}.NS")
    interval = tf if tf in ("1m", "5m", "15m") else "5m"
    try:
        lookback = "5d" if interval == "1m" else "1mo"
        df = yf.Ticker(yf_ticker).history(period=lookback, interval=interval)
        df = df.dropna(subset=["Open", "High", "Low", "Close"]).tail(300)
        candles = []
        for idx, row in df.iterrows():
            t_str = idx.tz_convert("Asia/Kolkata").strftime("%d-%m %H:%M") if idx.tzinfo is not None else idx.strftime("%d-%m %H:%M")
            raw_v = row["Volume"]
            vol = int(raw_v) if (raw_v is not None and not math.isnan(raw_v) and raw_v > 0) else max(int((row["High"] - row["Low"]) * 1000), 1000)
            candles.append({
                "time": t_str,
                "open": round(float(row["Open"]), 2),
                "high": round(float(row["High"]), 2),
                "low": round(float(row["Low"]), 2),
                "close": round(float(row["Close"]), 2),
                "volume": vol
            })
        vix_val, vix_chg = fetch_vix()
        oc = fetch_option_chain_full(sym)
        return {
            "status": "ok",
            "index": sym,
            "count": len(candles),
            "candles": candles,
            "fiiNet": fetch_fii_net(),
            "vix": vix_val,
            "vixChgPct": vix_chg,
            **oc
        }
    except Exception as e:
        return {"status": "error", "error": str(e), "candles": []}
        
