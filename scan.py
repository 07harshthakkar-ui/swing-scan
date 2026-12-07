# Daily swing scan (PAPER TRADING) - rules v2.0: Nifty 500 + V3
import io
import os
import datetime as dt
import numpy as np
import pandas as pd
import requests

TOKEN = os.environ.get("TG_TOKEN", "")
CHAT = os.environ.get("TG_CHAT", "")
LOG = os.environ.get("LOG_PATH", "signals_log.csv")
ALLOW_STALE = os.environ.get("ALLOW_STALE") == "1"
MANUAL = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
RS_MIN = float(os.environ.get("RS_MIN", "0.10"))

ATR_STOP, RR, HOLD, COST = 1.5, 2.0, 7, 0.30
MIN_TURNOVER = 1e8
MAX_SHOW = 8
CAPITAL = float(os.environ.get("CAPITAL") or 50000)
RISK_PCT = 0.01
WIN_HINT = 46


def tg(msg):
    print(msg)
    if not (TOKEN and CHAT):
        print("(Telegram token nahi mila, message sirf yahan print hua)")
        return
    try:
        r = requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                          data={"chat_id": CHAT, "text": msg[:4000]}, timeout=30)
        print("telegram status:", r.status_code)
    except Exception as e:
        print("telegram error:", type(e).__name__)


def load_universe():
    url = "https://archives.nseindia.com/content/indices/ind_nifty500list.csv"
    df = None
    try:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
        r.raise_for_status()
        df = pd.read_csv(io.StringIO(r.text))
    except Exception:
        if os.path.exists("nifty500.csv"):
            df = pd.read_csv("nifty500.csv")
    if df is None:
        return None
    return df["Symbol"].astype(str).str.strip().tolist()


def clean(d):
    if isinstance(d.columns, pd.MultiIndex):
        d.columns = d.columns.get_level_values(0)
    return d[["Open", "High", "Low", "Close", "Volume"]].dropna()


def get_index(sym):
    import yfinance as yf
    try:
        d = yf.download(sym, period="2y", auto_adjust=True, progress=False)
    except Exception:
        return None
    if d is None or d.empty:
        return None
    return clean(d)


def download_all(tickers):
    import yfinance as yf
    out = {}
    for i in range(0, len(tickers), 40):
        names = tickers[i:i + 40]
        chunk = [t + ".NS" for t in names]
        try:
            raw = yf.download(chunk, period="2y", auto_adjust=True, progress=False,
                              group_by="ticker", threads=True)
        except Exception:
            continue
        for t, full in zip(names, chunk):
            try:
                d = raw[full] if isinstance(raw.columns, pd.MultiIndex) else raw
                d = clean(d.copy())
            except Exception:
                continue
            if len(d) > 120:
                out[t] = d
    return out


