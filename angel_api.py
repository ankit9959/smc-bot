import os, time, hmac, hashlib, struct, base64, requests
from datetime import datetime, timezone, timedelta

IST = timezone(timedelta(hours=5, minutes=30))
BASE = "https://apiconnect.angelone.in"
LOGIN_URL = f"{BASE}/rest/auth/angelbroking/user/v1/loginByPassword"
RMS_URL = f"{BASE}/rest/secure/angelbroking/user/v1/getRMS"
LTP_URL = f"{BASE}/order-service/rest/secure/angelbroking/order/v1/getLtpData"
ORD_URL = f"{BASE}/rest/secure/angelbroking/order/v1/placeOrder"
SCRIP_URL = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"

_sess = {"jwt": None, "date": None}
_auto_trade = os.environ.get("ANGEL_AUTO_TRADE", "0") == "1"
_scrip = {"date": None, "rows": []}

def _totp(sec):
    s = sec.replace(" ", "").upper()
    s += "=" * ((8 - len(s) % 8) % 8)
    k = base64.b32decode(s)
    m = struct.pack(">Q", int(time.time() // 30))
    h = hmac.new(k, m, hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return f"{(struct.unpack('>I', h[o:o+4])[0] & 0x7FFFFFFF) % 1000000:06d}"

def _cfg():
    px = os.environ.get("STATIC_PROXY_URL", "").strip()
    return (
        os.environ.get("ANGEL_API_KEY", "").strip(),
        os.environ.get("ANGEL_CLIENT_CODE", "").strip(),
        os.environ.get("ANGEL_PIN", "").strip(),
        os.environ.get("ANGEL_TOTP_SECRET", "").strip(),
        {"http": px, "https": px} if px else None,
    )

def _hdr(ak, jwt=None):
    h = {
        "Content-Type": "application/json", "Accept": "application/json",
        "X-UserType": "USER", "X-SourceID": "WEB",
        "X-ClientLocalIP": "127.0.0.1", "X-ClientPublicIP": "185.155.223.42",
        "X-MACAddress": "00:00:00:00:00:00", "X-PrivateKey": ak,
    }
    if jwt: h["Authorization"] = f"Bearer {jwt}"
    return h

def ensure_login(force=False):
    ak, cc, pin, totp_sec, px = _cfg()
    if not all([ak, cc, pin, totp_sec, px]): return None, "Env vars missing"
    today = datetime.now(IST).date()
    if not force and _sess["jwt"] and _sess["date"] == today:
        return _sess["jwt"], None
    try:
        r = requests.post(LOGIN_URL, headers=_hdr(ak), json={"clientcode": cc, "password": pin, "totp": _totp(totp_sec), "state": "live"}, proxies=px, timeout=15).json()
        if not r.get("status"): return None, r.get("message", str(r))
        _sess["jwt"], _sess["date"] = r["data"]["jwtToken"], today
        return _sess["jwt"], None
    except Exception as e:
        return None, str(e)

def get_balance():
    ak, _, _, _, px = _cfg()
    jwt, err = ensure_login()
    if not jwt: return None
    try:
        r = requests.get(RMS_URL, headers=_hdr(ak, jwt), proxies=px, timeout=15).json()
        if not r.get("status"):
            jwt, _ = ensure_login(force=True)
            if not jwt: return None
            r = requests.get(RMS_URL, headers=_hdr(ak, jwt), proxies=px, timeout=15).json()
        d = r.get("data", {})
        return max(float(d.get("availablecash") or 0), float(d.get("net") or 0) - float(d.get("collateral") or 0))
    except Exception: return None

def test_angel_login():
    _, err = ensure_login(force=True)
    if err: return f"Angel Err: {err}"
    bal = get_balance()
    mode = "AUTO-ORDER ON" if _auto_trade else "PAPER MODE"
    return f"Angel One: CONNECTED ({mode})\nReal Balance: ₹{bal:,.2f}" if bal is not None else "Angel One: CONNECTED"

def _load_scrips():
    today = datetime.now(IST).date()
    if _scrip["date"] == today and _scrip["rows"]: return _scrip["rows"]
    raw = requests.get(SCRIP_URL, timeout=25).json()
    _scrip["rows"] = [x for x in raw if x.get("exch_seg") in ("NFO", "BFO") and x.get("instrumenttype") == "OPTIDX" and x.get("name") in ("NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX")]
    _scrip["date"] = today
    return _scrip["rows"]

def find_option(idx_name, strike, opt_type):
    nm = "NIFTY" if "NIFTY 50" in idx_name else idx_name
    today = datetime.now(IST).date()
    cands = []
    for x in _load_scrips():
        if x.get("name") != nm or not x.get("symbol", "").endswith(opt_type): continue
        try:
            if round(float(x["strike"]) / 100) != strike: continue
            exp = datetime.strptime(x["expiry"], "%d%b%Y").date()
            if exp >= today: cands.append((exp, x["symbol"], x["token"], int(x["lotsize"])))
        except Exception: continue
    if not cands: return None, None, None
    cands.sort(key=lambda z: z[0])
    _, sym, tok, lot = cands[0]
    return sym, tok, lot

def get_ltp(sym, tok):
    ak, _, _, _, px = _cfg()
    jwt, _ = ensure_login()
    if not jwt: return None
    try:
        r = requests.post(LTP_URL, headers=_hdr(ak, jwt), json={"exchange": ("BFO" if sym.startswith("SENSEX") else "NFO"), "tradingsymbol": sym, "symboltoken": str(tok)}, proxies=px, timeout=10).json()
        return float(r["data"]["ltp"]) if r.get("status") else None
    except Exception: return None

def place_order(sym, tok, qty, side):
    if not _auto_trade:
        return False, "PAPER MODE (ANGEL_AUTO_TRADE=0)"
    ak, _, _, _, px = _cfg()
    jwt, err = ensure_login()
    if not jwt: return False, f"Login fail: {err}"
    ltp = get_ltp(sym, tok)
    if not ltp: return False, "LTP fetch failed"
    px_lim = round((ltp * 1.03 if side == "BUY" else max(0.05, ltp * 0.97)) * 20) / 20
    payload = {
        "variety": "NORMAL", "tradingsymbol": sym, "symboltoken": str(tok),
        "transactiontype": side, "exchange": ("BFO" if sym.startswith("SENSEX") else "NFO"), "ordertype": "LIMIT",
        "producttype": "CARRYFORWARD", "duration": "DAY", "price": f"{px_lim:.2f}",
        "squareoff": "0", "stoploss": "0", "quantity": str(qty),
    }
    try:
        r = requests.post(ORD_URL, headers=_hdr(ak, jwt), json=payload, proxies=px, timeout=15).json()
        if r.get("status"):
                oid = r["data"]["orderid"]
                import time as _t; _t.sleep(1.5)
                try:
                    ob = requests.get(f"{BASE}/rest/secure/angelbroking/order/v1/getOrderBook", headers=_hdr(ak, jwt), proxies=px, timeout=10).json()
                    for o in (ob.get("data") or []):
                        if str(o.get("orderid")) == str(oid):
                            st = (o.get("status") or "").lower()
                            if st in ("rejected", "cancelled"):
                                return False, f"Rejected: {o.get('text', st)}"
                            break
                except Exception: pass
                return True, oid
        return False, r.get("message", str(r))
    except Exception as e:
        return False, str(e)

def find_option_by_price(idx_name, atm, step, opt_type, min_p, max_p):
    nm = "NIFTY" if "NIFTY 50" in idx_name else idx_name
    today = datetime.now(IST).date()
    rows = _load_scrips()
    exps = sorted({datetime.strptime(x["expiry"], "%d%b%Y").date() for x in rows if x.get("name") == nm})
    exps = [e for e in exps if e >= today]
    if not exps: return None, None, None, None
    exp_str = exps[0].strftime("%d%b%Y").upper()
    by_str = {}
    for x in rows:
        if x.get("name") == nm and x.get("expiry", "").upper() == exp_str and x.get("symbol", "").endswith(opt_type):
            try: by_str[round(float(x["strike"]) / 100)] = (x["symbol"], x["token"], int(x["lotsize"]))
            except Exception: pass

    mid = (min_p + max_p) / 2.0
    cands = []
    for k in range(-5, 45):
        st = atm + k * step if opt_type == "CE" else atm - k * step
        if st in by_str:
            sym, tok, lot = by_str[st]
            cands.append((st, sym, str(tok), lot))

    ak, _, _, _, px = _cfg()
    jwt, _ = ensure_login()
    if jwt and cands:
        try:
            time.sleep(1.05)
            q = requests.post(f"{BASE}/rest/secure/angelbroking/market/v1/quote/", headers=_hdr(ak, jwt), json={"mode": "FULL", "exchangeTokens": {("BFO" if nm == "SENSEX" else "NFO"): [c[2] for c in cands]}}, proxies=px, timeout=12).json()
            qmap = {str(d.get("symbolToken")): (float(d.get("ltp") or 0), float(d.get("tradeVolume") or 0)) for d in ((q.get("data") or {}).get("fetched") or [])}
            if qmap:
                in_rng = []
                for st, sym, tok, lot in cands:
                    ltp, vol = qmap.get(tok, (0.0, 0.0))
                    if min_p <= ltp <= max_p and vol >= 50000:
                        in_rng.append((vol, -abs(ltp - mid), sym, tok, lot, ltp))
                if in_rng:
                    in_rng.sort(reverse=True)
                    _, _, sym, tok, lot, ltp = in_rng[0]
                    return sym, tok, lot, ltp
                return None, None, None, None
        except Exception: pass
    return None, None, None, None

    for k in range(-5, 11):
        st = atm + k * step if opt_type == "CE" else atm - k * step
        if st not in by_str: continue
        sym, tok, lot = by_str[st]
        ltp = get_ltp(sym, tok)
        if ltp and min_p <= ltp <= max_p: return sym, tok, lot, ltp
    return None, None, None, None

CANDLE_URL = f"{BASE}/rest/secure/angelbroking/historical/v1/getCandleData"
IDX_TOKS = {"BANKNIFTY": "99926009", "FINNIFTY": "99926037", "NIFTY 50": "99926000", "SENSEX": "99919000"}

def get_5m_candles(idx_name):
    tok = IDX_TOKS.get(idx_name)
    if not tok: return None
    ak, _, _, _, px = _cfg()
    jwt, _ = ensure_login()
    if not jwt: return None
    now = datetime.now(IST)
    payload = {
        "exchange": ("BSE" if idx_name == "SENSEX" else "NSE"), "symboltoken": tok, "interval": "FIVE_MINUTE",
        "fromdate": (now - timedelta(days=25)).strftime("%Y-%m-%d 09:15"),
        "todate": now.strftime("%Y-%m-%d %H:%M"),
    }
    for _ in range(3):
        try:
            time.sleep(0.4)
            r = requests.post(CANDLE_URL, headers=_hdr(ak, jwt), json=payload, proxies=px, timeout=12).json()
            rows = r.get("data") or []
            if len(rows) >= 210:
                return [{"t": int(datetime.fromisoformat(x[0]).timestamp()), "h": float(x[2]), "l": float(x[3]), "c": float(x[4])} for x in rows]
        except Exception:
            pass
        time.sleep(0.8)
    return None

def fetch_1y_5m(idx_name):
    tok = IDX_TOKS.get(idx_name)
    if not tok: return []
    ak, _, _, _, px = _cfg()
    jwt, _ = ensure_login()
    if not jwt: return []
    end = datetime(2026, 12, 16, 15, 30, tzinfo=IST)
    all_rows, seen = [], set()
    for k in range(12, 0, -1):
        f_dt = end - timedelta(days=k * 30)
        t_dt = end - timedelta(days=(k - 1) * 30)
        p = {"exchange": "NSE", "symboltoken": tok, "interval": "FIVE_MINUTE", "fromdate": f_dt.strftime("%Y-%m-%d 09:15"), "todate": t_dt.strftime("%Y-%m-%d 15:30")}
        for _ in range(3):
            try:
                r = requests.post(CANDLE_URL, headers=_hdr(ak, jwt), json=p, proxies=px, timeout=15).json()
                data = r.get("data") or []
                if data:
                    for x in data:
                        ts = int(datetime.fromisoformat(x[0]).timestamp())
                        if ts not in seen:
                            seen.add(ts)
                            all_rows.append((datetime.fromtimestamp(ts, IST), float(x[2]), float(x[3]), float(x[4])))
                    break
            except Exception: pass
            time.sleep(1.0)
        time.sleep(0.5)
    all_rows.sort(key=lambda z: z[0])
    out, e9, e21, e200 = [], None, None, None
    for dt, h, l, c in all_rows:
        e9 = c if e9 is None else c * 0.2 + e9 * 0.8
        e21 = c if e21 is None else c * (2/22) + e21 * (20/22)
        e200 = c if e200 is None else c * (2/201) + e200 * (199/201)
        out.append((dt, h, l, c, e9, e21, e200))
    return out

def run_1y_backtest():
    idxs = [("BANKNIFTY", 30, 8250), ("FINNIFTY", 60, 8250), ("NIFTY 50", 65, 8125)]
    lines, evs = ["<b>1-YEAR MONTHLY COMPOUNDING (₹15k Start):</b>"], []
    for name, lot, c1 in idxs:
        rows = fetch_1y_5m(name)
        if len(rows) < 250: continue
        done = set()
        for i in range(200, len(rows) - 1):
            dt, hi, lo, c, e9, e21, e200 = rows[i]
            day, t = dt.date(), dt.strftime("%H:%M")
            if dt.weekday() in (0, 3) or day in done or not (("09:20" <= t < "10:30") or ("13:30" <= t < "15:15")): continue
            p9, p21 = rows[i-1][4], rows[i-1][5]
            sig = "CE" if p9 <= p21 and e9 > e21 and c > e200 else ("PE" if p9 >= p21 and e9 < e21 and c < e200 else None)
            if not sig: continue
            sl = min(x[2] for x in rows[i-4:i+1]) if sig == "CE" else max(x[1] for x in rows[i-4:i+1])
            risk = (c - sl) if sig == "CE" else (sl - c)
            if risk <= 0: continue
            sl_r, res_r, end_j = -1.0, 0.0, i
            for j in range(i + 1, len(rows)):
                if rows[j][0].date() != day: break
                end_j = j
                dtj, hj, lj, cj = rows[j][:4]
                lo_r = ((lj - c) if sig == "CE" else (c - hj)) / risk
                hi_r = ((hj - c) if sig == "CE" else (c - lj)) / risk
                cl_r = ((cj - c) if sig == "CE" else (c - cj)) / risk
                if lo_r <= sl_r: res_r = sl_r; break
                if hi_r >= 1.0: sl_r = max(sl_r, float(int(hi_r) - 1))
                if dtj.strftime("%H:%M") >= "15:20": res_r = cl_r; break
            else:
                cj = rows[end_j][3]
                res_r = ((cj - c) if sig == "CE" else (c - cj)) / risk
            pnl1 = (res_r * risk * 0.35 * lot) - ((end_j - i) * 0.15 * lot)
            done.add(day); evs.append((dt, name, c1, pnl1))

    by_mon = {}
    for dt, name, c1, pnl1 in sorted(evs):
        by_mon.setdefault(dt.strftime("%Y-%m"), []).append((dt, name, c1, pnl1))

    cap, added, wd_tot, tot_1l = 15000.0, 0.0, 0.0, 0.0
    idx_cp = {"BANKNIFTY": 0.0, "FINNIFTY": 0.0, "NIFTY 50": 0.0}
    for ym in sorted(by_mon):
        lots = max(1, int(cap // 16000))
        m_1l, m_cp, m_add = 0.0, 0.0, 0.0
        for dt, name, c1, pnl1 in by_mon[ym]:
            m_1l += (pnl1 - 55.0)
            net = (pnl1 * lots) - (55.0 + 10.0 * (lots - 1))
            cap += net; m_cp += net; idx_cp[name] += net
            if cap < 15000.0:
                top = 15000.0 - cap
                cap += top; added += top; m_add += top
        tot_1l += m_1l
        wd = (m_cp * 0.20) if m_cp > 0 else 0.0
        cap -= wd; wd_tot += wd
        extra = (f" | +Add ₹{m_add:,.0f}" if m_add > 0 else "") + (f" | -20% ₹{wd:,.0f}" if wd > 0 else "")
        lines.append(f"{ym} ({lots}L) | Cp: ₹{m_cp:+,.0f}{extra} | Bal ₹{cap:,.0f}")

    lines.append("\n<b>Comp By Index:</b> " + " | ".join(f"{k}: ₹{v:+,.0f}" for k, v in idx_cp.items()))
    inv = 15000.0 + added
    lines.append(f"\n<b>1-Lot Fixed Total:</b> ₹{tot_1l:+,.0f}")
    lines.append(f"<b>Total Invested:</b> ₹15,000 + ₹{added:,.0f} = ₹{inv:,.0f}")
    lines.append(f"<b>Bank Withdrawn (20%):</b> ₹{wd_tot:,.0f}")
    lines.append(f"<b>Final Trading Bal:</b> ₹{cap:,.0f}")
    lines.append(f"<b>TRUE NET PROFIT (Bank+Bal-Inv): ₹{wd_tot + cap - inv:+,.0f}</b>")
    return "\n".join(lines)

def run_1y_monday():
    idxs = [("BANKNIFTY", 30), ("FINNIFTY", 60), ("NIFTY 50", 65)]
    by_m, tot, tot_t = {}, 0.0, 0
    for name, lot in idxs:
        rows = fetch_1y_5m(name)
        done = set()
        for i in range(200, len(rows) - 1):
            dt, hi, lo, c, e9, e21, e200 = rows[i]
            day, t = dt.date(), dt.strftime("%H:%M")
            if dt.weekday() != 0 or day in done or not (("09:20" <= t < "10:30") or ("13:30" <= t < "15:15")): continue
            p9, p21 = rows[i-1][4], rows[i-1][5]
            sig = "CE" if p9 <= p21 and e9 > e21 and c > e200 else ("PE" if p9 >= p21 and e9 < e21 and c < e200 else None)
            if not sig: continue
            sl = min(x[2] for x in rows[i-4:i+1]) if sig == "CE" else max(x[1] for x in rows[i-4:i+1])
            risk = (c - sl) if sig == "CE" else (sl - c)
            if risk <= 0: continue
            sl_r, res_r, end_j = -1.0, 0.0, i
            for j in range(i + 1, len(rows)):
                if rows[j][0].date() != day: break
                end_j = j
                dtj, hj, lj, cj = rows[j][:4]
                lo_r = ((lj - c) if sig == "CE" else (c - hj)) / risk
                hi_r = ((hj - c) if sig == "CE" else (c - lj)) / risk
                cl_r = ((cj - c) if sig == "CE" else (c - cj)) / risk
                if lo_r <= sl_r: res_r = sl_r; break
                if hi_r >= 1.0: sl_r = max(sl_r, float(int(hi_r) - 1))
                if dtj.strftime("%H:%M") >= "15:20": res_r = cl_r; break
            else:
                cj = rows[end_j][3]
                res_r = ((cj - c) if sig == "CE" else (c - cj)) / risk
            net = (res_r * risk * 0.35 * lot) - ((end_j - i) * 0.15 * lot) - 55.0
            done.add(day); tot += net; tot_t += 1
            ym = dt.strftime("%Y-%m")
            by_m.setdefault(ym, [0, 0.0]); by_m[ym][0] += 1; by_m[ym][1] += net
    lines = ["<b>1-YEAR MONDAY ONLY (1-Lot):</b>"]
    for ym in sorted(by_m):
        lines.append(f"{ym} | {by_m[ym][0]}T | ₹{by_m[ym][1]:+,.0f}")
    lines.append(f"\n<b>MONDAY 1Y TOTAL ({tot_t}T): ₹{tot:+,.0f}</b>")
    return "\n".join(lines)

def run_1y_live():
    import time, traceback
    try:
        return _run_1y_live_inner()
    except Exception as e:
        return f'ERR: {e}'

def _run_1y_live_inner():
    ak, _, _, _, px = _cfg()
    jwt, _ = ensure_login()
    if not jwt:
        return "ERR: Angel login failed."

    TF = "THREE_MINUTE"
    TF_LABEL = "3m"
    THETA_PER_BAR = 0.09
    PART = 10  # 1..10 (Fast 1-2, 3-4, ... 19-20)
    _audit = []
    BATCH = 2  # 1 = 2025 Parts 1-5 (100), 2 = 2025 Parts 6-10 (100)
    B1 = [(2, 38, 36, 4), (2, 37, 36, 4), (2, 39, 36, 4), (2, 35, 36, 3), (2, 36, 36, 4), (2, 33, 36, 3), (2, 38, 36, 3), (2, 37, 36, 3), (2, 36, 36, 3), (2, 34, 36, 3), (2, 28, 38, 3), (2, 35, 38, 3), (2, 32, 36, 3), (2, 35, 36, 4), (2, 33, 38, 3), (2, 33, 36, 4), (2, 32, 38, 3), (1, 50, 36, 4), (2, 34, 38, 3), (2, 28, 39, 3), (3, 30, 36, 3), (3, 29, 36, 3), (3, 30, 37, 3), (3, 30, 36, 4), (3, 29, 36, 4), (3, 29, 37, 3), (3, 28, 36, 3), (3, 28, 37, 3), (4, 25, 37, 3), (3, 24, 36, 3), (4, 26, 37, 3), (3, 30, 37, 4), (4, 23, 37, 3), (3, 31, 37, 3), (3, 24, 37, 3), (3, 27, 37, 3), (3, 28, 36, 4), (4, 22, 37, 3), (3, 29, 37, 4), (4, 20, 35, 4), (5, 20, 37, 3), (5, 21, 37, 3), (5, 20, 35, 3), (5, 20, 34, 3), (5, 20, 36, 3), (6, 18, 37, 3), (5, 18, 37, 4), (5, 20, 37, 4), (5, 19, 37, 3), (6, 16, 37, 3), (5, 18, 35, 4), (5, 19, 37, 4), (6, 16, 34, 4), (5, 20, 39, 3), (5, 20, 33, 3), (6, 17, 37, 3), (5, 20, 38, 3), (6, 19, 33, 3), (6, 16, 34, 3), (5, 18, 34, 4), (7, 15, 34, 4), (8, 14, 34, 3), (8, 14, 34, 4), (8, 14, 33, 3), (8, 14, 33, 4), (7, 15, 34, 3), (8, 14, 39, 3), (7, 15, 39, 3), (7, 15, 39, 4), (7, 15, 36, 4), (8, 13, 34, 4), (8, 14, 38, 3), (8, 14, 35, 3), (7, 15, 33, 4), (7, 16, 39, 3), (7, 15, 38, 3), (8, 14, 30, 4), (7, 15, 35, 4), (8, 14, 36, 3), (7, 15, 38, 4), (10, 11, 34, 4), (10, 11, 34, 3), (9, 12, 34, 4), (10, 11, 39, 3), (10, 11, 35, 4), (10, 11, 33, 4), (9, 12, 39, 3), (10, 11, 38, 3), (10, 11, 35, 3), (9, 12, 34, 3), (9, 12, 38, 3), (10, 11, 39, 4), (10, 11, 33, 3), (9, 12, 35, 4), (9, 12, 39, 4), (9, 12, 38, 4), (10, 11, 38, 4), (9, 12, 33, 4), (10, 11, 36, 4), (10, 11, 37, 3)]
    B2 = [(11, 15, 38, 3), (11, 49, 27, 4), (12, 13, 38, 3), (11, 21, 37, 4), (12, 49, 27, 4), (11, 13, 32, 3), (12, 20, 37, 4), (11, 20, 37, 4), (11, 14, 38, 3), (11, 21, 37, 3), (12, 19, 37, 4), (12, 20, 37, 3), (12, 14, 38, 3), (11, 20, 37, 3), (12, 16, 37, 4), (12, 19, 37, 3), (12, 25, 36, 3), (11, 48, 27, 4), (12, 14, 37, 3), (11, 15, 37, 3), (14, 39, 27, 4), (13, 41, 27, 4), (14, 42, 27, 4), (14, 40, 27, 3), (14, 44, 27, 4), (14, 42, 27, 3), (14, 43, 27, 4), (14, 44, 27, 3), (14, 43, 27, 3), (14, 40, 27, 4), (13, 44, 27, 4), (13, 17, 37, 4), (14, 16, 37, 4), (13, 46, 27, 4), (13, 44, 27, 3), (13, 18, 37, 4), (14, 17, 37, 4), (13, 19, 37, 4), (13, 23, 36, 3), (13, 17, 37, 3), (16, 36, 26, 4), (16, 40, 26, 4), (15, 38, 27, 4), (15, 42, 26, 4), (15, 38, 27, 3), (16, 36, 27, 4), (15, 40, 27, 4), (16, 40, 27, 4), (16, 41, 26, 4), (16, 39, 26, 4), (16, 40, 26, 3), (15, 43, 26, 4), (15, 40, 26, 4), (15, 40, 27, 3), (16, 35, 26, 4), (16, 40, 27, 3), (16, 37, 27, 4), (16, 37, 26, 4), (15, 44, 26, 4), (15, 36, 27, 4), (18, 33, 26, 4), (17, 34, 26, 4), (17, 35, 26, 4), (18, 32, 26, 4), (17, 38, 26, 4), (17, 35, 27, 4), (18, 34, 26, 4), (17, 34, 27, 4), (17, 38, 26, 3), (18, 33, 27, 4), (17, 38, 27, 3), (17, 38, 27, 4), (17, 34, 26, 3), (18, 32, 27, 4), (18, 37, 27, 4), (18, 37, 26, 4), (18, 37, 27, 3), (18, 30, 27, 4), (17, 35, 26, 3), (18, 33, 26, 3), (20, 30, 26, 4), (19, 31, 26, 4), (19, 32, 26, 4), (20, 29, 26, 4), (20, 30, 27, 4), (20, 31, 26, 4), (20, 36, 27, 4), (20, 30, 26, 3), (19, 31, 26, 3), (19, 31, 27, 4), (20, 36, 26, 4), (20, 30, 27, 3), (19, 32, 27, 4), (20, 29, 27, 4), (20, 28, 26, 4), (20, 31, 27, 4), (20, 36, 27, 3), (19, 32, 26, 3), (19, 36, 26, 4), (20, 33, 27, 4)]
    TARGETS = [(13, 46, 27, 4), (12, 49, 27, 4), (5, 18, 37, 4), (11, 49, 27, 4), (14, 43, 27, 4), (13, 44, 27, 4), (1, 50, 36, 4), (11, 48, 27, 4), (13, 44, 27, 3), (14, 43, 27, 3), (18, 32, 27, 4), (16, 40, 27, 4), (16, 40, 26, 4), (19, 36, 26, 4), (14, 44, 27, 4), (13, 41, 27, 4), (19, 31, 27, 4), (14, 39, 27, 4), (15, 44, 26, 4), (16, 39, 26, 4)]
    TARGET_SET = set(TARGETS)
    fasts = sorted({x[0] for x in TARGETS})
    slows = sorted({x[1] for x in TARGETS})
    adx_list = sorted({x[2] for x in TARGETS})

    def fetch_tf_26(nm):
        nonlocal jwt
        tok = IDX_TOKS.get(nm)
        if not tok:
            return []
        exch = "BSE" if nm == "SENSEX" else "NSE"
        cur = datetime(2022, 12, 15, 9, 15, tzinfo=IST)
        end = datetime(2023, 12, 31, 15, 30, tzinfo=IST)
        rows, seen = [], set()
        while cur < end:
            nxt = min(cur + timedelta(days=20), end)
            p = {
                "exchange": exch,
                "symboltoken": tok,
                "interval": TF,
                "fromdate": cur.strftime("%Y-%m-%d 09:15"),
                "todate": nxt.strftime("%Y-%m-%d 15:30"),
            }
            for _ in range(3):
                try:
                    r = requests.post(CANDLE_URL, headers=_hdr(ak, jwt), json=p, proxies=px, timeout=15).json()
                    d_arr = r.get("data") or []
                    if d_arr:
                        for x in d_arr:
                            ts = int(datetime.fromisoformat(x[0]).timestamp())
                            if ts not in seen:
                                seen.add(ts)
                                rows.append((datetime.fromtimestamp(ts, IST), float(x[2]), float(x[3]), float(x[4])))
                        break
                except Exception:
                    pass
                time.sleep(1.0)
            time.sleep(0.3)
            cur = nxt + timedelta(days=1)
        rows.sort(key=lambda z: z[0])
        return rows

    def calc_ema(vals, period):
        n = len(vals)
        if period == 1:
            return list(vals)
        out = [0.0] * n
        if n < period:
            return out
        k = 2.0 / (period + 1)
        out[period - 1] = sum(vals[:period]) / period
        for i in range(period, n):
            out[i] = vals[i] * k + out[i - 1] * (1.0 - k)
        return out

    def calc_adx(rows, period=14):
        n = len(rows)
        adx = [0.0] * n
        if n < period * 2 + 5:
            return adx
        trs, pdm, ndm = [0.0] * n, [0.0] * n, [0.0] * n
        for i in range(1, n):
            _, h, l, c = rows[i]
            _, ph, pl, pc = rows[i - 1]
            trs[i] = max(h - l, abs(h - pc), abs(l - pc))
            up, dn = h - ph, pl - l
            pdm[i] = up if (up > dn and up > 0) else 0.0
            ndm[i] = dn if (dn > up and dn > 0) else 0.0
        str14 = sum(trs[1:period + 1])
        sp14 = sum(pdm[1:period + 1])
        sn14 = sum(ndm[1:period + 1])
        dx_list = []
        for i in range(period, n):
            if i > period:
                str14 = str14 - (str14 / period) + trs[i]
                sp14 = sp14 - (sp14 / period) + pdm[i]
                sn14 = sn14 - (sn14 / period) + ndm[i]
            pdi = 100.0 * sp14 / str14 if str14 > 0 else 0.0
            ndi = 100.0 * sn14 / str14 if str14 > 0 else 0.0
            dx = 100.0 * abs(pdi - ndi) / (pdi + ndi) if (pdi + ndi) > 0 else 0.0
            dx_list.append((i, dx))
        if len(dx_list) >= period:
            cur_adx = sum(x[1] for x in dx_list[:period]) / period
            adx[dx_list[period - 1][0]] = cur_adx
            for k in range(period, len(dx_list)):
                cur_adx = (cur_adx * (period - 1) + dx_list[k][1]) / period
                adx[dx_list[k][0]] = cur_adx
        return adx

    lots = {"NIFTY 50": 65, "SENSEX": 20}
    all_ps = sorted(set(fasts + slows))
    data = {}
    for nm in ["NIFTY 50", "SENSEX"]:
        rows = fetch_tf_26(nm)
        if len(rows) < 200:
            continue
        closes = [r[3] for r in rows]
        emas = {p: calc_ema(closes, p) for p in all_ps}
        adx = calc_adx(rows, 14)
        n = len(rows)
        day_bars = []
        cur_d, cur_list = None, []
        for i in range(60, n):
            dt, h, l, c = rows[i]
            d_str = dt.strftime("%Y-%m-%d")
            if d_str < "2023-01-01":
                continue
            if d_str != cur_d:
                if cur_list:
                    day_bars.append(cur_list)
                cur_d = d_str
                cur_list = []
            cur_list.append((i, dt.strftime("%H:%M"), h, l, c))
        if cur_list:
            day_bars.append(cur_list)
        _audit.append(f"{nm}: {len(day_bars)}d | {sum(len(x) for x in day_bars)} bars | {str(rows[0][0])[:10]}..{str(rows[-1][0])[:10]}")
        lot = lots[nm]
        ce3, pe3, ce4, pe4 = [None] * n, [None] * n, [None] * n, [None] * n
        rce3, rpe3, rce4, rpe4 = [0.0] * n, [0.0] * n, [0.0] * n, [0.0] * n

        def sim(bars, idx_b, sig, rr):
            i, hm, h, l, c = bars[idx_b]
            if hm < "09:18" or hm >= "15:10":
                return None, 0.0
            entry = c
            if sig == "CE":
                sl = min(rows[k][2] for k in range(max(0, i - 4), i + 1))
                rk = entry - sl
            else:
                sl = max(rows[k][1] for k in range(max(0, i - 4), i + 1))
                rk = sl - entry
            if rk < 0.0005 * entry or rk > 0.01 * entry:
                return None, 0.0
            be = False
            ex_r = 0.0
            held = 0
            for j in range(idx_b + 1, len(bars)):
                _, jm, jh, jl, jc = bars[j]
                held += 1
                cur_sl = entry if be else sl
                if sig == "CE":
                    if jl <= cur_sl:
                        ex_r = 0.0 if be else -1.0
                        break
                    if jh >= entry + rr * rk:
                        ex_r = rr
                        break
                    if not be and jh >= entry + rk:
                        be = True
                else:
                    if jh >= cur_sl:
                        ex_r = 0.0 if be else -1.0
                        break
                    if jl <= entry - rr * rk:
                        ex_r = rr
                        break
                    if not be and jl <= entry - rk:
                        be = True
                if jm >= "15:20":
                    ex_r = ((jc - entry) / rk) if sig == "CE" else ((entry - jc) / rk)
                    break
            pnl = (ex_r * rk * 0.35 * lot) - (held * THETA_PER_BAR * lot) - 55.0
            return pnl, ex_r

        for bars in day_bars:
            for idx_b in range(len(bars)):
                i = bars[idx_b][0]
                ce3[i], rce3[i] = sim(bars, idx_b, "CE", 3.0)
                pe3[i], rpe3[i] = sim(bars, idx_b, "PE", 3.0)
                ce4[i], rce4[i] = sim(bars, idx_b, "CE", 4.0)
                pe4[i], rpe4[i] = sim(bars, idx_b, "PE", 4.0)
        data[nm] = (emas, adx, day_bars, ce3, pe3, ce4, pe4, rce3, rpe3, rce4, rpe4)

    res = []
    for f in fasts:
        for slw in slows:
            if f >= slw:
                continue
            day_cands = []
            for nm, (emas, adx, day_bars, ce3, pe3, ce4, pe4, rce3, rpe3, rce4, rpe4) in data.items():
                ef, es = emas[f], emas[slw]
                for bars in day_bars:
                    cs = []
                    for idx_b in range(len(bars)):
                        i = bars[idx_b][0]
                        if ef[i - 1] <= es[i - 1] and ef[i] > es[i] and ce3[i] is not None:
                            cs.append((adx[i], ce3[i], ce4[i], rce3[i], rce4[i]))
                        elif ef[i - 1] >= es[i - 1] and ef[i] < es[i] and pe3[i] is not None:
                            cs.append((adx[i], pe3[i], pe4[i], rpe3[i], rpe4[i]))
                    if cs:
                        day_cands.append(cs)
            t3 = [0] * 71
            s3, s4, r3, r4 = [0.0] * 71, [0.0] * 71, [0.0] * 71, [0.0] * 71
            for cs in day_cands:
                for amin in adx_list:
                    for ax, p3, p4, rx3, rx4 in cs:
                        if ax >= amin:
                            t3[amin] += 1
                            s3[amin] += p3
                            s4[amin] += p4
                            r3[amin] += rx3
                            r4[amin] += rx4
                            break
            for amin in adx_list:
                if t3[amin] >= 1:
                    res.append((s3[amin], r3[amin], f, slw, amin, 3, t3[amin]))
                    res.append((s4[amin], r4[amin], f, slw, amin, 4, t3[amin]))

    res = [x for x in res if (x[2], x[3], x[4], x[5]) in TARGET_SET]
    res.sort(key=lambda z: z[0], reverse=True)
    wins = sum(1 for x in res if x[0] > 0)
    rwins = sum(1 for x in res if x[1] > 0)
    out = ["<b>2023 3m TEST | 2025+2026 TOP 20</b>", f"<b>Tested: {len(res)}/{len(TARGET_SET)} | ₹ WIN: {wins}/{len(res)} | R WIN: {rwins}/{len(res)}</b>", ""]
    out += _audit
    for idx, (tot, rr_net, f, slw, amin, rr, trc) in enumerate(res[:25], 1):
        out.append(f"{idx}. EMA {f}/{slw} A{amin}+ 1:{rr} | T:{trc} | {rr_net:+.1f}R | ₹{tot:+,.0f}")
    return "\n".join(out)
