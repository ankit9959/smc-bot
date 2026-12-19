"""
pa_aw16_live.py — AW16 + Cap 0 (UNLIM) Live & Paper Trading Engine
100% exact backtest parity: calls pa_mtf_bt.py & pa_r23_bt.py directly.
Replaces the old scan_india_5m_ema() loop cleanly inside india_bot.py.

Locked Global Rules:
  - Markets: NIFTY 50 (NSE 99926000, Lot 65) & SENSEX (BSE 99919000, Lot 20)
  - Entry Windows (IST): 09:20-10:30 (560..630) & 13:30-14:30 (810..870)
  - SL Bounds: Min 0.05%, Max 0.16% (strictly under Rs. 1,000/trade)
  - Max 1 trade/day per index per setup | Default combined Cap = 0 (UNLIM)
  - Exit: Fixed RR target (no trailing) OR EOD close at 15:20+ IST
  - Crash-safe state persisted to aw16_state.json + aw16_paper_trades.csv
"""
import csv
import datetime
import json
import os
import time
import requests

import angel_api
import pa_mtf_bt as pmb
import pa_r23_bt as r23

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
STATE_FILE = "aw16_state.json"
LOG_CSV = "aw16_paper_trades.csv"

MIN_SL_PCT = 0.0005
MAX_SL_PCT = 0.0016
DAILY_LOSS_ALERT = -5000.0
EOD_CLOSE_MINS = 15 * 60 + 20  # 15:20 IST

# Exact Angel One interval mapping + lookback days + cache TTL (seconds) + theta_mult
TF_LIVE = {
    "1D":  ("ONE_DAY",        95, 1800, 125.0),
    "1H":  ("ONE_HOUR",       32,  300,  20.0),
    "30m": ("THIRTY_MINUTE",  24,  240,  10.0),
    "15m": ("FIFTEEN_MINUTE", 16,  180,   5.0),
    "5m":  ("FIVE_MINUTE",    10,   90,   5.0 / 3.0),
    "3m":  ("THREE_MINUTE",    8,   60,   1.0),
}

# Market metadata fallback (matches pmb.MARKETS: name, exch, tok, lot)
MARKETS = [
    ("NIFTY 50", "NSE", "99926000", 65, 50,  (60, 140)),
    ("SENSEX",   "BSE", "99919000", 20, 100, (120, 260)),
]

