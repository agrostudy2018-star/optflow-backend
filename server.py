@app.get("/api/live/{symbol}")
def get_live(symbol: str, tf: str = "5m", exch: str = "NSE"):
    sym = symbol.upper()
    suffix = ".BO" if exch.upper() == "BSE" else ".NS"
    yf_ticker = TICKER_MAP.get(sym, f"{sym}{suffix}")
    interval = tf if tf in ("1m", "5m", "15m") else "5m"
    try:
        lookback = "5d" if interval == "1m" else "1mo"
        df = yf.Ticker(yf_ticker).history(period=lookback, interval=interval)
        if df.empty and sym not in TICKER_MAP:
            alt_suffix = ".NS" if suffix == ".BO" else ".BO"
            df = yf.Ticker(f"{sym}{alt_suffix}").history(period=lookback, interval=interval)
            
