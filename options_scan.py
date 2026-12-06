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

STOP_ATR = float(os.environ.get("STOP_ATR") or 0.30)
RR = float(os.environ.get("OPT_RR") or 2.0)
DELTA = 0.5
COST_RS = float(os.environ.get("OPT_COST_RS") or 80)
LOTS = {"NIFTY": int(os.environ.get("LOT_NIFTY") or 75),
        "BANKNIFTY": int(os.environ.get("LOT_BANKNIFTY") or 30)}
SYMS = {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK"}
ENTRY_CUTOFF = dt.time(14, 30)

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


STEP = {"NIFTY": 50, "BANKNIFTY": 100}


def expiry_date(name, trade_date):
    t = pd.Timestamp(trade_date)
    if name == "NIFTY":
        e = t + pd.Timedelta(days=(1 - t.weekday()) % 7)
        return e if e > t else e + pd.Timedelta(days=7)
    for k in range(0, 3):
        m = (t.replace(day=1) + pd.DateOffset(months=k))
        last = m + pd.offsets.MonthEnd(0)
        e = last - pd.Timedelta(days=(last.weekday() - 1) % 7)
        if e > t:
            return e


def contract(name, trigger, side, trade_date):
    strike = int(round(trigger / STEP[name]) * STEP[name])
    return f"{name} {expiry_date(name, trade_date):%d %b} {strike} {side}".upper()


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
    L = [f"OPTION PAPER {last:%d %b}"]
    if results:
        L.append("")
        L.append("PICHHLA RESULT:")
        for r in results:
            if int(r["entered"]) == 1:
                L.append(f"- {r['index']} {r['side']}: {float(r['entry']):,.1f} -> {float(r['exit']):,.1f} ({r['why']})")
                L.append(f"   {float(r['pts']):+.1f} pts | {fmt_rs(float(r['rs_net']))} | {float(r['R']):+.2f}R")
            else:
                L.append(f"- {r['index']}: {r['why']}, trade nahi")
    L.append("")
    L.append(f"PLAN {pd.Timestamp(trade_date):%d %b}:")
    for p in plans:
        name = p["index"]
        L.append("")
        if p["side"] == "NONE":
            L.append(f"{name}: koi trade nahi ({p['why']})")
            continue
        s, t = float(p["stop_pts"]), float(p["target_pts"])
        tr = float(p["trigger"])
        ce = p["side"] == "CE"
        lot = LOTS[name]
        sg = 1 if ce else -1
        L.append(f"{name} - {'CALL (CE)' if ce else 'PUT (PE)'}")
        L.append(f"- KHARIDO: {contract(name, tr, p['side'], p['trade_date'])} (1 lot, {lot} qty)")
        L.append(f"- Kab: {name} index {tr:,.1f} ke {'upar' if ce else 'neeche'} jate hi")
        L.append(f"- Stop: ~{tr - sg * s:,.1f} ({s:.0f} pts)")
        L.append(f"- Target: ~{tr + sg * t:,.1f} ({t:.0f} pts)")
        L.append(f"- Nuksaan ~Rs {s * DELTA * lot + COST_RS:,.0f} | Faayda ~Rs {t * DELTA * lot - COST_RS:,.0f}")
    L.append("")
    L.append("Entry 2:30 tak, nahi laga to chhodo. Exit 3:15 tak.")
    done = log[(log["status"] == "done") & (pd.to_numeric(log["entered"], errors="coerce") == 1)].copy()
    skipped = int(((log["status"] == "done") & (pd.to_numeric(log["entered"], errors="coerce") == 0)
                   & (log["side"] != "NONE")).sum())
    if len(done):
        rn = pd.to_numeric(done["rs_net"])
        Rr = pd.to_numeric(done["R"])
        L.append("")
        L.append(f"SCOREBOARD: {len(done)} trade | win {(rn > 0).mean() * 100:.0f}% | avg {Rr.mean():+.2f}R | "
                 f"total ~{fmt_rs(float(rn.sum()))} | trigger nahi laga {skipped} din")
        L.append("(100 trade ke baad hi kuch kaho)")
    else:
        L.append("SCOREBOARD: abhi koi trade poora nahi hua.")
    L.append("Paper only. Premium/theta/spread shamil nahi, asli result alag hoga.")
    tg("\n".join(L))


if __name__ == "__main__":
    main()