def add_ind(df):
    df = df.copy()
    c = df["Close"]
    df["ema20"] = c.ewm(span=20, adjust=False).mean()
    df["ema50"] = c.ewm(span=50, adjust=False).mean()
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    df["rsi"] = 100 - 100 / (1 + up / dn)
    tr = pd.concat([df["High"] - df["Low"], (df["High"] - c.shift()).abs(),
                    (df["Low"] - c.shift()).abs()], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    df["volavg"] = df["Volume"].rolling(20).mean()
    df["turn"] = (c * df["Volume"]).rolling(20).median()
    df["ret63"] = c.pct_change(63)
    return df


def signals_v3(df, mkt_ok, brs):
    s = (df["Close"] > df["ema50"]) & (df["ema50"] > df["ema50"].shift(5))
    s &= (df["Low"] <= df["ema20"] * 1.01) & (df["Close"] > df["ema20"])
    s &= df["rsi"].between(40, 55)
    s &= df["Volume"] > df["volavg"]
    s &= df["Close"] > df["Open"]
    s &= mkt_ok.reindex(df.index).fillna(False)
    s &= ((df["ret63"] - brs.reindex(df.index)) > RS_MIN).fillna(False)
    s &= (df["turn"] > MIN_TURNOVER).fillna(False)
    return s.fillna(False)


def evaluate(df, sdate, atr):
    idx = df.index
    n = len(idx)
    ts = pd.Timestamp(sdate)
    pos = idx.searchsorted(ts)
    if pos >= n or idx[pos] != ts:
        return None
    if pos + 1 >= n:
        return dict(status="pending")
    o, h, l, c = (df[k].values for k in ("Open", "High", "Low", "Close"))
    e = o[pos + 1]
    risk = ATR_STOP * atr
    stop, tgt = e - risk, e + RR * risk
    last = pos + HOLD

    def closed(k, px, why):
        r = (px - e) / risk - (COST / 100 * e) / risk
        return dict(status="closed", exit_date=idx[k], why=why, R=r, entry=e, exit_px=px,
                    ret=(px - e) / e * 100 - COST)

    for k in range(pos + 1, min(last, n - 1) + 1):
        if o[k] <= stop:
            return closed(k, o[k], "stop")
        if l[k] <= stop:
            return closed(k, stop, "stop")
        if h[k] >= tgt:
            return closed(k, max(tgt, o[k]), "target")
    if last <= n - 1:
        return closed(last, c[last], "time")
    exit_by = idx[-1] + pd.offsets.BDay(last - (n - 1))
    return dict(status="open", entry=e, stop=stop, target=tgt, day=n - 1 - pos, exit_by=exit_by,
                close=c[n - 1], ret=(c[n - 1] - e) / e * 100, R_now=(c[n - 1] - e) / risk)

# ---------------- main ----------------
def main():
    now = dt.datetime.utcnow() + dt.timedelta(hours=5, minutes=30)
    today = now.date()
    incomplete_today = now.time() < dt.time(15, 45)

    def trim(df):
        return df[df.index.date < today] if incomplete_today else df

    tickers = load_universe()
    if not tickers:
        tg("Nifty 500 ki list nahi mili. GitHub repository me nifty500.csv naam ki file upload karo "
           "(NSE ki ind_nifty500list.csv), ya Claude se poochho.")
        return
    bname = "Nifty 500"
    bench = get_index("^CRSLDX")
    if bench is None:
        bench, bname = get_index("^NSEI"), "Nifty 50"
    if bench is None:
        tg("Index ka data nahi mila. Kal phir koshish hogi, ya GitHub me 'Run workflow' dabao.")
        return
    bench = add_ind(trim(bench))
    last = bench.index[-1]
    if last.date() < today and not (MANUAL or ALLOW_STALE):
        tg(f"{today:%d %b}: market band tha ya data abhi nahi aaya. Naya scan nahi hua. "
           f"Last data: {last:%d %b}.")
        return
    mkt_ok = bench["Close"] > bench["ema50"]
    brs = bench["ret63"]

    raw = download_all(tickers)
    data = {s: add_ind(trim(d)) for s, d in raw.items()}
    if len(data) < int(len(tickers) * 0.7):
        tg(f"Kaafi stocks ka data nahi aaya ({len(data)}/{len(tickers)}). Kal phir koshish hogi.")
        return

    new = []
    for s, d in data.items():
        if len(d) == 0 or d.index[-1] != last:
            continue
        if signals_v3(d, mkt_ok, brs).iloc[-1]:
            rs = float(d["ret63"].iloc[-1] - brs.reindex(d.index).iloc[-1])
            new.append(dict(sym=s, close=float(d["Close"].iloc[-1]), atr=float(d["atr"].iloc[-1]), rs=rs))
    new.sort(key=lambda x: -x["rs"])

    cols = ["date", "sym", "close", "atr"]
    log = pd.read_csv(LOG) if os.path.exists(LOG) else pd.DataFrame(columns=cols)
    ds = str(last.date())
    busy = set()
    for _, row in log.iterrows():
        if str(row["date"]) == ds or row["sym"] not in data:
            continue
        res = evaluate(data[row["sym"]], row["date"], float(row["atr"]))
        if res and res["status"] in ("open", "pending"):
            busy.add(row["sym"])
    new = [x for x in new if x["sym"] not in busy]
    for x in new:
        if not ((log["date"].astype(str) == ds) & (log["sym"] == x["sym"])).any():
            log = pd.concat([log, pd.DataFrame([dict(date=ds, sym=x["sym"], close=x["close"], atr=x["atr"])])],
                            ignore_index=True)
    log.to_csv(LOG, index=False)

    exits, opens, rs_list = [], [], []
    for _, row in log.iterrows():
        if row["sym"] not in data:
            continue
        res = evaluate(data[row["sym"]], row["date"], float(row["atr"]))
        if not res or res["status"] == "pending":
            continue
        if res["status"] == "closed":
            rs_list.append(res["R"])
            if res["exit_date"] == last:
                exits.append((row["sym"], res))
        else:
            opens.append((row["sym"], res))

    lines = [f"Swing Scan {last:%d %b %Y} (PAPER TRADING, {bname}, rules v2)"]
    lines.append("Market (index) 50 EMA ke upar - theek" if bool(mkt_ok.iloc[-1])
                 else "Market (index) 50 EMA ke neeche - naya trade nahi")
    lines.append("")
    if new:
        lines.append("NAYE TRADE (kal market khulte hi). Sabse mazboot pehle, 3 se zyada mat lo:")
        exit_by = last + pd.offsets.BDay(HOLD)
        for i, x in enumerate(new[:MAX_SHOW], 1):
            risk = ATR_STOP * x["atr"]
            c = x["close"]
            qty = int(min(CAPITAL * RISK_PCT // risk, CAPITAL / 3 // c))
            lines.append("")
            lines.append(f"{i}) {x['sym']}")
            lines.append(f"- Entry: kal open par kharido (~Rs {c:.2f}). Open Rs {c * 1.01:.2f} se upar ho to SKIP")
            lines.append(f"- Stop loss: ~Rs {c - risk:.2f}")
            lines.append(f"- Target: ~Rs {c + RR * risk:.2f}")
            if qty >= 1:
                lines.append(f"- Kitna: {qty} share (~Rs {qty * c:,.0f}), haar par ~Rs {qty * risk:,.0f} nuksaan, jeet par ~Rs {qty * RR * risk:,.0f} faayda")
            else:
                lines.append("- Kitna: is paper account me 1 share bhi bahut mehnga, skip")
            lines.append(f"- Exit: stop ya target lage to wahi, warna {exit_by:%d %b} ke close par bech do")
            lines.append(f"- Jeet ka chance: ~{WIN_HINT}% (backtest). Pakka nahi, 100 me ~{WIN_HINT} jeetenge")
        if len(new) > MAX_SHOW:
            lines.append(f"(aur {len(new) - MAX_SHOW} signal, kam mazboot, chhode gaye)")
    else:
        lines.append("Aaj koi naya trade nahi.")
    if exits:
        lines.append("")
        lines.append("AAJ EXIT (paper):")
        names = {"stop": "stop loss laga", "target": "target mila", "time": "7 din poore"}
        for sym, r in exits:
            lines.append(f"- {sym}: {names[r['why']]} | entry Rs {r['entry']:.2f} -> exit Rs {r['exit_px']:.2f} "
                         f"({r['ret']:+.1f}% costs ke baad, {r['R']:+.2f}R)")
    if opens:
        lines.append("")
        lines.append(f"CHAL RAHE TRADE (aaj {last:%d %b} ke close ke saath):")
        for sym, r in opens:
            lines.append(f"- {sym}: entry Rs {r['entry']:.2f} | aaj ka close Rs {r['close']:.2f} "
                         f"({r['ret']:+.1f}%, {r['R_now']:+.2f}R)")
            lines.append(f"   stop Rs {r['stop']:.2f} | target Rs {r['target']:.2f} | "
                         f"din {r['day']}/{HOLD} | aakhri din ~{r['exit_by']:%d %b}")
    lines.append("")
    if rs_list:
        w = sum(1 for r in rs_list if r > 0) / len(rs_list) * 100
        lines.append(f"SCOREBOARD: {len(rs_list)} trade poore, win {w:.0f}%, average {np.mean(rs_list):+.2f}R, "
                     f"total {np.sum(rs_list):+.1f}R")
        lines.append("(Kam se kam 100 trade ke baad hi kuch kaha ja sakta hai.)")
    else:
        lines.append("SCOREBOARD: abhi koi paper trade poora nahi hua.")
    lines.append("")
    lines.append("Sirf paper trading. Results ya buri news ho to skip karo. Financial advice nahi.")
    tg("\n".join(lines))


if __name__ == "__main__":
    main()
