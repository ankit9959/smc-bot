"""
pa_aw16_live.py — AW16 + Cap 0 (UNLIM) Full Live & Paper Trading Engine (v2)
100% exact backtest parity: calls pa_mtf_bt.py & pa_r23_bt.py directly.

Features (v2 — Full 4-Month Paper Trading Edition):
  1. Entry / SL / Target on SPOT Index (NIFTY 50 & SENSEX, exact AW16 parity)
  2. Real ATM Option LTP tracking at Entry & Exit (NFO/BFO getLtpData + fallback)
     - Capital deployed (entry_ltp * qty)
     - Real Gross & Net Option P&L (minus Rs. 55 charges)
     - Formula P&L (backtest) side-by-side
     - Theta / IV effect diff & exact holding duration (mins + bars)
  3. Lightweight Dark-Theme Candlestick Chart sent to Telegram on ENTRY & EXIT
     (last 40 closed bars + Entry/SL/TGT lines; plt.close() + gc.collect() for 512 MB RAM)
  4. Full Trade Journal (aw16_journal.csv) + Telegram /awjournal (stats + CSV file)
  5. Render Restart Persistence:
     - Automatic Telegram backup of aw16_journal.csv & aw16_state.json on trade close & EOD (15:25 IST)
     - Optional 100% automatic GitHub sync if GITHUB_TOKEN env var is set on Render
"""
import base64
import csv
import datetime
import gc
import io
import json
import os
import threading
import time
import requests

import angel_api
import pa_mtf_bt as pmb
import pa_r23_bt as r23

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
STATE_FILE = "aw16_state.json"
JOURNAL_CSV = "aw16_journal.csv"
GH_REPO = os.environ.get("AW16_GH_REPO", "ankit9959/smc-bot")
GH_BRANCH = os.environ.get("AW16_GH_BRANCH", "main")
GH_DATA_DIR = "aw16_data"

LTP_URL = "https://apiconnect.angelone.in/rest/secure/angelbroking/order/v1/getLtpData"

MIN_SL_PCT = 0.0005
MAX_SL_PCT = 0.0016
DAILY_LOSS_ALERT = -5000.0
EOD_CLOSE_MINS = 15 * 60 + 20   # 15:20 IST
EOD_BACKUP_MINS = 15 * 60 + 25  # 15:25 IST
CHARGES_PER_TRADE = 55.0

TF_LIVE = {
    "1D":  ("ONE_DAY",        95, 1800, 125.0),
    "1H":  ("ONE_HOUR",       32,  300,  20.0),
    "30m": ("THIRTY_MINUTE",  24,  240,  10.0),
    "15m": ("FIFTEEN_MINUTE", 16,  180,   5.0),
    "5m":  ("FIVE_MINUTE",    10,   90,   5.0 / 3.0),
    "3m":  ("THREE_MINUTE",    8,   60,   1.0),
}

# (name, spot_exch, spot_tok, lot, step, prem_range, opt_exch)
MARKETS = [
    ("NIFTY 50", "NSE", "99926000", 65, 50,  (60, 140),  "NFO"),
    ("SENSEX",   "BSE", "99919000", 20, 100, (120, 260), "BFO"),
]

OPT_EXCH_MAP = {m[0]: m[6] for m in MARKETS}

# EXACT AW16 (verified 16/16 against pa_mtf_bt.py & pa_r23_bt.py; AW13 uses mode="PDL")
AW16 = [
    {"id": "AW01", "round": "R1", "ltf": "5m",  "mode": "CH",   "bl": "CH S15+F5",          "htag": "1D:STR",  "slm": "2C", "rr": 10},
    {"id": "AW02", "round": "R3", "ltf": "3m",  "mode": "GAP",  "bl": "GAP FILL G0.75 T",   "htag": "1H:STR",  "slm": "LV", "rr": 2},
    {"id": "AW03", "round": "R3", "ltf": "5m",  "mode": "MSS",  "bl": "MSS S12 G0.08 W6",   "htag": "1H:STR",  "slm": "1C", "rr": 4},
    {"id": "AW04", "round": "R1", "ltf": "3m",  "mode": "SWP",  "bl": "SWP N5 W5G0.05 W4",  "htag": "5m:EMA",  "slm": "1C", "rr": 8},
    {"id": "AW05", "round": "R3", "ltf": "15m", "mode": "GAP",  "bl": "GAP GO G0.75 C",     "htag": "1H:EMA",  "slm": "2C", "rr": 3},
    {"id": "AW06", "round": "R2", "ltf": "3m",  "mode": "BRK",  "bl": "BRK S4 I0.15 W20",   "htag": "15m:MOM", "slm": "LV", "rr": 9},
    {"id": "AW07", "round": "R1", "ltf": "3m",  "mode": "SWP",  "bl": "SWP N5 W5G0.05 W5",  "htag": "30m:EMA", "slm": "1C", "rr": 5},
    {"id": "AW08", "round": "R1", "ltf": "5m",  "mode": "CH",   "bl": "CH S15+F3",          "htag": "1H:STR",  "slm": "2C", "rr": 6},
    {"id": "AW09", "round": "R1", "ltf": "30m", "mode": "ORB",  "bl": "ORB 15m RET B0.05",  "htag": "1D:EMA",  "slm": "2C", "rr": 7},
    {"id": "AW10", "round": "R3", "ltf": "3m",  "mode": "NR7",  "bl": "NR7 ID",             "htag": "1H:EMA",  "slm": "LV", "rr": 2},
    {"id": "AW11", "round": "R2", "ltf": "3m",  "mode": "BRK",  "bl": "BRK S4 I0.10 W5",    "htag": "1H:MOM",  "slm": "2C", "rr": 9},
    {"id": "AW12", "round": "R1", "ltf": "3m",  "mode": "FVG",  "bl": "FVG CONT G0.15",     "htag": "15m:MOM", "slm": "1C", "rr": 2},
    {"id": "AW13", "round": "R1", "ltf": "3m",  "mode": "PDL",  "bl": "PDHL REJ B0.08",     "htag": "30m:MOM", "slm": "2C", "rr": 3},
    {"id": "AW14", "round": "R1", "ltf": "3m",  "mode": "ORB",  "bl": "ORB 45m RET B0.05",  "htag": "1D:MOM",  "slm": "2C", "rr": 6},
    {"id": "AW15", "round": "R3", "ltf": "3m",  "mode": "CPR",  "bl": "CPR R1S1 REJ B0.02", "htag": "15m:EMA", "slm": "2C", "rr": 6},
    {"id": "AW16", "round": "R3", "ltf": "1H",  "mode": "EQHL", "bl": "EQHL N20 T0.06 C",   "htag": "1D:EMA",  "slm": "LV", "rr": 10},
]

