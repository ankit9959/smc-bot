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
    for k in range(0, 48):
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

    for k in range(0, 11):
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
    end = datetime.now(IST)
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
    import time
    def fetch_1y_5m_ohlc(name):
        ak, _, _, _, px = _cfg()
        jwt, _ = ensure_login()
        if not jwt: return []
        exch = "BSE" if name == "SENSEX" else "NSE"
        tok = "99919000" if name == "SENSEX" else IDX_TOKS.get(name)
        if not tok: return []
        end = datetime.now(IST)
        all_r, seen = [], set()
        for k in range(4, 0, -1):
            f_dt, t_dt = end - timedelta(days=k*95), end - timedelta(days=(k-1)*95)
            p = {"exchange": exch, "symboltoken": tok, "interval": "FIVE_MINUTE", "fromdate": f_dt.strftime("%Y-%m-%d 09:15"), "todate": t_dt.strftime("%Y-%m-%d 15:30")}
            for _ in range(3):
                try:
                    r = requests.post(CANDLE_URL, headers=_hdr(ak, jwt), json=p, proxies=px, timeout=15).json()
                    data = r.get("data") or []
                    if data:
                        for x in data:
                            ts = int(datetime.fromisoformat(x[0]).timestamp())
                            if ts not in seen:
                                seen.add(ts)
                                all_r.append((datetime.fromtimestamp(ts, IST), float(x[1]), float(x[2]), float(x[3]), float(x[4])))
                        break
                except Exception: pass
                time.sleep(0.45)
            time.sleep(0.35)
        all_r.sort(key=lambda z: z[0])
        return all_r

    def ema_arr(arr, p):
        res, v, k = [0.0]*len(arr), None, 2/(p+1)
        for i, x in enumerate(arr):
            v = x if v is None else x*k + v*(1-k)
            res[i] = v
        return res

    def build_pd(rows):
        days_o, by_d = [], {}
        for dt, _, h, l, c in rows:
            d = dt.date()
            if d not in by_d:
                by_d[d] = [h, l]; days_o.append(d)
            else:
                if h > by_d[d][0]: by_d[d][0] = h
                if l < by_d[d][1]: by_d[d][1] = l
        pd_map = {}
        for idx_d, d in enumerate(days_o):
            pd_map[d] = (None, None) if idx_d == 0 else tuple(by_d[days_o[idx_d-1]])
        return pd_map

    idxs = [("BANKNIFTY", 30, 8250.0), ("FINNIFTY", 60, 8250.0), ("NIFTY 50", 65, 8125.0), ("SENSEX", 20, 6000.0)]
    global _BT_SR
    if "_BT_SR" not in globals() or not _BT_SR:
        _BT_SR = []
        for name, lot, cost1 in idxs:
            rows = fetch_1y_5m_ohlc(name)
            e200 = ema_arr([r[4] for r in rows], 200)
            pd_m = build_pd(rows)
            _BT_SR.append((name, lot, cost1, rows, e200, pd_m))

    def run_sr(sl_m, rr, use_e200):
        ev_by_day = {}
        for name, lot, cost1, rows, e200, pd_m in _BT_SR:
            n, done = len(rows), set()
            for i in range(210, n - 2):
                dt, op, hi, lo, c = rows[i]
                day = dt.date()
                if day in done: continue
                hm = dt.strftime("%H:%M")
                if not (("09:20" <= hm < "10:30") or ("13:30" <= hm < "14:30")): continue
                rng = hi - lo
                if rng <= 0: continue
                body = abs(c - op)
                avg_r = sum(rows[k][2] - rows[k][3] for k in range(i-10, i)) / 10.0
                if body / rng < 0.65 or rng < avg_r * 1.4: continue
                pdh, pdl = pd_m.get(day, (None, None))
                sw_hi = max(rows[k][2] for k in range(i-24, i))
                sw_lo = min(rows[k][3] for k in range(i-24, i))
                at_sup = (lo <= sw_lo * 1.0015 and c > sw_lo) or (pdl and lo <= pdl * 1.0015 and c > pdl)
                at_res = (hi >= sw_hi * 0.9985 and c < sw_hi) or (pdh and hi >= pdh * 0.9985 and c < pdh)
                sig = None
                if c > op and at_sup and rows[i+1][2] > hi:
                    if not use_e200 or c > e200[i]: sig, ent_p, sl_p = "CE", hi, lo
                elif c < op and at_res and rows[i+1][3] < lo:
                    if not use_e200 or c < e200[i]: sig, ent_p, sl_p = "PE", lo, hi
                if not sig or rows[i+1][0].date() != day: continue
                risk = abs(ent_p - sl_p)
                if risk <= 0 or risk / ent_p < 0.0005: continue
                if sl_m == "CAP25" and risk > ent_p * 0.0025: risk = ent_p * 0.0025
                elif sl_m == "NAT50" and risk / ent_p > 0.0050: continue
                res_r, sl_r, end_j = 0.0, -1.0, i + 1
                for j in range(i + 2, n):
                    dtj, _, hj, lj, cj = rows[j]
                    if dtj.date() != day: break
                    end_j = j
                    lo_r = ((lj - ent_p) if sig == "CE" else (ent_p - hj)) / risk
                    hi_r = ((hj - ent_p) if sig == "CE" else (ent_p - lj)) / risk
                    cl_r = ((cj - ent_p) if sig == "CE" else (ent_p - cj)) / risk
                    if lo_r <= sl_r: res_r = sl_r; break
                    if rr > 0 and hi_r >= rr: res_r = rr; break
                    if rr == 0:
                        if hi_r >= 1.0: sl_r = max(sl_r, float(int(hi_r) - 1))
                        if hi_r >= 1.5: sl_r = max(sl_r, 0.5)
                    if dtj.strftime("%H:%M") >= "15:20": res_r = cl_r; break
                pnl1 = (res_r * risk * 0.35 * lot) - ((end_j - (i+1)) * 0.15 * lot) - 55.0
                ev_by_day.setdefault(day, []).append((rows[i+1][0], pnl1, cost1))
                done.add(day)
        tk = wins = 0; net1 = 0.0; bal, low, add = 15000.0, 15000.0, 0.0
        for day in sorted(ev_by_day):
            for _, pnl1, cost1 in sorted(ev_by_day[day], key=lambda x: x[0]):
                if bal < cost1: need = cost1 - bal; add += need; bal += need
                lots = max(1, int(bal // 20000.0))
                tk += 1
                if pnl1 > 0: wins += 1
                net1 += pnl1; bal += pnl1 * lots; low = min(low, bal)
        wr = (wins * 100.0 / tk) if tk else 0.0
        return tk, wr, net1, bal - 15000.0 - add, low, add

    out = ["<b>1Y S/R + INSTITUTIONAL CANDLE (5m)</b>"]
    for sl_m, rr, u200, lbl in [
        ("CAP25", 0, False, "1) S/R + Inst [Cap 0.25% | Trail]"),
        ("NAT50", 2.0, False, "2) S/R + Inst [Nat 0.50% | Fix 1:2]"),
        ("CAP25", 0, True, "3) S/R + Inst + 200EMA [Cap 0.25% | Trail]"),
    ]:
        tk, wr, net1, netc, low, add = run_sr(sl_m, rr, u200)
        out.append(f"\n<b>{lbl}</b>\nT:{tk} | Win:{wr:.0f}% | 1L:₹{net1:+,.0f}\n20k/L: Add:₹{add:,.0f} | Low:₹{low:,.0f} | Net:₹{netc:+,.0f}")
    return "\n".join(out)