AW16 = [
  {
    "id": "AW01",
    "round": "R1",
    "ltf": "5m",
    "mode": "CH",
    "bl": "CH S15+F5",
    "htag": "1D:STR",
    "slm": "2C",
    "rr": 10
  },
  {
    "id": "AW02",
    "round": "R3",
    "ltf": "3m",
    "mode": "GAP",
    "bl": "GAP FILL G0.75 T",
    "htag": "1H:STR",
    "slm": "LV",
    "rr": 2
  },
  {
    "id": "AW03",
    "round": "R3",
    "ltf": "5m",
    "mode": "MSS",
    "bl": "MSS S12 G0.08 W6",
    "htag": "1H:STR",
    "slm": "1C",
    "rr": 4
  },
  {
    "id": "AW04",
    "round": "R1",
    "ltf": "3m",
    "mode": "SWP",
    "bl": "SWP N5 W5G0.05 W4",
    "htag": "5m:EMA",
    "slm": "1C",
    "rr": 8
  },
  {
    "id": "AW05",
    "round": "R3",
    "ltf": "15m",
    "mode": "GAP",
    "bl": "GAP GO G0.75 C",
    "htag": "1H:EMA",
    "slm": "2C",
    "rr": 3
  },
  {
    "id": "AW06",
    "round": "R2",
    "ltf": "3m",
    "mode": "BRK",
    "bl": "BRK S4 I0.15 W20",
    "htag": "15m:MOM",
    "slm": "LV",
    "rr": 9
  },
  {
    "id": "AW07",
    "round": "R1",
    "ltf": "3m",
    "mode": "SWP",
    "bl": "SWP N5 W5G0.05 W5",
    "htag": "30m:EMA",
    "slm": "1C",
    "rr": 5
  },
  {
    "id": "AW08",
    "round": "R1",
    "ltf": "5m",
    "mode": "CH",
    "bl": "CH S15+F3",
    "htag": "1H:STR",
    "slm": "2C",
    "rr": 6
  },
  {
    "id": "AW09",
    "round": "R1",
    "ltf": "30m",
    "mode": "ORB",
    "bl": "ORB 15m RET B0.05",
    "htag": "1D:EMA",
    "slm": "2C",
    "rr": 7
  },
  {
    "id": "AW10",
    "round": "R3",
    "ltf": "3m",
    "mode": "NR7",
    "bl": "NR7 ID",
    "htag": "1H:EMA",
    "slm": "LV",
    "rr": 2
  },
  {
    "id": "AW11",
    "round": "R2",
    "ltf": "3m",
    "mode": "BRK",
    "bl": "BRK S4 I0.10 W5",
    "htag": "1H:MOM",
    "slm": "2C",
    "rr": 9
  },
  {
    "id": "AW12",
    "round": "R1",
    "ltf": "3m",
    "mode": "FVG",
    "bl": "FVG CONT G0.15",
    "htag": "15m:MOM",
    "slm": "1C",
    "rr": 2
  },
  {
    "id": "AW13",
    "round": "R1",
    "ltf": "3m",
    "mode": "PDHL",
    "bl": "PDHL REJ B0.08",
    "htag": "30m:MOM",
    "slm": "2C",
    "rr": 3
  },
  {
    "id": "AW14",
    "round": "R1",
    "ltf": "3m",
    "mode": "ORB",
    "bl": "ORB 45m RET B0.05",
    "htag": "1D:MOM",
    "slm": "2C",
    "rr": 6
  },
  {
    "id": "AW15",
    "round": "R3",
    "ltf": "3m",
    "mode": "CPR",
    "bl": "CPR R1S1 REJ B0.02",
    "htag": "15m:EMA",
    "slm": "2C",
    "rr": 6
  },
  {
    "id": "AW16",
    "round": "R3",
    "ltf": "1H",
    "mode": "EQHL",
    "bl": "EQHL N20 T0.06 C",
    "htag": "1D:EMA",
    "slm": "LV",
    "rr": 10
  }
]

# In-memory cache & state
_CANDLE_CACHE = {}   # tf -> (fetched_ts, loaded_dict)
_LAST_HB = 0.0
_STATE = None


def _default_state(today_str):
    return {
        "date": today_str,
        "cap": 0,            # 0 = UNLIM (locked default)
        "done_keys": [],     # ["AW01|NIFTY 50", ...]
        "active": {},      # "AW01|NIFTY 50" -> trade dict
        "daily_count": {}, # "NIFTY 50": n, "SENSEX": m
        "closed_count": 0,
        "wins": 0,
        "losses": 0,
        "day_pnl": 0.0,
        "loss_alerted": False,
        "last_err": "",
    }


def _load_state():
    global _STATE
    today_str = datetime.datetime.now(IST).strftime("%Y-%m-%d")
    if _STATE is not None and _STATE.get("date") == today_str:
        return _STATE
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                st = json.load(f)
            if st.get("date") == today_str:
                _STATE = st
                return _STATE
            # Preserve user's chosen cap across days
            prev_cap = int(st.get("cap", 0))
            _STATE = _default_state(today_str)
            _STATE["cap"] = prev_cap
            _save_state()
            return _STATE
        except Exception:
            pass
    _STATE = _default_state(today_str)
    _save_state()
    return _STATE


def _save_state():
    if _STATE is None:
        return
    try:
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_STATE, f, indent=2)
        os.replace(tmp, STATE_FILE)
    except Exception as e:
        print("aw16 save_state err:", e)


