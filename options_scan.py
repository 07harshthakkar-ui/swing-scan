# Option PAPER trading (Nifty & BankNifty, same-day) - rules o1.0
# Dhyan: free data me option ka premium nahi milta. Isliye result INDEX POINTS me napa jata hai,
# aur rupaye ka hisaab andaza hai (delta 0.5 x lot size). Theta aur bid-ask spread isme nahi hain.
import os
import datetime as dt
import numpy as np
import pandas as pd
import requests

TOKEN = os.environ.get("TG_TOKEN", "")
CHAT = os.environ.get("TG_CHAT", "")
LOG = os.environ.get("OPT_LOG_PATH", "options_log.csv")

STOP_ATR = float(os.environ.get("STOP_ATR") or 0.30)     # stop = 0.30 x daily ATR (index points)
RR = float(os.environ.get("OPT_RR") or 2.0)               # target = 2 x stop
DELTA = 0.5                                                # ATM option ka andaza
COST_RS = float(os.environ.get("OPT_COST_RS") or 80)      # ek trade ke charges ka rough andaza (Rs)
LOTS = {"NIFTY": int(os.environ.get("LOT_NIFTY") or 75),
        "BANKNIFTY": int(os.environ.get("LOT_BANKNIFTY") or 30)}
SYMS = {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK"}
ENTRY_CUTOFF = dt.time(14, 30)    # iske baad naya entry nahi

COLS = ["plan_date", "trade_date", "index", "side", "trigger", "stop_pts", "target_pts", "status",
        "entered", "entry", "exit", "why", "pts", "R", "rs_net"]
TEXT_COLS = ["plan_date", "trade_date", "index", "side", "status", "why"]


def now_ist():
    return dt.datetime.utcnow() + dt.timedelta(hours=5, minutes=30)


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


def clean(d):
    if isinstance(d.columns, pd.MultiIndex):
        d.columns = d.columns.get_level_values(0)
    return d[["Open", "High", "Low", "Close"]].dropna()


def get_daily(sym):
    import yfinance as yf
    try:
        d = yf.download(sym, period="1y", interval="1d", auto_adjust=True, progress=False)
    except Exception:
        return None
    if d is None or d.empty:
        return None
    d = clean(d)
    d.index = pd.to_datetime(d.index).tz_localize(None) if d.index.tz is not None else pd.to_datetime(d.index)
    return d


def get_5m(sym):
    import yfinance as yf
    try:
        d = yf.download(sym, period="1mo", interval="5m", auto_adjust=True, progress=False)
    except Exception:
        return None
    if d is None or d.empty:
        return None
    d = clean(d)
    if d.index.tz is not None:
        d.index = d.index.tz_convert("Asia/Kolkata").tz_localize(None)
    return d


def daily_ind(d):
    d = d.copy()
    c = d["Close"]
    d["ema20"] = c.ewm(span=20, adjust=False).mean()
    d["ema50"] = c.ewm(span=50, adjust=False).mean()
    tr = pd.concat([d["High"] - d["Low"], (d["High"] - c.shift()).abs(),
                    (d["Low"] - c.shift()).abs()], axis=1).max(axis=1)
    d["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    return d


def make_plan(d, name, last_date, trade_date):
    r = d.iloc[-1]
    if not (np.isfinite(r["atr"]) and r["atr"] > 0) or len(d) < 60:
        return None
    if r["Close"] > r["ema20"] > r["ema50"]:
        side, trig = "CE", float(r["High"])
    elif r["Close"] < r["ema20"] < r["ema50"]:
        side, trig = "PE", float(r["Low"])
    else:
        return dict(plan_date=str(last_date), trade_date=str(trade_date), index=name, side="NONE",
                    trigger=0.0, stop_pts=0.0, target_pts=0.0, status="done", entered=0, why="trend saaf nahi")
    s = round(STOP_ATR * float(r["atr"]), 1)
    return dict(plan_date=str(last_date), trade_date=str(trade_date), index=name, side=side,
                trigger=round(trig, 1), stop_pts=s, target_pts=round(RR * s, 1), status="pending")


def simulate_day(bars, side, trigger, s, t):
    """bars: us din ke 5-minute candle. Entry trigger toote tab, 2:30 tak. Stop pehle maana jata hai agar dono ek candle me ho."""
    bars = bars.sort_index()
    entry, i = None, None
    for k in range(len(bars)):
        ts, b = bars.index[k], bars.iloc[k]
        if ts.time() > ENTRY_CUTOFF:
            break
        if side == "CE":
            if b["Open"] >= trigger:
                entry, i = float(b["Open"]), k
                break
            if b["High"] >= trigger:
                entry, i = trigger, k
                break
        else:
            if b["Open"] <= trigger:
                entry, i = float(b["Open"]), k
                break
            if b["Low"] <= trigger:
                entry, i = trigger, k
                break
    if entry is None:
        return dict(entered=0, why="trigger nahi laga")
    sign = 1 if side == "CE" else -1
    stop, tgt = entry - sign * s, entry + sign * t
    px, why = float(bars.iloc[-1]["Close"]), "time (3:15)"
    for k in range(i + 1, len(bars)):
        b = bars.iloc[k]
        if sign == 1:
            if b["Open"] <= stop:
                px, why = float(b["Open"]), "stop"
                break
            if b["Low"] <= stop:
                px, why = stop, "stop"
                break
            if b["High"] >= tgt:
                px, why = max(tgt, float(b["Open"])), "target"
                break
        else:
            if b["Open"] >= stop:
                px, why = float(b["Open"]), "stop"
                break
            if b["High"] >= stop:
                px, why = stop, "stop"
                break
            if b["Low"] <= tgt:
                px, why = min(tgt, float(b["Open"])), "target"
                break
    pts = sign * (px - entry)
    return dict(entered=1, entry=round(entry, 1), exit=round(px, 1), why=why, pts=round(pts, 1))


def money(pts, name):
    return pts * DELTA * LOTS[name] - COST_RS


def fmt_rs(x):
    return f"{'+' if x >= 0 else '-'}Rs {abs(x):,.0f}"


def main():
    now = now_ist()
    today = now.date()
    incomplete = now.time() < dt.time(15, 45)
    daily = {}
    for name, sym in SYMS.items():
        d = get_daily(sym)
        if d is None:
            tg("Option scan: index ka data nahi mila. Kal phir koshish hogi, ya GitHub me 'Run workflow' dabao.")
            return
        if incomplete:
            d = d[d.index.date < today]
        daily[name] = daily_ind(d)
    last = daily["NIFTY"].index[-1].date()
    trade_date = (pd.Timestamp(last) + pd.offsets.BDay(1)).date()

    log = pd.read_csv(LOG) if os.path.exists(LOG) else pd.DataFrame(columns=COLS)
    for c in COLS:
        if c not in log.columns:
            log[c] = np.nan
        log[c] = log[c].astype(object) if c in TEXT_COLS else pd.to_numeric(log[c], errors="coerce")
    results = []

    # 1) pichhle plan(on) ka result
    bars_cache = {}
    for ix in log.index[log["status"] == "pending"]:
        row = log.loc[ix]
        td = pd.Timestamp(row["trade_date"]).date()
        if td > last:
            continue
        name = row["index"]
        if name not in bars_cache:
            bars_cache[name] = get_5m(SYMS[name])
        b5 = bars_cache[name]
        day = b5[b5.index.date == td] if b5 is not None else None
        if day is None or len(day) < 30:
            res = dict(entered=0, why="market band ya data nahi")
        else:
            res = simulate_day(day, row["side"], float(row["trigger"]), float(row["stop_pts"]),
                               float(row["target_pts"]))
        log.loc[ix, "status"] = "done"
        log.loc[ix, "entered"] = res["entered"]
        log.loc[ix, "why"] = res["why"]
        if res["entered"]:
            pts = res["pts"]
            log.loc[ix, ["entry", "exit", "pts"]] = [res["entry"], res["exit"], pts]
            log.loc[ix, "R"] = round(pts / float(row["stop_pts"]), 2)
            log.loc[ix, "rs_net"] = round(money(pts, name), 0)
        results.append(log.loc[ix].to_dict())

    # 2) agle din ka plan
    plans = []
    for name, d in daily.items():
        exists = ((log["trade_date"].astype(str) == str(trade_date)) & (log["index"] == name)).any()
        if exists:
            p = log[(log["trade_date"].astype(str) == str(trade_date)) & (log["index"] == name)].iloc[0].to_dict()
        else:
            p = make_plan(d, name, last, trade_date)
            if p is None:
                continue
            log = pd.concat([log, pd.DataFrame([p])], ignore_index=True)
        plans.append(p)
    log[COLS].to_csv(LOG, index=False)

    # 3) message
    L = [f"OPTION PAPER SCAN {last:%d %b %Y} (index, same-day, PAPER)"]
    L.append("")
    if results:
        L.append("PICHHLE PLAN KA RESULT:")
        for r in results:
            if int(r["entered"]) == 1:
                L.append(f"- {r['index']} {r['side']}: entry {float(r['entry']):,.1f} -> exit {float(r['exit']):,.1f} "
                         f"({r['why']}) | {float(r['pts']):+.1f} pts, ~{fmt_rs(float(r['rs_net']))} costs ke baad, "
                         f"{float(r['R']):+.2f}R")
            else:
                L.append(f"- {r['index']}: {r['why']}, koi trade nahi")
        L.append("")
    L.append(f"AGLE DIN KA PLAN ({pd.Timestamp(trade_date):%d %b}):")
    for p in plans:
        name = p["index"]
        if p["side"] == "NONE":
            L.append(f"{name}: koi trade nahi ({p['why']})")
            continue
        s, t = float(p["stop_pts"]), float(p["target_pts"])
        ce = p["side"] == "CE"
        lot = LOTS[name]
        L.append(f"{name}: {'CE (call)' if ce else 'PE (put)'} side, trend {'upar' if ce else 'neeche'} ka")
        L.append(f"   Entry: {name} {float(p['trigger']):,.1f} ke {'upar jate' if ce else 'neeche jate'} hi "
                 f"(pichhle din ka {'high' if ce else 'low'}), sirf 2:30 baje tak")
        L.append(f"   Stop: entry se {s:.1f} pts {'neeche' if ce else 'upar'} | "
                 f"Target: entry se {t:.1f} pts {'upar' if ce else 'neeche'} | Time exit: 3:15")
        L.append(f"   Andaza: stop par ~Rs {s * DELTA * lot + COST_RS:,.0f} nuksaan, target par ~Rs {t * DELTA * lot - COST_RS:,.0f} "
                 f"faayda (1 lot, delta 0.5, lot size {lot} maana)")
    L.append("")
    done = log[(log["status"] == "done") & (pd.to_numeric(log["entered"], errors="coerce") == 1)].copy()
    skipped = int(((log["status"] == "done") & (pd.to_numeric(log["entered"], errors="coerce") == 0)
                   & (log["side"] != "NONE")).sum())
    if len(done):
        rn = pd.to_numeric(done["rs_net"])
        Rr = pd.to_numeric(done["R"])
        L.append(f"SCOREBOARD: {len(done)} trade poore, win {(rn > 0).mean() * 100:.0f}%, average {Rr.mean():+.2f}R, "
                 f"total ~{fmt_rs(float(rn.sum()))} (andaza) | trigger nahi laga: {skipped} din")
        L.append("(Kam se kam 100 trade ke baad hi kuch kaha ja sakta hai.)")
    else:
        L.append("SCOREBOARD: abhi koi option paper trade poora nahi hua.")
    L.append("")
    L.append("Paper me premium note karne ki zarurat nahi, hisaab index points se hota hai (premium, theta aur spread "
             "isme nahi hain, asli nateeja alag ho sakta hai). Ye sirf paper trading hai, financial advice nahi.")
    tg("\n".join(L))


if __name__ == "__main__":
    main()
