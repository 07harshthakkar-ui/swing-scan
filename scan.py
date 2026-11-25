# Daily swing scan (paper trading) - rules v1.0
import os
import datetime as dt
import numpy as np
import pandas as pd
import requests

TOKEN = os.environ.get("TG_TOKEN", "")
CHAT = os.environ.get("TG_CHAT", "")
LOG = os.environ.get("LOG_PATH", "signals_log.csv")
ALLOW_STALE = os.environ.get("ALLOW_STALE") == "1"

ATR_STOP, RR, HOLD, COST = 1.5, 2.0, 7, 0.30

TICKERS = """RELIANCE TCS HDFCBANK ICICIBANK INFY BHARTIARTL ITC SBIN LT KOTAKBANK AXISBANK
HINDUNILVR BAJFINANCE MARUTI SUNPHARMA M&M NTPC POWERGRID ULTRACEMCO TITAN ASIANPAINT HCLTECH
WIPRO TECHM TATASTEEL JSWSTEEL ONGC COALINDIA NESTLEIND BAJAJFINSV ADANIENT ADANIPORTS GRASIM
CIPLA DRREDDY EICHERMOT HEROMOTOCO BRITANNIA APOLLOHOSP HINDALCO BPCL INDUSINDBK SBILIFE
HDFCLIFE TATACONSUM DIVISLAB BAJAJ-AUTO SHRIRAMFIN TRENT BEL HAL DLF PIDILITIND DABUR
GODREJCP HAVELLS SIEMENS AMBUJACEM BANKBARODA PNB CANBK IOC GAIL VEDL TVSMOTOR MUTHOOTFIN
CHOLAFIN LUPIN AUROPHARMA INDIGO JIOFIN LICI""".split()


def tg(msg):
    print(msg)
    if not (TOKEN and CHAT):
        print("(Telegram token nahi mila, message sirf yahan print hua)")
        return
    try:
        r = requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                          data={"chat_id": CHAT, "text": msg}, timeout=30)
        print("telegram status:", r.status_code)
    except Exception as e:
        print("telegram error:", type(e).__name__)


def get(sym):
    import yfinance as yf
    try:
        df = yf.download(sym, period="2y", auto_adjust=True, progress=False)
    except Exception:
        return None
    if df is None or df.empty:
        return None
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df[["Open", "High", "Low", "Close", "Volume"]].dropna()
    return df if len(df) > 120 else None


def add_ind(df):
    df = df.copy()
    c = df["Close"]
    df["ema20"] = c.ewm(span=20, adjust=False).mean()
    df["ema50"] = c.ewm(span=50, adjust=False).mean()
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    df["rsi"] = 100 - 100 / (1 + up / dn)
    tr = pd.concat([df["High"] - df["Low"],
                    (df["High"] - c.shift()).abs(),
                    (df["Low"] - c.shift()).abs()], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    df["volavg"] = df["Volume"].rolling(20).mean()
    return df


def signals_rs(df, mkt_ok, n63):
    s = (df["Close"] > df["ema50"]) & (df["ema50"] > df["ema50"].shift(5))
    s &= (df["Low"] <= df["ema20"] * 1.01) & (df["Close"] > df["ema20"])
    s &= df["rsi"].between(40, 55)
    s &= df["Volume"] > df["volavg"]
    s &= df["Close"] > df["Open"]
    s &= mkt_ok.reindex(df.index).fillna(False)
    s &= (df["Close"].pct_change(63) > n63.reindex(df.index)).fillna(False)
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
        return dict(status="closed", exit_date=idx[k], why=why, R=r, entry=e)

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
    return dict(status="open", entry=e, stop=stop, target=tgt, day=n - 1 - pos, exit_by=exit_by)


def main():
    today = (dt.datetime.utcnow() + dt.timedelta(hours=5, minutes=30)).date()
    nifty = get("^NSEI")
    if nifty is None:
        tg("Data nahi mila (Nifty). Kal phir koshish hogi, ya GitHub me 'Run workflow' dabao.")
        return
    nifty = add_ind(nifty)
    last = nifty.index[-1]
    if last.date() < today and not ALLOW_STALE:
        tg(f"{today:%d %b}: market band tha ya data abhi nahi aaya. Naya scan nahi hua. "
           f"Last data: {last:%d %b}.")
        return
    mkt_ok = nifty["Close"] > nifty["ema50"]
    n63 = nifty["Close"].pct_change(63)
    data = {}
    for t in TICKERS:
        d = get(t + ".NS")
        if d is not None:
            data[t] = add_ind(d)
    if len(data) < 50:
        tg("Kaafi stocks ka data nahi aaya. Kal phir koshish hogi.")
        return

    new = []
    for s, d in data.items():
        if d.index[-1] != last:
            continue
        if signals_rs(d, mkt_ok, n63).iloc[-1]:
            rs = d["Close"].pct_change(63).iloc[-1] - n63.reindex(d.index).iloc[-1]
            new.append(dict(sym=s, close=float(d["Close"].iloc[-1]), atr=float(d["atr"].iloc[-1]), rs=float(rs)))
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

    lines = [f"Swing Scan {last:%d %b %Y} (PAPER TRADING)"]
    mk = bool(mkt_ok.iloc[-1])
    lines.append("Nifty 50 EMA ke upar - theek" if mk else "Nifty 50 EMA ke neeche - naya trade nahi")
    lines.append("")
    if new:
        lines.append("NAYE TRADE (kal subah market open par):")
        for i, x in enumerate(new, 1):
            risk = ATR_STOP * x["atr"]
            exit_by = last + pd.offsets.BDay(HOLD)
            lines.append(f"{i}) {x['sym']}  aaj ka close Rs {x['close']:.2f}")
            lines.append(f"   Stop: entry se Rs {risk:.2f} neeche (~Rs {x['close'] - risk:.2f})")
            lines.append(f"   Target: entry se Rs {RR * risk:.2f} upar (~Rs {x['close'] + RR * risk:.2f})")
            lines.append(f"   Risk:Reward 1:{RR:.0f} | Aakhri din lagbhag {exit_by:%d %b}")
        lines.append("Ek saath 3-5 se zyada trade mat lo.")
    else:
        lines.append("Aaj koi naya trade nahi.")
    if exits:
        lines.append("")
        lines.append("AAJ EXIT (paper):")
        names = {"stop": "stop loss laga", "target": "target mila", "time": "7 din poore"}
        for sym, r in exits:
            lines.append(f"- {sym}: {names[r['why']]}, result {r['R']:+.2f}R")
    if opens:
        lines.append("")
        lines.append("CHAL RAHE TRADE:")
        for sym, r in opens:
            lines.append(f"- {sym}: entry Rs {r['entry']:.2f}, stop Rs {r['stop']:.2f}, "
                         f"target Rs {r['target']:.2f}, din {r['day']}/{HOLD}, aakhri din ~{r['exit_by']:%d %b}")
    lines.append("")
    if rs_list:
        w = sum(1 for r in rs_list if r > 0) / len(rs_list) * 100
        lines.append(f"SCOREBOARD: {len(rs_list)} trade poore, win {w:.0f}%, average {np.mean(rs_list):+.2f}R, "
                     f"total {np.sum(rs_list):+.1f}R")
        lines.append("(Kam se kam 30 trade ke baad hi kuch kaha ja sakta hai.)")
    else:
        lines.append("SCOREBOARD: abhi koi paper trade poora nahi hua.")
    lines.append("")
    lines.append("Sirf paper trading. Results ya buri news ho to skip karo. Financial advice nahi.")
    tg("\n".join(lines))


if __name__ == "__main__":
    main()