def _append_csv(row_dict):
    cols = [
        "date", "sid", "setup", "index", "side", "entry_time", "exit_time",
        "entry_spot", "sl_spot", "target_spot", "exit_spot", "risk_pts",
        "r_mult", "pnl_rs", "reason", "mode", "opt_sym", "qty"
    ]
    exists = os.path.exists(LOG_CSV)
    try:
        with open(LOG_CSV, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            if not exists:
                w.writeheader()
            w.writerow({c: row_dict.get(c, "") for c in cols})
    except Exception as e:
        print("aw16 csv err:", e)


def _parse_iso_epoch(ts_str):
    # Angel One format: "2026-12-19T09:15:00+05:30"
    dt = datetime.datetime.fromisoformat(ts_str)
    return int(dt.timestamp())


def _tf_bar_seconds(tf):
    return {"1D": 86400, "1H": 3600, "30m": 1800, "15m": 900, "5m": 300, "3m": 180}[tf]


def _get_angel_creds():
    ak = getattr(angel_api, "API_KEY", None) or os.environ.get("ANGEL_API_KEY", "")
    rl = angel_api.ensure_login()
    jwt = rl[0] if isinstance(rl, (tuple, list)) else (rl if isinstance(rl, str) else getattr(angel_api, "_jwt", ""))
    hdr = angel_api._hdr(ak, str(jwt))
    px = angel_api._proxies() if hasattr(angel_api, "_proxies") else (angel_api._proxy_dict() if hasattr(angel_api, "_proxy_dict") else None)
    url = getattr(pmb, "HIST_URL", "https://apiconnect.angelone.in/rest/secure/angelbroking/historical/v1/getCandleData")
    return url, ak, hdr, px


def _build_mkt_tuple(rows, lot, theta_mult, tf, today_str, drop_forming=True):
    if drop_forming and rows:
        now_ep = int(time.time())
        bar_sec = _tf_bar_seconds(tf)
        last_ep = _parse_iso_epoch(rows[-1][0])
        # Drop currently forming candle so signals match closed-bar backtest exactly
        if tf != "1D" and now_ep < last_ep + bar_sec:
            rows = rows[:-1]
    n = len(rows)
    if n < 25:
        return None
    os_, hs, ls, cs, mins_a, ts_open, ts_close, in_win = [], [], [], [], [], [], [], []
    d_strs = []
    bar_sec = _tf_bar_seconds(tf)
    for r in rows:
        ts_s = r[0]
        d_s = ts_s[:10]
        d_strs.append(d_s)
        os_.append(float(r[1]))
        hs.append(float(r[2]))
        ls.append(float(r[3]))
        cs.append(float(r[4]))
        mm = int(ts_s[11:13]) * 60 + int(ts_s[14:16])
        mins_a.append(mm)
        ep = _parse_iso_epoch(ts_s)
        ts_open.append(ep)
        ts_close.append(ep + bar_sec)
        ok_time = (560 <= mm <= 630) or (810 <= mm <= 870)
        in_win.append(ok_time and d_s == today_str)

    day_start = [0] * n
    day_end = [0] * n
    pdh = [0.0] * n
    pdl = [0.0] * n
    prev_h = prev_l = 0.0
    i = 0
    while i < n:
        k = i
        cur_d = d_strs[i]
        dh, dl = hs[i], ls[i]
        while k + 1 < n and d_strs[k + 1] == cur_d:
            k += 1
            if hs[k] > dh: dh = hs[k]
            if ls[k] < dl: dl = ls[k]
        for m in range(i, k + 1):
            day_start[m] = i
            day_end[m] = k
            pdh[m] = prev_h
            pdl[m] = prev_l
        prev_h, prev_l = dh, dl
        i = k + 1

    # EXACT 15-element tuple matching ~/pa_mtf_bt.py line 260
    return (lot, theta_mult, os_, hs, ls, cs, mins_a, day_start, day_end, in_win, pdh, pdl, ts_open, ts_close, {})


def _fetch_live_tf(tf, force=False):
    now_t = time.time()
    interval, lookback_days, ttl, theta_mult = TF_LIVE[tf]
    cached = _CANDLE_CACHE.get(tf)
    if (not force) and cached and (now_t - cached[0]) < ttl:
        return cached[1]

    url, ak, hdr, px = _get_angel_creds()
    now_dt = datetime.datetime.now(IST)
    today_str = now_dt.strftime("%Y-%m-%d")
    start_dt = now_dt - datetime.timedelta(days=lookback_days)
    from_s = start_dt.strftime("%Y-%m-%d 09:15")
    to_s = now_dt.strftime("%Y-%m-%d 15:30")

    loaded = {}
    for nm, exch, tok, lot, _, _ in MARKETS:
        body = {"exchange": exch, "symboltoken": tok, "interval": interval, "fromdate": from_s, "todate": to_s}
        rows = None
        for att in range(3):
            try:
                resp = requests.post(url, headers=hdr, json=body, proxies=px, timeout=18).json()
                data = resp.get("data") or []
                if data:
                    rows = data
                    break
                msg = str(resp.get("message") or resp.get("errorcode") or "")
                if "Invalid" in msg or "Token" in msg:
                    rl2 = angel_api.ensure_login(force=True)
                    jwt2 = rl2[0] if isinstance(rl2, (tuple, list)) else (rl2 if isinstance(rl2, str) else getattr(angel_api, "_jwt", ""))
                    hdr = angel_api._hdr(ak, str(jwt2))
            except Exception:
                pass
            time.sleep(0.8 + att * 0.6)
        if not rows:
            # Keep previous valid cache if API glitched
            return cached[1] if cached else None
        tup = _build_mkt_tuple(rows, lot, theta_mult, tf, today_str, drop_forming=True)
        if tup is None:
            return cached[1] if cached else None
        loaded[nm] = tup
        time.sleep(0.25)

    _CANDLE_CACHE[tf] = (now_t, loaded)
    return loaded


def _compute_sl(mkt, is_l, entry_i, lv_p, slm):
    hs, ls, cs = mkt[3], mkt[4], mkt[5]
    entry = cs[entry_i]
    if slm == "LV":
        sl_raw = lv_p
    elif slm == "1C":
        sl_raw = ls[entry_i] if is_l else hs[entry_i]
    else:  # "2C"
        j0 = max(0, entry_i - 1)
        sl_raw = min(ls[j0], ls[entry_i]) if is_l else max(hs[j0], hs[entry_i])

    risk = (entry - sl_raw) if is_l else (sl_raw - entry)
    if risk <= 0:
        return None
    pct = risk / entry
    if pct < MIN_SL_PCT or pct > MAX_SL_PCT:
        return None
    return entry, sl_raw, risk


def _calc_option_pnl(r_mult, risk_pts, bars_held, theta_mult, lot):
    return (r_mult * risk_pts * 0.35 * lot) - (bars_held * 0.09 * theta_mult * lot) - 55.0


def _close_active_trade(st, key, tr, exit_spot, reason, send_tg, now_dt):
    is_l = tr["side"] == "BUY"
    risk = tr["risk"]
    r_mult = ((exit_spot - tr["entry"]) if is_l else (tr["entry"] - exit_spot)) / risk
    r_mult = max(-1.2, min(float(tr["rr"]), r_mult))
    bars_held = max(1, int((time.time() - tr["entry_ts"]) / _tf_bar_seconds(tr["ltf"])))
    pnl = _calc_option_pnl(r_mult, risk, bars_held, tr["theta_mult"], tr["lot"])

    ord_msg = "PAPER"
    if angel_api._auto_trade and tr.get("opt_sym") and tr.get("opt_tok"):
        ok, res = angel_api.place_order(tr["opt_sym"], tr["opt_tok"], tr["qty"], "SELL")
        ord_msg = f"LIVE SELL {res}" if ok else f"SELL ERR {res}"

    st["closed_count"] += 1
    st["day_pnl"] += pnl
    if pnl > 0:
        st["wins"] += 1
    else:
        st["losses"] += 1
    st["active"].pop(key, None)
    _save_state()

    _append_csv({
        "date": st["date"], "sid": tr["sid"], "setup": tr["setup"], "index": tr["index"],
        "side": tr["side"], "entry_time": tr["entry_time"], "exit_time": now_dt.strftime("%H:%M"),
        "entry_spot": f"{tr['entry']:.2f}", "sl_spot": f"{tr['sl']:.2f}",
        "target_spot": f"{tr['target']:.2f}", "exit_spot": f"{exit_spot:.2f}",
        "risk_pts": f"{risk:.2f}", "r_mult": f"{r_mult:+.2f}",
        "pnl_rs": f"{pnl:+.0f}", "reason": reason,
        "mode": "LIVE" if angel_api._auto_trade else "PAPER",
        "opt_sym": tr.get("opt_sym", ""), "qty": tr.get("qty", tr["lot"]),
    })

    icon = "TARGET" if reason == "TARGET" else ("SL" if reason == "SL" else "EOD")
    send_tg(
        f"<b>AW16 {icon} [{tr['sid']}] {tr['index']} {tr['side']}</b>\n"
        f"Setup: {tr['setup']} | {ord_msg}\n"
        f"Exit: {exit_spot:.2f} ({r_mult:+.2f}R) | P&amp;L: <b>₹{pnl:+,.0f}</b>\n"
        f"Day Total: <b>₹{st['day_pnl']:+,.0f}</b> ({st['wins']}W/{st['losses']}L)"
    )

    if (not st.get("loss_alerted")) and st["day_pnl"] <= DAILY_LOSS_ALERT:
        st["loss_alerted"] = True
        _save_state()
        send_tg(f"<b>SAFETY ALERT:</b> AW16 Day P&amp;L ₹{st['day_pnl']:+,.0f} crossed ₹{DAILY_LOSS_ALERT:,.0f}!")


def _check_exits(st, tf_data, now_dt, mins, send_tg):
    if not st["active"]:
        return
    force_eod = mins >= EOD_CLOSE_MINS
    for key in list(st["active"].keys()):
        tr = st["active"][key]
        ld = tf_data.get(tr["ltf"])
        if not ld or tr["index"] not in ld:
            continue
        mkt = ld[tr["index"]]
        live_c = mkt[5][-1]
        live_h = mkt[3][-1]
        live_l = mkt[4][-1]
        is_l = tr["side"] == "BUY"
        if is_l:
            if live_l <= tr["sl"]:
                _close_active_trade(st, key, tr, tr["sl"], "SL", send_tg, now_dt)
            elif live_h >= tr["target"]:
                _close_active_trade(st, key, tr, tr["target"], "TARGET", send_tg, now_dt)
            elif force_eod:
                _close_active_trade(st, key, tr, live_c, "EOD", send_tg, now_dt)
        else:
            if live_h >= tr["sl"]:
                _close_active_trade(st, key, tr, tr["sl"], "SL", send_tg, now_dt)
            elif live_l <= tr["target"]:
                _close_active_trade(st, key, tr, tr["target"], "TARGET", send_tg, now_dt)
            elif force_eod:
                _close_active_trade(st, key, tr, live_c, "EOD", send_tg, now_dt)


def scan_aw16_live(send_tg):
    global _LAST_HB
    now_dt = datetime.datetime.now(IST)
    if now_dt.weekday() not in (0, 1, 2, 3, 4):
        return
    mins = now_dt.hour * 60 + now_dt.minute
    if mins < 9 * 60 + 18 or mins > 15 * 60 + 32:
        return

    st = _load_state()
    need_tfs = ("1D", "1H", "30m", "15m", "5m", "3m")
    tf_data = {}
    tf_bias = {}
    for tf in need_tfs:
        ld = _fetch_live_tf(tf)
        if not ld:
            st["last_err"] = f"TF {tf} fetch empty"
            return
        tf_data[tf] = ld
    st["last_err"] = ""

    # 1) Always check SL / Target / EOD exits first
    _check_exits(st, tf_data, now_dt, mins, send_tg)

    # 2) Heartbeat every 30 min
    if time.time() - _LAST_HB >= 1800:
        _LAST_HB = time.time()
        cap_lbl = "UNLIM(0)" if st["cap"] == 0 else f"CAP{st['cap']}"
        mode_lbl = "LIVE" if angel_api._auto_trade else "PAPER"
        send_tg(
            f"<b>AW16 {mode_lbl} OK ({now_dt.strftime('%H:%M')} IST)</b>\n"
            f"Cap: {cap_lbl} | Active: {len(st['active'])} | Closed: {st['closed_count']}\n"
            f"Day P&amp;L: <b>₹{st['day_pnl']:+,.0f}</b> ({st['wins']}W/{st['losses']}L)"
        )

    # 3) Check entries only inside locked windows
    in_win = (560 <= mins <= 630) or (810 <= mins <= 870)
    if not in_win:
        return

    need_htfs = {s["htag"].split(":")[0] for s in AW16 if s["htag"] != "NONE"}
    for htf in need_htfs:
        tf_bias[htf] = pmb._compute_htf_bias(tf_data[htf])

    # Build signals once per (ltf, mode)
    by_lm = {}
    for s in AW16:
        by_lm.setdefault((s["ltf"], s["mode"]), []).append(s)

    today_str = st["date"]
    for (ltf, mode), slist in by_lm.items():
        ld = tf_data[ltf]
        sig_dict = dict(pmb._build_signals(mode, ld)) if mode in r23.R1_MODES else dict(r23.build_new_signals(mode, ld))

        for s in slist:
            sm = sig_dict.get(s["bl"])
            if not sm:
                continue
            htf, bt = s["htag"].split(":") if s["htag"] != "NONE" else (None, None)
            hb = tf_bias[htf] if htf else None

            for nm, _, _, lot, step, pr in MARKETS:
                key = f"{s['id']}|{nm}"
                if key in st["done_keys"] or key in st["active"]:
                    continue
                if st["cap"] > 0 and st["daily_count"].get(nm, 0) >= st["cap"]:
                    continue
                raw_sigs = sm.get(nm)
                if not raw_sigs:
                    continue
                mkt = ld[nm]
                last_i = len(mkt[5]) - 1
                # Look only at the freshly closed bar (last_i) inside today's window
                if not mkt[9][last_i]:
                    continue
                hit = None
                for entry_i, is_l, lv_p in raw_sigs:
                    if entry_i == last_i:
                        hit = (entry_i, is_l, lv_p)
                        break
                if not hit:
                    continue
                entry_i, is_l, lv_p = hit

                if htf:
                    al = pmb._align_htf(mkt[12], hb[nm][0], hb[nm][1][bt])
                    b = al[entry_i]
                    if (is_l and b != 1) or ((not is_l) and b != -1):
                        continue

                sl_res = _compute_sl(mkt, is_l, entry_i, lv_p, s["slm"])
                if not sl_res:
                    continue
                entry, sl_spot, risk = sl_res
                target = (entry + s["rr"] * risk) if is_l else (entry - s["rr"] * risk)
                opt_type = "CE" if is_l else "PE"

                opt_sym = opt_tok = ""
                opt_ltp = 0.0
                qty = lot
                ord_msg = "PAPER"
                try:
                    atm = round(entry / step) * step
                    opt_sym, opt_tok, real_lot, opt_ltp = angel_api.find_option_by_price(nm, atm, step, opt_type, pr[0], pr[1])
                    qty = real_lot or lot
                except Exception:
                    pass

                if angel_api._auto_trade:
                    if not (opt_sym and opt_tok):
                        send_tg(f"<b>SKIP {s['id']} {nm}:</b> No option contract found.")
                        st["done_keys"].append(key)
                        _save_state()
                        continue
                    ok, res = angel_api.place_order(opt_sym, opt_tok, qty, "BUY")
                    if not ok:
                        send_tg(f"<b>BUY ERR {s['id']} {nm}:</b> {res}")
                        st["done_keys"].append(key)
                        _save_state()
                        continue
                    ord_msg = f"LIVE BUY {res}"

                tr = {
                    "sid": s["id"], "setup": f"[{ltf}] {s['bl']}", "ltf": ltf,
                    "index": nm, "side": "BUY" if is_l else "SELL", "opt_type": opt_type,
                    "entry": entry, "sl": sl_spot, "target": target, "risk": risk,
                    "rr": s["rr"], "lot": lot, "qty": qty, "theta_mult": mkt[1],
                    "entry_ts": time.time(), "entry_time": now_dt.strftime("%H:%M"),
                    "opt_sym": opt_sym or f"ATM-{opt_type}", "opt_tok": opt_tok or "",
                }
                st["active"][key] = tr
                st["done_keys"].append(key)
                st["daily_count"][nm] = st["daily_count"].get(nm, 0) + 1
                _save_state()

                mode_lbl = "LIVE" if angel_api._auto_trade else "PAPER"
                send_tg(
                    f"<b>AW16 {mode_lbl} ENTRY [{s['id']}] {nm} {tr['side']}</b>\n"
                    f"Setup: <code>[{ltf}] {s['bl']}</code> | Bias: <code>{s['htag']}</code>\n"
                    f"Contract: {tr['opt_sym']} (Qty {qty}) | {ord_msg}\n"
                    f"Spot: {entry:.2f} | SL: {sl_spot:.2f} ({s['slm']}) | TGT: {target:.2f} (1:{s['rr']})\n"
                    f"Risk: {risk:.2f} pts (~₹{risk*0.35*lot:,.0f})"
                )


def status_text():
    st = _load_state()
    cap_lbl = "UNLIM(0)" if st["cap"] == 0 else f"CAP{st['cap']}"
    mode_lbl = "LIVE (REAL)" if angel_api._auto_trade else "PAPER (SAFE)"
    act = "\n".join(f"• {v['sid']} {v['index']} {v['side']} @{v['entry']:.1f} SL:{v['sl']:.1f} T:{v['target']:.1f}" for v in st["active"].values()) or "• None"
    return (
        f"<b>AW16 STATUS ({st['date']})</b>\n"
        f"Mode: <b>{mode_lbl}</b> | Cap: <b>{cap_lbl}</b>\n"
        f"Trades Today: NIFTY {st['daily_count'].get('NIFTY 50',0)} | SENSEX {st['daily_count'].get('SENSEX',0)}\n"
        f"Closed: {st['closed_count']} ({st['wins']}W/{st['losses']}L) | Day P&amp;L: <b>₹{st['day_pnl']:+,.0f}</b>\n"
        f"Err: {st['last_err'] or 'None'}\n"
        f"<b>Active:</b>\n{act}"
    )


def set_cap(n):
    st = _load_state()
    st["cap"] = max(0, min(16, int(n)))
    _save_state()
    lbl = "UNLIM(0)" if st["cap"] == 0 else f"CAP{st['cap']}"
    return f"AW16 Daily Cap updated to <b>{lbl}</b> per index."


def dry_run_test():
    """Verify live Angel One fetch + all 16 AW16 setup keys resolve cleanly (ZERO orders)."""
    t0 = time.time()
    tf_data = {}
    lines = ["<b>AW16 DRY-RUN TEST (NO ORDERS)</b>"]
    for tf in ("1D", "1H", "30m", "15m", "5m", "3m"):
        ld = _fetch_live_tf(tf, force=True)
        if not ld:
            lines.append(f"ERR TF {tf}: fetch failed")
            return "\n".join(lines)
        n_b = len(ld["NIFTY 50"][5])
        s_b = len(ld["SENSEX"][5])
        lines.append(f"OK {tf:3s}: NIFTY {n_b}b | SENSEX {s_b}b")
        tf_data[tf] = ld

    matched = 0
    missing = []
    by_lm = {}
    for s in AW16:
        by_lm.setdefault((s["ltf"], s["mode"]), []).append(s)
    for (ltf, mode), slist in by_lm.items():
        ld = tf_data[ltf]
        sig_dict = dict(pmb._build_signals(mode, ld)) if mode in r23.R1_MODES else dict(r23.build_new_signals(mode, ld))
        for s in slist:
            if s["bl"] in sig_dict:
                matched += 1
            else:
                missing.append(f"{s['id']}: {s['bl']}")
    lines.append(f"<b>Setups Matched: {matched}/16</b> ({time.time()-t0:.1f}s)")
    if missing:
        lines.append("MISSING: " + ", ".join(missing))
    else:
        lines.append("100% READY FOR LIVE PAPER TRADING!")
    return "\n".join(lines)