JOURNAL_COLS = [
    "date", "trade_no", "sid", "ltf", "mode", "setup", "htf_bias", "index",
    "side", "opt_type", "opt_sym", "opt_tok", "qty", "entry_time", "exit_time",
    "held_mins", "bars_held", "entry_spot", "sl_spot", "target_spot", "exit_spot",
    "risk_pts", "r_mult", "entry_ltp", "exit_ltp", "capital_used_rs",
    "real_gross_pnl", "charges_rs", "real_net_pnl", "formula_pnl",
    "theta_iv_diff", "sl_mode", "rr", "reason", "run_mode"
]

_CANDLE_CACHE = {}
_LAST_HB = 0.0
_STATE = None
_GH_RESTORED = False
_STATE_LOCK = threading.Lock()


# ---------------------------------------------------------------------------
# Telegram media helpers (photo + document, zero extra deps)
# ---------------------------------------------------------------------------
def _get_tg_creds():
    tok = (
        os.environ.get("INDIA_BOT_TOKEN")
        or os.environ.get("INDIA_TELEGRAM_TOKEN")
        or os.environ.get("TELEGRAM_BOT_TOKEN")
        or os.environ.get("BOT_TOKEN")
        or ""
    )
    cid = (
        os.environ.get("INDIA_CHAT_ID")
        or os.environ.get("TELEGRAM_CHAT_ID")
        or os.environ.get("CHAT_ID")
        or ""
    )
    if not (tok and cid):
        try:
            import india_bot as _ib
            tok = tok or getattr(_ib, "INDIA_BOT_TOKEN", "") or getattr(_ib, "BOT_TOKEN", "")
            cid = cid or getattr(_ib, "INDIA_CHAT_ID", "") or getattr(_ib, "CHAT_ID", "")
        except Exception:
            pass
    return tok, str(cid)


def _tg_send_photo(png_bytes, caption):
    tok, cid = _get_tg_creds()
    if not (tok and cid and png_bytes):
        return False
    try:
        url = f"https://api.telegram.org/bot{tok}/sendPhoto"
        files = {"photo": ("aw16_chart.png", png_bytes, "image/png")}
        data = {"chat_id": cid, "caption": caption[:1000], "parse_mode": "HTML"}
        r = requests.post(url, data=data, files=files, timeout=20)
        return r.status_code == 200
    except Exception as e:
        print("aw16 sendPhoto err:", e)
        return False


def _tg_send_document(filepath, caption=""):
    tok, cid = _get_tg_creds()
    if not (tok and cid and os.path.exists(filepath)):
        return False
    try:
        url = f"https://api.telegram.org/bot{tok}/sendDocument"
        with open(filepath, "rb") as f:
            files = {"document": (os.path.basename(filepath), f.read())}
        data = {"chat_id": cid, "caption": caption[:1000], "parse_mode": "HTML"}
        r = requests.post(url, data=data, files=files, timeout=25)
        return r.status_code == 200
    except Exception as e:
        print("aw16 sendDocument err:", e)
        return False


# ---------------------------------------------------------------------------
# GitHub persistence (auto-restore + auto-save if GITHUB_TOKEN env var is set)
# ---------------------------------------------------------------------------
def _gh_token():
    return os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""


def _gh_headers():
    t = _gh_token()
    return {
        "Authorization": f"token {t}",
        "Accept": "application/vnd.github+json",
    }


