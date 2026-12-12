from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import yfinance as yf
import requests
import pandas as pd
from datetime import datetime, timedelta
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

_cache = {"fii_net": 0, "fii_ts": 0, "oi": {}, "oi_ts": {}}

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
                    _cache["fii_net"] = net
                    _cache["fii_ts"] = now
                    return net
            except Exception:
                continue
    return _cache["fii_net"]

def fetch_oi_diff(symbol):
    if symbol not in ("NIFTY", "BANKNIFTY"):
        return 0.0
    now = time.time()
    if now - _cache["oi_ts"].get(symbol, 0) < 60:
        return _cache["oi"].get(symbol, 0.0)
    try:
        s = requests.Session()
        s.get("https://www.nseindia.com/option-chain", headers=HEADERS, timeout=6)
        time.sleep(0.5)
        info_r = s.get(f"https://www.nseindia.com/api/option-chain-contract-info?symbol={symbol}", headers=HEADERS, timeout=6)
        if info_r.status_code != 200:
            return _cache["oi"].get(symbol, 0.0)
        expiry = info_r.json()["expiryDates"][0]

        oc_r = s.get(f"https://www.nseindia.com/api/option-chain-v3?type=Indices&symbol={symbol}&expiry={expiry}", headers=HEADERS, timeout=8)
        if oc_r.status_code != 200:
            return _cache["oi"].get(symbol, 0.0)
        res = oc_r.json()
        spot = res["records"]["underlyingValue"]
        data = res.get("filtered", res.get("records", {})).get("data", [])
        strikes = [x["strikePrice"] for x in data]
        atm = min(strikes, key=lambda x: abs(x - spot))
        step = 50 if symbol == "NIFTY" else 100
        near = {atm + i * step for i in range(-3, 4)}
        ce_chg, pe_chg = 0, 0
        for row in data:
            if row["strikePrice"] in near:
                ce_chg += row.get("CE", {}).get("changeinOpenInterest", 0)
                pe_chg += row.get("PE", {}).get("changeinOpenInterest", 0)
        diff_lakhs = round((pe_chg - ce_chg) / 100000.0, 1)
        _cache["oi"][symbol] = diff_lakhs
        _cache["oi_ts"][symbol] = now
        return diff_lakhs
    except Exception:
        return _cache["oi"].get(symbol, 0.0)

@app.get("/")
def health():
    return {"status": "OptFlow Zero-API Backend Live v2"}

@app.get("/api/live/{symbol}")
def get_live(symbol: str, tf: str = "5m"):
    sym = symbol.upper()
    yf_ticker = TICKER_MAP.get(sym, "^NSEI")
    interval = tf if tf in ("1m", "5m", "15m") else "5m"
    try:
        df = yf.Ticker(yf_ticker).history(period="5d", interval=interval)
        df = df.dropna(subset=["Open", "High", "Low", "Close"]).tail(75)
        candles = []
        for idx, row in df.iterrows():
            if idx.tzinfo is not None:
                t_str = idx.tz_convert("Asia/Kolkata").strftime("%H:%M")
            else:
                t_str = idx.strftime("%H:%M")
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
        return {
            "status": "ok",
            "index": sym,
            "count": len(candles),
            "candles": candles,
            "fiiNet": fetch_fii_net(),
            "oiDiffL": fetch_oi_diff(sym)
        }
    except Exception as e:
        return {"status": "error", "error": str(e), "candles": []}
