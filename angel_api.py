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
    def fetch_bse_sx():
        ak, _, _, _, px = _cfg()
        jwt, _ = ensure_login()
        if not jwt: return []
        end = datetime.now(IST)
        all_r, seen = [], set()
        for k in range(12, 0, -1):
            f_dt, t_dt = end - timedelta(days=k*30), end - timedelta(days=(k-1)*30)
            p = {"exchange": "BSE", "symboltoken": "99919000", "interval": "FIVE_MINUTE", "fromdate": f_dt.strftime("%Y-%m-%d 09:15"), "todate": t_dt.strftime("%Y-%m-%d 15:30")}
            for _ in range(3):
                try:
                    r = requests.post(CANDLE_URL, headers=_hdr(ak, jwt), json=p, proxies=px, timeout=15).json()
                    data = r.get("data") or []
                    if data:
                        for x in data:
                            ts = int(datetime.fromisoformat(x[0]).timestamp())
                            if ts not in seen:
                                seen.add(ts)
                                all_r.append((datetime.fromtimestamp(ts, IST), float(x[2]), float(x[3]), float(x[4])))
                        break
                except Exception: pass
                time.sleep(1.0)
            time.sleep(0.5)
        all_r.sort(key=lambda z: z[0])
        out, e9, e21, e200 = [], None, None, None
        for dt, h, l, c in all_r:
            e9 = c if e9 is None else c*0.2 + e9*0.8
            e21 = c if e21 is None else c*(2/22) + e21*(20/22)
            e200 = c if e200 is None else c*(2/201) + e200*(199/201)
            out.append((dt, h, l, c, e9, e21, e200))
        return out

    idxs = [("BANKNIFTY", 30, 8250.0), ("FINNIFTY", 60, 8250.0), ("NIFTY 50", 65, 8125.0), ("SENSEX", 20, 6000.0)]

    def ema_arr(arr, p):
        res, v, k = [0.0]*len(arr), None, 2/(p+1)
        for i, x in enumerate(arr):
            v = x if v is None else x*k + v*(1-k)
            res[i] = v
        return res

    def rsi_arr(arr, p=14):
        n = len(arr)
        res = [50.0]*n
        ag = al = 0.0
        for i in range(1, n):
            d = arr[i] - arr[i-1]
            g, l = (d if d > 0 else 0.0), (-d if d < 0 else 0.0)
            if i <= p:
                ag += g / p; al += l / p
                if i == p: res[i] = 100.0 if al == 0 else 100.0 - 100.0/(1.0 + ag/al)
            else:
                ag = (ag*(p-1) + g)/p; al = (al*(p-1) + l)/p
                res[i] = 100.0 if al == 0 else 100.0 - 100.0/(1.0 + ag/al)
        return res

    def st_arr(rows, p, mult):
        n = len(rows)
        dirs, vals = [1]*n, [0.0]*n
        atr = f_ub = f_lb = 0.0
        for i in range(1, n):
            _, h, l, c = rows[i][:4]
            _, _, _, pc = rows[i-1][:4]
            tr = max(h-l, abs(h-pc), abs(l-pc))
            atr = (atr*(p-1) + tr)/p if i > 1 else tr
            hl2 = (h+l)/2.0
            b_ub, b_lb = hl2 + mult*atr, hl2 - mult*atr
            f_ub = b_ub if (i == 1 or b_ub < f_ub or pc > f_ub) else f_ub
            f_lb = b_lb if (i == 1 or b_lb > f_lb or pc < f_lb) else f_lb
            d = 1 if c > f_ub else (-1 if c < f_lb else dirs[i-1])
            dirs[i] = d
            vals[i] = f_lb if d == 1 else f_ub
        return dirs, vals

    def build_days(rows):
        days_o = []
        by_d = {}
        for dt, h, l, c in [r[:4] for r in rows]:
            d = dt.date()
            if d not in by_d:
                by_d[d] = [h, l, c, None, None]
                days_o.append(d)
            else:
                by_d[d][0] = max(by_d[d][0], h)
                by_d[d][1] = min(by_d[d][1], l)
                by_d[d][2] = c
            hm = dt.strftime("%H:%M")
            if hm <= "09:25":
                by_d[d][3] = h if by_d[d][3] is None else max(by_d[d][3], h)
                by_d[d][4] = l if by_d[d][4] is None else min(by_d[d][4], l)
        lv = {}
        for idx_d, d in enumerate(days_o):
            oh, ol = by_d[d][3], by_d[d][4]
            if idx_d == 0:
                lv[d] = (oh, ol, None, None, None, None, False)
            else:
                ph, pl, pc = by_d[days_o[idx_d-1]][:3]
                piv = (ph + pl + pc)/3.0
                bc = (ph + pl)/2.0
                tc = 2*piv - bc
                if bc > tc: bc, tc = tc, bc
                nar = ((tc - bc)/piv) < 0.0025 if piv else False
                lv[d] = (oh, ol, ph, pl, bc, tc, nar)
        return lv

    global _BT_B1
    if "_BT_B1" not in globals() or not _BT_B1:
        _BT_B1 = []
        for name, lot, cost1 in idxs:
            time.sleep(0.5)
            rows = fetch_bse_sx() if name == "SENSEX" else fetch_1y_5m(name)
            n = len(rows)
            cl = [r[3] for r in rows]
            emas = {p: ema_arr(cl, p) for p in (5, 9, 15, 20, 200)}
            adx_v = [0.0]*n
            atr = psm = nsm = adx = 0.0
            for k in range(1, n):
                _, h, l, c = rows[k][:4]
                _, ph, pl, pc = rows[k-1][:4]
                tr = max(h-l, abs(h-pc), abs(l-pc))
                up, dn = h-ph, pl-l
                atr = atr*(13/14) + tr/14
                psm = psm*(13/14) + (up if (up > dn and up > 0) else 0.0)/14
                nsm = nsm*(13/14) + (dn if (dn > up and dn > 0) else 0.0)/14
                pdi = (100*psm/atr) if atr > 0 else 0.0
                ndi = (100*nsm/atr) if atr > 0 else 0.0
                dx = (100*abs(pdi-ndi)/(pdi+ndi)) if (pdi+ndi) > 0 else 0.0
                adx = adx*(13/14) + dx/14; adx_v[k] = adx
            rsi_v = rsi_arr(cl, 14)
            st10_d, st10_v = st_arr(rows, 10, 3.0)
            st30_d, _ = st_arr(rows, 30, 9.0)
            dlv = build_days(rows)
            _BT_B1.append((name, lot, rows, emas, adx_v, rsi_v, st10_d, st10_v, st30_d, dlv))

    def run_one(strat, sl_m, rr):
        tk = wins = 0
        net1, bal, low = 0.0, 15000.0, 15000.0
        day_cands = {}
        for name, lot, rows, emas, adx_v, rsi_v, st10_d, st10_v, st30_d, dlv in _BT_B1:
            n, done = len(rows), set()
            for i in range(210, n - 2):
                dt, hi, lo, c = rows[i][:4]
                day = dt.date()
                if day in done: continue
                hm = dt.strftime("%H:%M")
                if not (("09:20" <= hm <= "10:30") or ("13:30" <= hm <= "14:45")): continue
                e200 = emas[200][i]
                ph, pl, pc = rows[i-1][1], rows[i-1][2], rows[i-1][3]
                sig, ent_i, ent_p, sl_p = None, i, c, 0.0
                if strat == "S1_5EMA":
                    e5 = emas[5][i]
                    if lo > e5 and rows[i+1][2] < lo: sig, ent_i, ent_p, sl_p = "PE", i+1, lo, hi
                    elif hi < e5 and rows[i+1][1] > hi: sig, ent_i, ent_p, sl_p = "CE", i+1, hi, lo
                elif strat == "S2_9_15_ADX":
                    e9, e15 = emas[9], emas[15]
                    if adx_v[i] >= 20.0:
                        if e9[i] > e15[i] and e9[i-1] <= e15[i-1]:
                            sig, sl_p = "CE", min(r[2] for r in rows[i-4:i+1])
                        elif e9[i] < e15[i] and e9[i-1] >= e15[i-1]:
                            sig, sl_p = "PE", max(r[1] for r in rows[i-4:i+1])
                elif strat == "S3_9_20_PULL":
                    e9, e20 = emas[9][i], emas[20][i]
                    if e9 > e20 and lo <= e9 and c > e9 and c > pc:
                        sig, sl_p = "CE", min(lo, pl)
                    elif e9 < e20 and hi >= e9 and c < e9 and c < pc:
                        sig, sl_p = "PE", max(hi, ph)
                elif strat == "S4_ORB15":
                    oh, ol = dlv[day][0], dlv[day][1]
                    if hm >= "09:30" and oh and ol:
                        if c > oh and pc <= oh: sig, sl_p = "CE", min(lo, pl)
                        elif c < ol and pc >= ol: sig, sl_p = "PE", max(hi, ph)
                elif strat == "S5_IBAR":
                    if hi < ph and lo > pl:
                        if rows[i+1][1] > hi and c > e200: sig, ent_i, ent_p, sl_p = "CE", i+1, hi, lo
                        elif rows[i+1][2] < lo and c < e200: sig, ent_i, ent_p, sl_p = "PE", i+1, lo, hi
                elif strat == "S6_ST_200":
                    if st10_d[i] == 1 and st10_d[i-1] == -1 and c > e200: sig, sl_p = "CE", st10_v[i]
                    elif st10_d[i] == -1 and st10_d[i-1] == 1 and c < e200: sig, sl_p = "PE", st10_v[i]
                elif strat == "S7_DUAL_ST":
                    if st10_d[i] == 1 and st10_d[i-1] == -1 and st30_d[i] == 1: sig, sl_p = "CE", st10_v[i]
                    elif st10_d[i] == -1 and st10_d[i-1] == 1 and st30_d[i] == -1: sig, sl_p = "PE", st10_v[i]
                elif strat == "S8_PDH_PDL":
                    pdh, pdl = dlv[day][2], dlv[day][3]
                    if pdh and pdl:
                        if c > pdh and pc <= pdh: sig, sl_p = "CE", min(lo, pl)
                        elif c < pdl and pc >= pdl: sig, sl_p = "PE", max(hi, ph)
                elif strat == "S9_CPR":
                    _, _, _, _, bc, tc, nar = dlv[day]
                    if nar and bc and tc:
                        if c > tc and pc <= tc: sig, sl_p = "CE", bc
                        elif c < bc and pc >= bc: sig, sl_p = "PE", tc
                elif strat == "S10_EMA9_RSI":
                    e9, pe9 = emas[9][i], emas[9][i-1]
                    if c > e9 and pc <= pe9 and rsi_v[i] > 60: sig, sl_p = "CE", min(lo, pl)
                    elif c < e9 and pc >= pe9 and rsi_v[i] < 40: sig, sl_p = "PE", max(hi, ph)

                if not sig or rows[ent_i][0].date() != day: continue
                risk = abs(ent_p - sl_p)
                if risk <= 0 or risk/ent_p < 0.0004: continue
                if sl_m == "CAP25" and risk > ent_p * 0.0025:
                    risk = ent_p * 0.0025
                elif sl_m == "NAT50" and risk/ent_p > 0.0050:
                    continue

                res_r, sl_r, end_j = 0.0, -1.0, ent_i
                for j in range(ent_i+1, n):
                    dtj, hj, lj, cj = rows[j][:4]
                    if dtj.date() != day: break
                    end_j = j
                    lo_r = ((lj - ent_p) if sig == "CE" else (ent_p - hj)) / risk
                    hi_r = ((hj - ent_p) if sig == "CE" else (ent_p - lj)) / risk
                    cl_r = ((cj - ent_p) if sig == "CE" else (ent_p - cj)) / risk
                    if lo_r <= sl_r: res_r = sl_r; break
                    if rr > 0 and hi_r >= rr: res_r = rr; break
                    if rr == 0:
                        if hi_r >= 1.0: sl_r = max(sl_r, float(int(hi_r)-1))
                        if hi_r >= 1.5: sl_r = max(sl_r, 0.5)
                    if dtj.strftime("%H:%M") >= "15:20": res_r = cl_r; break

                pnl = (res_r * risk * 0.35 * lot) - ((end_j - ent_i) * 0.15 * lot) - 55.0
                day_cands.setdefault(day, []).append((rows[ent_i][0], pnl))
                done.add(day)
        for day in sorted(day_cands):
            _, pnl = min(day_cands[day], key=lambda x: x[0])
            tk += 1
            if pnl > 0: wins += 1
            net1 += pnl; bal += pnl; low = min(low, bal)
        return net1, tk, (wins*100/tk if tk else 0), low

    strats = [
        ("S1_5EMA", "1. 5EMA"), ("S2_9_15_ADX", "2. 9/15+ADX"),
        ("S3_9_20_PULL", "3. 9/20 Pull"), ("S4_ORB15", "4. 15m ORB"),
        ("S5_IBAR", "5. InsideBar"), ("S6_ST_200", "6. ST(10,3)+200"),
        ("S7_DUAL_ST", "7. Dual ST"), ("S8_PDH_PDL", "8. PDH/PDL"),
        ("S9_CPR", "9. Narrow CPR"), ("S10_EMA9_RSI", "10. 9EMA+RSI"),
    ]
    res = []
    for code, nm in strats:
        best = None
        for sl_m, rr, tag in [("CAP25", 0, "Cap0.25/Tr"), ("CAP25", 2.0, "Cap0.25/1:2"), ("NAT50", 0, "Nat0.5/Tr")]:
            net1, tk, wr, low = run_one(code, sl_m, rr)
            cand = (net1, nm, tag, tk, wr, low)
            if best is None or cand[0] > best[0]: best = cand
        res.append(best)
    res.sort(reverse=True)
    out = ["<b>BATCH-1: 10 YOUTUBE (1 TRADE/DAY TOTAL)</b>"]
    for net1, nm, tag, tk, wr, low in res:
        out.append(f"<b>{nm}</b> [{tag}]\n   T:{tk} | Win:{wr:.0f}% | Low:₹{low:,.0f} | 1L:₹{net1:+,.0f}")
    return "\n".join(out)