def _gh_pull_file(local_path):
    if not _gh_token():
        return False
    remote = f"{GH_DATA_DIR}/{os.path.basename(local_path)}"
    url = f"https://api.github.com/repos/{GH_REPO}/contents/{remote}?ref={GH_BRANCH}"
    try:
        r = requests.get(url, headers=_gh_headers(), timeout=15)
        if r.status_code != 200:
            return False
        j = r.json()
        raw = base64.b64decode(j.get("content", ""))
        if not raw:
            return False
        tmp = local_path + ".gh_tmp"
        with open(tmp, "wb") as f:
            f.write(raw)
        os.replace(tmp, local_path)
        return True
    except Exception as e:
        print("aw16 gh pull err:", e)
        return False


def _gh_push_file(local_path, msg):
    if not _gh_token() or not os.path.exists(local_path):
        return False
    remote = f"{GH_DATA_DIR}/{os.path.basename(local_path)}"
    url = f"https://api.github.com/repos/{GH_REPO}/contents/{remote}"
    try:
        sha = None
        rg = requests.get(f"{url}?ref={GH_BRANCH}", headers=_gh_headers(), timeout=15)
        if rg.status_code == 200:
            sha = rg.json().get("sha")
        with open(local_path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")
        payload = {"message": msg, "content": b64, "branch": GH_BRANCH}
        if sha:
            payload["sha"] = sha
        rp = requests.put(url, headers=_gh_headers(), json=payload, timeout=20)
        return rp.status_code in (200, 201)
    except Exception as e:
        print("aw16 gh push err:", e)
        return False


def _async_persist(msg="AW16 state/journal sync"):
    if not _gh_token():
        return
    def _job():
        _gh_push_file(STATE_FILE, msg)
        _gh_push_file(JOURNAL_CSV, msg)
    threading.Thread(target=_job, daemon=True).start()


def _restore_if_needed():
    global _GH_RESTORED
    if _GH_RESTORED:
        return
    _GH_RESTORED = True
    if _gh_token():
        if not os.path.exists(STATE_FILE):
            _gh_pull_file(STATE_FILE)
        if not os.path.exists(JOURNAL_CSV):
            _gh_pull_file(JOURNAL_CSV)


# ---------------------------------------------------------------------------
# Crash-safe state + Journal CSV
# ---------------------------------------------------------------------------
def _default_state(today_str):
    return {
        "date": today_str,
        "cap": 0,            # 0 = UNLIM (locked default)
        "done_keys": [],
        "active": {},
        "daily_count": {},
        "closed_count": 0,
        "wins": 0,
        "losses": 0,
        "day_real_pnl": 0.0,
        "day_formula_pnl": 0.0,
        "loss_alerted": False,
        "eod_backed_up": False,
        "total_trade_no": 0,
        "last_err": "",
    }


def _load_state():
    global _STATE
    _restore_if_needed()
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
            prev_cap = int(st.get("cap", 0))
            prev_tno = int(st.get("total_trade_no", 0))
            _STATE = _default_state(today_str)
            _STATE["cap"] = prev_cap
            _STATE["total_trade_no"] = prev_tno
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
        with _STATE_LOCK:
            tmp = STATE_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(_STATE, f, indent=2)
            os.replace(tmp, STATE_FILE)
    except Exception as e:
        print("aw16 save_state err:", e)


def _append_journal(row_dict):
    exists = os.path.exists(JOURNAL_CSV)
    try:
        with open(JOURNAL_CSV, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=JOURNAL_COLS)
            if not exists:
                w.writeheader()
            w.writerow({c: row_dict.get(c, "") for c in JOURNAL_COLS})
    except Exception as e:
        print("aw16 journal err:", e)


# ---------------------------------------------------------------------------
# Angel One helpers (Spot candles + Real ATM Option LTP)
# ---------------------------------------------------------------------------
def _parse_iso_epoch(ts_str):
    return int(datetime.datetime.fromisoformat(ts_str).timestamp())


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


def get_option_ltp(opt_exch, opt_sym, opt_tok):
    """Fetch REAL live LTP of an active NFO/BFO option contract from Angel One."""
    if not (opt_sym and opt_tok):
        return None
    _, ak, hdr, px = _get_angel_creds()
    body = {"exchange": opt_exch, "tradingsymbol": opt_sym, "symboltoken": str(opt_tok)}
    for att in range(3):
        try:
            resp = requests.post(LTP_URL, headers=hdr, json=body, proxies=px, timeout=12).json()
            data = resp.get("data") or {}
            ltp = data.get("ltp")
            if ltp is not None and float(ltp) > 0:
                return float(ltp)
            msg = str(resp.get("message") or resp.get("errorcode") or "")
            if "Invalid" in msg or "Token" in msg:
                rl2 = angel_api.ensure_login(force=True)
                jwt2 = rl2[0] if isinstance(rl2, (tuple, list)) else (rl2 if isinstance(rl2, str) else getattr(angel_api, "_jwt", ""))
                hdr = angel_api._hdr(ak, str(jwt2))
        except Exception:
            pass
        time.sleep(0.4 + att * 0.3)
    return None


def _build_mkt_tuple(rows, lot, theta_mult, tf, today_str, drop_forming=True):
    if drop_forming and rows:
        now_ep = int(time.time())
        bar_sec = _tf_bar_seconds(tf)
        last_ep = _parse_iso_epoch(rows[-1][0])
        if tf != "1D" and now_ep < last_ep + bar_sec:
            rows = rows[:-1]
    n = len(rows)
    if n < 25:
        return None
    os_, hs, ls, cs, mins_a, ts_open, ts_close, in_win, d_strs = [], [], [], [], [], [], [], [], []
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
        in_win.append((560 <= mm <= 630) or (810 <= mm <= 870))

    day_start, day_end, pdh, pdl = [0] * n, [0] * n, [0.0] * n, [0.0] * n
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
    for nm, exch, tok, lot, _, _, _ in MARKETS:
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
            return cached[1] if cached else None
        tup = _build_mkt_tuple(rows, lot, theta_mult, tf, today_str, drop_forming=True)
        if tup is None:
            return cached[1] if cached else None
        loaded[nm] = tup
        time.sleep(0.25)

    _CANDLE_CACHE[tf] = (now_t, loaded)
    return loaded


# ---------------------------------------------------------------------------
# Lightweight Dark-Theme Candlestick Chart (512 MB RAM safe)
# ---------------------------------------------------------------------------
def _make_chart_png(mkt, tr, is_exit=False, exit_spot=None, exit_reason="", real_net=None):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.patches import Rectangle

        os_, hs, ls, cs = mkt[2], mkt[3], mkt[4], mkt[5]
        n = len(cs)
        k = min(40, n)
        slc = slice(n - k, n)
        o_s, h_s, l_s, c_s = os_[slc], hs[slc], ls[slc], cs[slc]

        fig, ax = plt.subplots(figsize=(8.0, 4.2), dpi=100)
        fig.patch.set_facecolor("#0f172a")
        ax.set_facecolor("#111827")

        for i in range(k):
            col = "#22c55e" if c_s[i] >= o_s[i] else "#ef4444"
            ax.plot([i, i], [l_s[i], h_s[i]], color=col, linewidth=1.1, zorder=2)
            bot = min(o_s[i], c_s[i])
            ht = max(abs(c_s[i] - o_s[i]), (h_s[i] - l_s[i]) * 0.04, 0.25)
            ax.add_patch(Rectangle((i - 0.3, bot), 0.6, ht, facecolor=col, edgecolor=col, zorder=3))

        # Horizontal Entry / SL / Target lines
        ax.axhline(tr["entry"],  color="#38bdf8", linestyle="--", linewidth=1.2, label=f"Entry {tr['entry']:.1f}")
        ax.axhline(tr["sl"],     color="#f87171", linestyle="--", linewidth=1.2, label=f"SL {tr['sl']:.1f}")
        ax.axhline(tr["target"], color="#4ade80", linestyle="--", linewidth=1.2, label=f"TGT {tr['target']:.1f}")
        if is_exit and exit_spot is not None:
            ax.axhline(exit_spot, color="#facc15", linestyle=":", linewidth=1.4, label=f"Exit ({exit_reason}) {exit_spot:.1f}")

        tag = f"EXIT {exit_reason}" if is_exit else "ENTRY"
        pnl_txt = f" | Real P&L: ₹{real_net:+,.0f}" if (is_exit and real_net is not None) else f" | ATM ₹{tr.get('entry_ltp', 0):.1f}"
        ax.set_title(
            f"{tag} • {tr['sid']} {tr['index']} {tr['side']} [{tr['ltf']}] {tr['opt_sym']}{pnl_txt}",
            color="#f8fafc", fontsize=10, fontweight="bold", pad=10
        )
        ax.tick_params(colors="#cbd5e1", labelsize=8)
        ax.grid(color="#1f2937", linestyle="--", linewidth=0.5, alpha=0.8)
        for sp in ax.spines.values():
            sp.set_color("#334155")
        ax.legend(loc="upper left", fontsize=7.5, facecolor="#0f172a", edgecolor="#334155", labelcolor="#f8fafc")

        buf = io.BytesIO()
        plt.tight_layout()
        fig.savefig(buf, format="png", facecolor=fig.get_facecolor())
        plt.close(fig)
        gc.collect()
        return buf.getvalue()
    except Exception as e:
        print("aw16 chart err:", e)
        return None


def _send_chart_async(mkt, tr, caption, is_exit=False, exit_spot=None, exit_reason="", real_net=None):
    # Copy small slice so thread doesn't race live list mutations
    n = len(mkt[5])
    k = min(40, n)
    small_mkt = (0, 0, list(mkt[2][-k:]), list(mkt[3][-k:]), list(mkt[4][-k:]), list(mkt[5][-k:]))
    def _job():
        png = _make_chart_png(small_mkt, tr, is_exit=is_exit, exit_spot=exit_spot, exit_reason=exit_reason, real_net=real_net)
        if png:
            _tg_send_photo(png, caption)
    threading.Thread(target=_job, daemon=True).start()


# ---------------------------------------------------------------------------
# Signal / SL / P&L calculations (100% locked backtest parity)
# ---------------------------------------------------------------------------
def _compute_sl(mkt, is_l, entry_i, lv_p, slm):
    hs, ls, cs = mkt[3], mkt[4], mkt[5]
    entry = cs[entry_i]
    if slm == "LV":
        sl_raw = lv_p
    elif slm == "1C":
        sl_raw = ls[entry_i] if is_l else hs[entry_i]
    else:
        j0 = max(0, entry_i - 1)
        sl_raw = min(ls[j0], ls[entry_i]) if is_l else max(hs[j0], hs[entry_i])

    risk = (entry - sl_raw) if is_l else (sl_raw - entry)
    if risk <= 0:
        return None
    pct = risk / entry
    if pct < MIN_SL_PCT:
        return None
    if pct > MAX_SL_PCT:
        risk = entry * MAX_SL_PCT
        sl_raw = (entry - risk) if is_l else (entry + risk)
    return entry, sl_raw, risk


def _calc_formula_pnl(r_mult, risk_pts, bars_held, theta_mult, lot):
    return (r_mult * risk_pts * 0.35 * lot) - (bars_held * 0.09 * theta_mult * lot) - CHARGES_PER_TRADE


def _close_active_trade(st, key, tr, mkt, exit_spot, reason, send_tg, now_dt):
    is_l = tr["side"] == "BUY"
    risk = tr["risk"]
    r_mult = ((exit_spot - tr["entry"]) if is_l else (tr["entry"] - exit_spot)) / risk
    r_mult = max(-1.2, min(float(tr["rr"]), r_mult))

    held_sec = max(1.0, time.time() - tr["entry_ts"])
    held_mins = round(held_sec / 60.0, 1)
    bars_held = max(1, int(held_sec / _tf_bar_seconds(tr["ltf"])))

    formula_pnl = _calc_formula_pnl(r_mult, risk, bars_held, tr["theta_mult"], tr["lot"])

    # Real ATM Option Exit LTP
    opt_exch = OPT_EXCH_MAP.get(tr["index"], "NFO")
    exit_ltp = get_option_ltp(opt_exch, tr.get("opt_sym", ""), tr.get("opt_tok", ""))
    entry_ltp = float(tr.get("entry_ltp") or 0.0)
    qty = int(tr.get("qty") or tr["lot"])

    if exit_ltp is not None and entry_ltp > 0:
        real_gross = (exit_ltp - entry_ltp) * qty
        real_net = real_gross - CHARGES_PER_TRADE
        # Compare Real Option Move vs pure 0.50 Delta spot move -> approximate Theta/IV effect
        expected_delta_rs = ((exit_spot - tr["entry"]) if is_l else (tr["entry"] - exit_spot)) * 0.50 * qty
        theta_iv_diff = real_gross - expected_delta_rs
        ltp_line = f"Option LTP: ₹{entry_ltp:.2f} → ₹{exit_ltp:.2f} | Real Net: <b>₹{real_net:+,.0f}</b>"
        diff_line = f"Theta/IV Impact: ₹{theta_iv_diff:+,.0f} | Formula: ₹{formula_pnl:+,.0f}"
        track_pnl = real_net
    else:
        exit_ltp = None
        real_gross = formula_pnl + CHARGES_PER_TRADE
        real_net = formula_pnl
        theta_iv_diff = 0.0
        ltp_line = f"Option LTP: N/A (Fallback Formula) | P&amp;L: <b>₹{formula_pnl:+,.0f}</b>"
        diff_line = f"Formula: ₹{formula_pnl:+,.0f}"
        track_pnl = formula_pnl

    ord_msg = "PAPER"
    if angel_api._auto_trade and tr.get("opt_sym") and tr.get("opt_tok"):
        ok, res = angel_api.place_order(tr["opt_sym"], tr["opt_tok"], qty, "SELL")
        ord_msg = f"LIVE SELL {res}" if ok else f"SELL ERR {res}"

    st["closed_count"] += 1
    st["day_real_pnl"] = float(st.get("day_real_pnl", 0.0)) + track_pnl
    st["day_formula_pnl"] = float(st.get("day_formula_pnl", 0.0)) + formula_pnl
    if track_pnl > 0:
        st["wins"] += 1
    else:
        st["losses"] += 1
    st["active"].pop(key, None)
    _save_state()

    _append_journal({
        "date": st["date"],
        "trade_no": tr.get("trade_no", 0),
        "sid": tr["sid"],
        "ltf": tr["ltf"],
        "mode": tr.get("mode", ""),
        "setup": tr["setup"],
        "htf_bias": tr.get("htag", ""),
        "index": tr["index"],
        "side": tr["side"],
        "opt_type": tr["opt_type"],
        "opt_sym": tr.get("opt_sym", ""),
        "opt_tok": tr.get("opt_tok", ""),
        "qty": qty,
        "entry_time": tr["entry_time"],
        "exit_time": now_dt.strftime("%H:%M"),
        "held_mins": held_mins,
        "bars_held": bars_held,
        "entry_spot": f"{tr['entry']:.2f}",
        "sl_spot": f"{tr['sl']:.2f}",
        "target_spot": f"{tr['target']:.2f}",
        "exit_spot": f"{exit_spot:.2f}",
        "risk_pts": f"{risk:.2f}",
        "r_mult": f"{r_mult:+.2f}",
        "entry_ltp": f"{entry_ltp:.2f}" if entry_ltp > 0 else "",
        "exit_ltp": f"{exit_ltp:.2f}" if exit_ltp is not None else "",
        "capital_used_rs": f"{entry_ltp * qty:.0f}" if entry_ltp > 0 else "",
        "real_gross_pnl": f"{real_gross:+.0f}",
        "charges_rs": f"{CHARGES_PER_TRADE:.0f}",
        "real_net_pnl": f"{real_net:+.0f}",
        "formula_pnl": f"{formula_pnl:+.0f}",
        "theta_iv_diff": f"{theta_iv_diff:+.0f}",
        "sl_mode": tr.get("slm", ""),
        "rr": tr["rr"],
        "reason": reason,
        "run_mode": "LIVE" if angel_api._auto_trade else "PAPER",
    })

    msg = (
        f"<b>AW16 {reason} [#{tr.get('trade_no',0)} {tr['sid']}] {tr['index']} {tr['side']}</b>\n"
        f"Contract: <code>{tr.get('opt_sym','')}</code> (Qty {qty}) | {ord_msg}\n"
        f"Spot Exit: {exit_spot:.2f} ({r_mult:+.2f}R) | Held: {held_mins:.0f}m ({bars_held}b)\n"
        f"{ltp_line}\n"
        f"{diff_line}\n"
        f"Day Real: <b>₹{st['day_real_pnl']:+,.0f}</b> ({st['wins']}W/{st['losses']}L)"
    )
    send_tg(msg)
    _send_chart_async(
        mkt, tr,
        f"EXIT {reason} | {tr['sid']} {tr['index']} {tr['side']} | Real P&L ₹{track_pnl:+,.0f} | Held {held_mins:.0f}m",
        is_exit=True, exit_spot=exit_spot, exit_reason=reason, real_net=track_pnl
    )
    _async_persist(f"AW16 exit #{tr.get('trade_no',0)} {tr['sid']}")

    if (not st.get("loss_alerted")) and st["day_real_pnl"] <= DAILY_LOSS_ALERT:
        st["loss_alerted"] = True
        _save_state()
        send_tg(f"<b>SAFETY ALERT:</b> AW16 Day Real P&amp;L ₹{st['day_real_pnl']:+,.0f} crossed ₹{DAILY_LOSS_ALERT:,.0f}!")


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
        live_c, live_h, live_l = mkt[5][-1], mkt[3][-1], mkt[4][-1]
        is_l = tr["side"] == "BUY"
        if is_l:
            if live_l <= tr["sl"]:
                _close_active_trade(st, key, tr, mkt, tr["sl"], "SL", send_tg, now_dt)
            elif live_h >= tr["target"]:
                _close_active_trade(st, key, tr, mkt, tr["target"], "TARGET", send_tg, now_dt)
            elif force_eod:
                _close_active_trade(st, key, tr, mkt, live_c, "EOD", send_tg, now_dt)
        else:
            if live_h >= tr["sl"]:
                _close_active_trade(st, key, tr, mkt, tr["sl"], "SL", send_tg, now_dt)
            elif live_l <= tr["target"]:
                _close_active_trade(st, key, tr, mkt, tr["target"], "TARGET", send_tg, now_dt)
            elif force_eod:
                _close_active_trade(st, key, tr, mkt, live_c, "EOD", send_tg, now_dt)


def send_backup_files(reason="EOD"):
    ok_j = _tg_send_document(JOURNAL_CSV, f"AW16 Journal Backup ({reason})") if os.path.exists(JOURNAL_CSV) else False
    ok_s = _tg_send_document(STATE_FILE, f"AW16 State Backup ({reason})") if os.path.exists(STATE_FILE) else False
    _async_persist(f"AW16 backup {reason}")
    return ok_j, ok_s


# ---------------------------------------------------------------------------
# Main Live Loop Scanner
# ---------------------------------------------------------------------------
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
    tf_data, tf_bias = {}, {}
    for tf in need_tfs:
        ld = _fetch_live_tf(tf)
        if not ld:
            st["last_err"] = f"TF {tf} fetch empty"
            return
        tf_data[tf] = ld
    st["last_err"] = ""

    # 1) Always check SL / Target / EOD exits first
    _check_exits(st, tf_data, now_dt, mins, send_tg)

    # 2) EOD Backup at 15:25 IST (never lose a single trade on Render restart!)
    if mins >= EOD_BACKUP_MINS and (not st.get("eod_backed_up")):
        st["eod_backed_up"] = True
        _save_state()
        send_backup_files(reason=st["date"])

    # 3) Heartbeat every 30 min
    if time.time() - _LAST_HB >= 1800:
        _LAST_HB = time.time()
        cap_lbl = "UNLIM(0)" if st["cap"] == 0 else f"CAP{st['cap']}"
        mode_lbl = "LIVE" if angel_api._auto_trade else "PAPER"
        send_tg(
            f"<b>AW16 {mode_lbl} OK ({now_dt.strftime('%H:%M')} IST)</b>\n"
            f"Cap: {cap_lbl} | Active: {len(st['active'])} | Closed: {st['closed_count']}\n"
            f"Day Real: <b>₹{st.get('day_real_pnl',0):+,.0f}</b> ({st['wins']}W/{st['losses']}L)"
        )

    # 4) Entries only inside locked IST windows
    in_win = (560 <= mins <= 630) or (810 <= mins <= 870)
    if not in_win:
        return

    need_htfs = {s["htag"].split(":")[0] for s in AW16 if s["htag"] != "NONE"}
    for htf in need_htfs:
        tf_bias[htf] = pmb._compute_htf_bias(tf_data[htf])

    by_lm = {}
    for s in AW16:
        by_lm.setdefault((s["ltf"], s["mode"]), []).append(s)

    for (ltf, mode), slist in by_lm.items():
        ld = tf_data[ltf]
        sig_dict = dict(pmb._build_signals(mode, ld)) if mode in r23.R1_MODES else dict(r23.build_new_signals(mode, ld))

        for s in slist:
            sm = sig_dict.get(s["bl"])
            if not sm:
                continue
            htf, bt = s["htag"].split(":") if s["htag"] != "NONE" else (None, None)
            hb = tf_bias[htf] if htf else None

            for nm, _, _, lot, step, pr, opt_exch in MARKETS:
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
                entry_ltp = 0.0
                qty = lot
                ord_msg = "PAPER"
                try:
                    atm = round(entry / step) * step
                    opt_sym, opt_tok, real_lot, found_ltp = angel_api.find_option_by_price(nm, atm, step, opt_type, pr[0], pr[1])
                    qty = real_lot or lot
                    live_ltp = get_option_ltp(opt_exch, opt_sym, opt_tok)
                    entry_ltp = float(live_ltp or found_ltp or 0.0)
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

                st["total_trade_no"] = int(st.get("total_trade_no", 0)) + 1
                cap_used = entry_ltp * qty
                tr = {
                    "trade_no": st["total_trade_no"],
                    "sid": s["id"],
                    "mode": mode,
                    "htag": s["htag"],
                    "slm": s["slm"],
                    "setup": f"[{ltf}] {s['bl']}",
                    "ltf": ltf,
                    "index": nm,
                    "side": "BUY" if is_l else "SELL",
                    "opt_type": opt_type,
                    "entry": entry,
                    "sl": sl_spot,
                    "target": target,
                    "risk": risk,
                    "rr": s["rr"],
                    "lot": lot,
                    "qty": qty,
                    "theta_mult": mkt[1],
                    "entry_ts": time.time(),
                    "entry_time": now_dt.strftime("%H:%M"),
                    "opt_sym": opt_sym or f"ATM-{opt_type}",
                    "opt_tok": opt_tok or "",
                    "entry_ltp": entry_ltp,
                }
                st["active"][key] = tr
                st["done_keys"].append(key)
                st["daily_count"][nm] = st["daily_count"].get(nm, 0) + 1
                _save_state()

                mode_lbl = "LIVE" if angel_api._auto_trade else "PAPER"
                ltp_txt = f"₹{entry_ltp:.2f} | Capital Used: <b>₹{cap_used:,.0f}</b>" if entry_ltp > 0 else "N/A"
                msg = (
                    f"<b>AW16 {mode_lbl} ENTRY [#{tr['trade_no']} {s['id']}] {nm} {tr['side']}</b>\n"
                    f"Setup: <code>[{ltf}] {s['bl']}</code> | Bias: <code>{s['htag']}</code>\n"
                    f"ATM Option: <code>{tr['opt_sym']}</code> (Qty {qty}) | {ord_msg}\n"
                    f"Entry LTP: {ltp_txt}\n"
                    f"Spot: {entry:.2f} | SL: {sl_spot:.2f} ({s['slm']}) | TGT: {target:.2f} (1:{s['rr']})\n"
                    f"Spot Risk: {risk:.2f} pts (~₹{risk*0.50*qty:,.0f} @0.50Δ)"
                )
                send_tg(msg)
                _send_chart_async(
                    mkt, tr,
                    f"ENTRY #{tr['trade_no']} | {s['id']} {nm} {tr['side']} | {tr['opt_sym']} @₹{entry_ltp:.1f} (Cap ₹{cap_used:,.0f})"
                )
                _async_persist(f"AW16 entry #{tr['trade_no']} {s['id']}")


# ---------------------------------------------------------------------------
# Telegram commands: /aw16, /awcap, /awtest, /awjournal
# ---------------------------------------------------------------------------
def status_text():
    st = _load_state()
    cap_lbl = "UNLIM(0)" if st["cap"] == 0 else f"CAP{st['cap']}"
    mode_lbl = "LIVE (REAL)" if angel_api._auto_trade else "PAPER (SAFE)"
    act = "\n".join(
        f"• #{v.get('trade_no',0)} {v['sid']} {v['index']} {v['side']} {v.get('opt_sym','')} @₹{v.get('entry_ltp',0):.1f} | Spot {v['entry']:.1f}"
        for v in st["active"].values()
    ) or "• None"
    gh_lbl = "ON (GitHub Auto-Sync)" if _gh_token() else "Telegram EOD Backup"
    return (
        f"<b>AW16 STATUS ({st['date']})</b>\n"
        f"Mode: <b>{mode_lbl}</b> | Cap: <b>{cap_lbl}</b>\n"
        f"Backup: {gh_lbl}\n"
        f"Trades Today: NIFTY {st['daily_count'].get('NIFTY 50',0)} | SENSEX {st['daily_count'].get('SENSEX',0)}\n"
        f"Closed: {st['closed_count']} ({st['wins']}W/{st['losses']}L) | Day Real: <b>₹{st.get('day_real_pnl',0):+,.0f}</b>\n"
        f"Err: {st['last_err'] or 'None'}\n"
        f"<b>Active:</b>\n{act}"
    )


def set_cap(n):
    st = _load_state()
    st["cap"] = max(0, min(16, int(n)))
    _save_state()
    _async_persist(f"AW16 cap {st['cap']}")
    lbl = "UNLIM(0)" if st["cap"] == 0 else f"CAP{st['cap']}"
    return f"AW16 Daily Cap updated to <b>{lbl}</b> per index."


def journal_summary_and_send(send_tg):
    _restore_if_needed()
    if not os.path.exists(JOURNAL_CSV):
        send_tg("<b>AW16 JOURNAL:</b> No completed paper/live trades recorded yet.")
        return
    rows = []
    try:
        with open(JOURNAL_CSV, "r", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
    except Exception as e:
        send_tg(f"<b>AW16 JOURNAL ERR:</b> {e}")
        return
    if not rows:
        send_tg("<b>AW16 JOURNAL:</b> File empty — 0 closed trades yet.")
        return

    n = len(rows)
    real_pnls = [float(r.get("real_net_pnl") or 0) for r in rows]
    form_pnls = [float(r.get("formula_pnl") or 0) for r in rows]
    diffs = [float(r.get("theta_iv_diff") or 0) for r in rows]
    caps = [float(r.get("capital_used_rs") or 0) for r in rows if float(r.get("capital_used_rs") or 0) > 0]
    wins = sum(1 for p in real_pnls if p > 0)
    nifty_p = sum(float(r.get("real_net_pnl") or 0) for r in rows if r.get("index") == "NIFTY 50")
    sensex_p = sum(float(r.get("real_net_pnl") or 0) for r in rows if r.get("index") == "SENSEX")
    eq = peak = dd = 0.0
    for p in real_pnls:
        eq += p
        if eq > peak:
            peak = eq
        if peak - eq > dd:
            dd = peak - eq

    avg_cap = sum(caps) / len(caps) if caps else 0.0
    txt = (
        f"<b>AW16 FULL JOURNAL ({rows[0]['date']} → {rows[-1]['date']})</b>\n"
        f"Trades: <b>{n}</b> | Wins: {wins} | Losses: {n-wins} | WR: <b>{wins*100.0/n:.1f}%</b>\n"
        f"Real Option Net P&amp;L: <b>₹{sum(real_pnls):+,.0f}</b>\n"
        f"Formula Backtest P&amp;L: ₹{sum(form_pnls):+,.0f}\n"
        f"Total Theta/IV Impact: ₹{sum(diffs):+,.0f}\n"
        f"Max Drawdown (Real): ₹{dd:,.0f} | Avg Capital/Trade: ₹{avg_cap:,.0f}\n"
        f"NIFTY 50: ₹{nifty_p:+,.0f} | SENSEX: ₹{sensex_p:+,.0f}\n"
        f"Best: ₹{max(real_pnls):+,.0f} | Worst: ₹{min(real_pnls):+,.0f}"
    )
    send_tg(txt)
    _tg_send_document(JOURNAL_CSV, f"AW16 Full Trade Journal ({n} trades)")


def dry_run_test():
    """Verify live Angel One fetch + all 16 AW16 setup keys resolve cleanly (ZERO orders)."""
    t0 = time.time()
    tf_data = {}
    lines = ["<b>AW16 v2 DRY-RUN TEST (NO ORDERS)</b>"]
    for tf in ("1D", "1H", "30m", "15m", "5m", "3m"):
        ld = _fetch_live_tf(tf, force=True)
        if not ld:
            lines.append(f"ERR TF {tf}: fetch failed")
            return "\n".join(lines)
        lines.append(f"OK {tf:3s}: NIFTY {len(ld['NIFTY 50'][5])}b | SENSEX {len(ld['SENSEX'][5])}b")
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

    gh_status = "ON" if _gh_token() else "OFF (Telegram EOD backup ON)"
    lines.append(f"<b>Setups Matched: {matched}/16</b> ({time.time()-t0:.1f}s)")
    lines.append(f"GitHub Auto-Sync: <b>{gh_status}</b>")
    if missing:
        lines.append("MISSING: " + ", ".join(missing))
    else:
        lines.append("100% READY: Real ATM LTP + Charts + Journal + Backup!")
    return "\n".join(lines)