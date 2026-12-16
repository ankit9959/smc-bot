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
    end = datetime(2025, 12, 31, 15, 30, tzinfo=IST)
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
    import socket; socket.setdefaulttimeout(20)
    ak, _, _, _, px = _cfg()
    jwt, _ = ensure_login()
    if not jwt:
        return "Angel Login Failed"
    idxs = [("BANKNIFTY", 30, 6600.0), ("FINNIFTY", 60, 6900.0), ("NIFTY 50", 65, 6825.0), ("SENSEX", 20, 4400.0)]
    end = datetime(2026, 12, 16, 15, 30, tzinfo=IST)
    data = {}
    extra = {}
    for name, lot, cost1 in idxs:
        tok = IDX_TOKS.get(name)
        if not tok:
            continue
        exch = "BSE" if name == "SENSEX" else "NSE"
        all_rows, seen = [], set()
        for k in range(10, 0, -1):
            f_dt = end - timedelta(days=k * 37)
            t_dt = end - timedelta(days=(k - 1) * 37)
            p = {"exchange": exch, "symboltoken": tok, "interval": "FIVE_MINUTE",
                 "fromdate": f_dt.strftime("%Y-%m-%d 09:15"),
                 "todate": t_dt.strftime("%Y-%m-%d 15:30")}
            for _ in range(3):
                try:
                    time.sleep(0.7)
                    r = requests.post(CANDLE_URL, headers=_hdr(ak, jwt), json=p, proxies=px, timeout=15).json()
                    raw = r.get("data") or []
                    if raw:
                        for x in raw:
                            ts = int(datetime.fromisoformat(x[0]).timestamp())
                            if ts not in seen:
                                seen.add(ts)
                                all_rows.append((datetime.fromtimestamp(ts, IST), float(x[2]), float(x[3]), float(x[4])))
                        break
                except Exception:
                    time.sleep(0.8)
        if len(all_rows) < 250:
            continue
        all_rows.sort(key=lambda z: z[0])
        cl = [z[3] for z in all_rows]
        def _ema(vals, n):
            kf = 2.0 / (n + 1)
            res = [vals[0]]
            for v in vals[1:]:
                res.append(v * kf + res[-1] * (1 - kf))
            return res
        e10, e50, e200 = _ema(cl, 10), _ema(cl, 50), _ema(cl, 200)
        e9, e21, e20 = _ema(cl, 9), _ema(cl, 21), _ema(cl, 20)
        atr = psm = nsm = adx = 0.0
        adx_arr = [0.0] * len(all_rows)
        for k in range(1, len(all_rows)):
            h, l = all_rows[k][1], all_rows[k][2]
            ph, pl, pc = all_rows[k-1][1], all_rows[k-1][2], all_rows[k-1][3]
            tr = max(h - l, abs(h - pc), abs(l - pc))
            up, dn = h - ph, pl - l
            pdm = up if (up > dn and up > 0) else 0.0
            ndm = dn if (dn > up and dn > 0) else 0.0
            atr = atr * (13/14) + tr / 14
            psm = psm * (13/14) + pdm / 14
            nsm = nsm * (13/14) + ndm / 14
            pdi = (100 * psm / atr) if atr > 0 else 0.0
            ndi = (100 * nsm / atr) if atr > 0 else 0.0
            dx = (100 * abs(pdi - ndi) / (pdi + ndi)) if (pdi + ndi) > 0 else 0.0
            adx = adx * (13/14) + dx / 14
            adx_arr[k] = adx
        by_dt = {}
        for k in range(len(all_rows)):
            by_dt[all_rows[k][0]] = (k, all_rows[k][1], all_rows[k][2], all_rows[k][3], e10[k], e50[k], e200[k], adx_arr[k])
        data[name] = (lot, cost1, all_rows, by_dt)
        d_hl, b15 = {}, []
        for dt0, h0, l0, c0 in all_rows:
            d0 = dt0.date()
            if d0 not in d_hl: d_hl[d0] = [h0, l0]
            else: d_hl[d0][0] = max(d_hl[d0][0], h0); d_hl[d0][1] = min(d_hl[d0][1], l0)
            b_dt = dt0.replace(minute=(dt0.minute // 15) * 15, second=0, microsecond=0)
            if not b15 or b15[-1][0] != b_dt: b15.append([b_dt, c0])
            else: b15[-1][1] = c0
        s_days = sorted(d_hl.keys())
        pd_map = {s_days[x]: tuple(d_hl[s_days[x - 1]]) for x in range(1, len(s_days))}
        c15 = [z[1] for z in b15]
        e10_15, e50_15 = _ema(c15, 10), _ema(c15, 50)
        tr15_map, p15 = {}, -1
        for dt0, _, _, _ in all_rows:
            while p15 + 1 < len(b15) and b15[p15 + 1][0] + timedelta(minutes=10) <= dt0:
                p15 += 1
            tr15_map[dt0] = (1 if e10_15[p15] > e50_15[p15] else -1) if p15 >= 50 else 0
        ema_map = {all_rows[k][0]: (e9[k], e21[k], e20[k]) for k in range(len(all_rows))}
        extra[name] = (pd_map, tr15_map, ema_map)

    all_dts = sorted({dt for (_, _, rows, _) in data.values() for (dt, _, _, _) in rows})

    def sim_live(wins_list, use_200=True, allow_2=False, min_adx=18.0, only_nm=None, use_15m=False, use_pd=False, sl_cap=0.0025, use_be1=True, fix_tgt=0.0, ema_pair="10_50", rev=False, skip_n=0):
        free_bal, add, low = 20000.0, 0.0, 20000.0
        active, done_today, cur_day, seen_cnt = {}, set(), None, {}
        daily_cnt, tk, skipped, wins, cur_ls, max_ls, p1 = 0, 0, 0, 0, 0, 0, 0.0
        by_idx = {x[0]: [0, 0, 0, 0, 0.0] for x in idxs}

        for dt in all_dts:
            day = dt.date()
            if cur_day != day:
                # Close any leftover day-end
                for nm in list(active.keys()):
                    tr = active.pop(nm)
                    free_bal += tr["cost"]
                cur_day = day
                done_today.clear()
                daily_cnt = 0

            tm = dt.strftime("%H:%M")
            # 1) Manage active trades
            for nm in list(active.keys()):
                lot, cost1, rows, by_dt = data[nm]
                if dt not in by_dt:
                    continue
                k, hi, lo, c, _, _, _, _ = by_dt[dt]
                tr = active[nm]
                lo_r = ((lo - tr["ent"]) if tr["sig"] == "CE" else (tr["ent"] - hi)) / tr["risk"]
                hi_r = ((hi - tr["ent"]) if tr["sig"] == "CE" else (tr["ent"] - lo)) / tr["risk"]
                cl_r = ((c - tr["ent"]) if tr["sig"] == "CE" else (tr["ent"] - c)) / tr["risk"]
                ex_r = None
                if lo_r <= tr["sl_r"]:
                    ex_r = tr["sl_r"]
                elif fix_tgt > 0 and hi_r >= fix_tgt:
                    ex_r = fix_tgt
                elif fix_tgt <= 0:
                    if 1.5 <= hi_r < 2.0 and not tr["l15"]:
                        tr["l15"] = True; tr["sl_r"] = max(tr["sl_r"], 0.5)
                    if hi_r >= 1.0 and (use_be1 or hi_r >= 2.0):
                        tr["sl_r"] = max(tr["sl_r"], float(int(hi_r) - 1))
                    if tm >= "15:20":
                        ex_r = cl_r
                if ex_r is not None:
                    bars = max(1, k - tr["ent_k"])
                    qty = tr["lots"] * lot
                    pnl = (ex_r * tr["risk"] * 0.35 * qty) - (bars * 0.15 * qty) - (55.0 + 10.0 * (tr["lots"] - 1))
                    pnl1 = (ex_r * tr["risk"] * 0.35 * lot) - (bars * 0.15 * lot) - 55.0
                    p1 += pnl1
                    bi = by_idx[nm]; bi[0] += 1; bi[4] += pnl1
                    if pnl1 > 0: bi[1] += 1; bi[2] = 0
                    else: bi[2] += 1; bi[3] = max(bi[3], bi[2])
                    if pnl > 0:
                        wins += 1
                        cur_ls = 0
                    else:
                        cur_ls += 1
                        if cur_ls > max_ls:
                            max_ls = cur_ls
                    free_bal += tr["cost"] + pnl
                    active.pop(nm)
                    eq = free_bal + sum(v["cost"] for v in active.values())
                    if eq < low:
                        low = eq
                    if eq < 20000.0:
                        tp = 20000.0 - eq
                        free_bal += tp; add += tp

            # 2) Scan new entries in INDICES order
            if dt.weekday() not in (0, 1, 2, 3, 4):
                continue
            if not any(s <= tm < e for s, e in wins_list):
                continue
            for nm, lot, cost1 in idxs:
                if only_nm and nm not in only_nm: continue
                if nm not in data:
                    continue
                wtag = (nm, "M" if tm < "11:00" else "A")
                if nm in active or (wtag in done_today if allow_2 else nm in done_today) or daily_cnt >= (8 if allow_2 else 4):
                    continue
                _, _, rows, by_dt = data[nm]
                if dt not in by_dt:
                    continue
                k, hi, lo, c, e10, e50, e200, adx = by_dt[dt]
                if k < 200 or adx < min_adx:
                    continue
                pe10, pe50 = data[nm][2][k-1][3], None
                # prev candle EMA via sorted rows lookup
                prev_dt = rows[k-1][0]
                _, _, _, _, pe10, pe50, _, _ = by_dt[prev_dt]
                if ema_pair == "9_21":
                    f, s = extra[nm][2][dt][0], extra[nm][2][dt][1]
                    pf, ps = extra[nm][2][prev_dt][0], extra[nm][2][prev_dt][1]
                elif ema_pair == "20_50":
                    f, s = extra[nm][2][dt][2], e50
                    pf, ps = extra[nm][2][prev_dt][2], pe50
                else:
                    f, s, pf, ps = e10, e50, pe10, pe50
                if use_200:
                    sig = "CE" if (pf <= ps and f > s and c > e200) else ("PE" if (pf >= ps and f < s and c < e200) else None)
                else:
                    sig = "CE" if (pf <= ps and f > s) else ("PE" if (pf >= ps and f < s) else None)
                if not sig:
                    continue
                orig_sig = sig
                if skip_n > 0:
                    cs = seen_cnt.get((day, nm), 0)
                    if cs < skip_n:
                        seen_cnt[(day, nm)] = cs + 1
                        continue
                if rev:
                    sig = 'PE' if sig == 'CE' else 'CE'
                if use_15m:
                    t15 = extra[nm][1].get(dt, 0)
                    if (sig == "CE" and t15 != 1) or (sig == "PE" and t15 != -1):
                        continue
                if use_pd:
                    pdh, pdl = extra[nm][0].get(day, (None, None))
                    if sig == "CE" and pdh and (0 <= (pdh - c) / c <= 0.0015):
                        continue
                    if sig == "PE" and pdl and (0 <= (c - pdl) / c <= 0.0015):
                        continue
                sl = min(rows[x][2] for x in range(k-5, k+1)) if orig_sig == "CE" else max(rows[x][1] for x in range(k-5, k+1))
                risk = abs(c - sl)
                if risk <= 0 or risk / c < 0.0005:
                    continue
                if risk > c * sl_cap:
                    risk = c * sl_cap
                lots = min(max(1, int(free_bal // 20000.0)), int(free_bal // cost1)) if free_bal >= cost1 else 0
                if lots <= 0:
                    skipped += 1
                    continue
                cost = lots * cost1
                free_bal -= cost
                daily_cnt += 1
                tk += 1
                done_today.add(wtag if allow_2 else nm)
                active[nm] = {"sig": sig, "ent": c, "risk": risk, "lots": lots, "cost": cost, "ent_k": k, "sl_r": -1.0, "l15": False}

        for nm in list(active.keys()):
            free_bal += active.pop(nm)["cost"]
        wr = (wins * 100.0 / tk) if tk else 0.0
        net = free_bal - 20000.0 - add
        return tk, skipped, wr, add, low, free_bal, net, max_ls, p1, by_idx

    def run_rev(mode):
        tk = wins = cur_ls = max_ls = 0
        p1 = 0.0
        for nm, lot, _ in idxs:
            if nm not in data: continue
            rows = data[nm][2]
            cl = [r[3] for r in rows]
            e9 = _ema(cl, 9)
            # Wilder RSI(14)
            rsi = [50.0] * len(cl)
            ag = al = 0.0
            for k in range(1, len(cl)):
                ch = cl[k] - cl[k - 1]
                g, l = (ch if ch > 0 else 0.0), (-ch if ch < 0 else 0.0)
                ag = (ag * 13 + g) / 14.0
                al = (al * 13 + l) / 14.0
                rsi[k] = 100.0 - (100.0 / (1.0 + ag / al)) if al > 0 else 100.0

            days = {}
            for ir, r in enumerate(rows):
                days.setdefault(r[0].date(), []).append((ir, r))
            sd = sorted(days.keys())
            for x in range(1, len(sd)):
                day = sd[x]
                if day.year != 2025: continue
                p_rows = [r[1] for r in days[sd[x - 1]]]
                pdh, pdl = max(r[1] for r in p_rows), min(r[2] for r in p_rows)
                drows = days[day]
                open_p = drows[0][1][3]
                tr = None
                for ir, (dt, hi, lo, c) in drows:
                    if ir < 30: continue
                    tm = dt.strftime("%H:%M")
                    if tr is None:
                        if tm < "09:20" or tm >= "14:30": continue
                        pc = rows[ir - 1][3]
                        sig = None
                        if mode == "RSI":
                            if rsi[ir - 1] <= 30.0 and rsi[ir] > 30.0: sig = "CE"
                            elif rsi[ir - 1] >= 70.0 and rsi[ir] < 70.0: sig = "PE"
                        elif mode == "BB":
                            w_c = cl[ir - 19:ir + 1]
                            m_c = sum(w_c) / 20.0
                            sd_c = (sum((v - m_c) ** 2 for v in w_c) / 20.0) ** 0.5
                            w_p = cl[ir - 20:ir]
                            m_p = sum(w_p) / 20.0
                            sd_p = (sum((v - m_p) ** 2 for v in w_p) / 20.0) ** 0.5
                            if pc < (m_p - 2 * sd_p) and c > (m_c - 2 * sd_c): sig = "CE"
                            elif pc > (m_p + 2 * sd_p) and c < (m_c + 2 * sd_c): sig = "PE"
                        elif mode == "PD_REV":
                            if lo < pdl and c > pdl and c > pc: sig = "CE"
                            elif hi > pdh and c < pdh and c < pc: sig = "PE"
                        elif mode == "EXH" and ("09:30" <= tm < "11:30"):
                            chg = (c - open_p) / open_p
                            if chg <= -0.0035 and pc <= e9[ir - 1] and c > e9[ir]: sig = "CE"
                            elif chg >= 0.0035 and pc >= e9[ir - 1] and c < e9[ir]: sig = "PE"
                        if sig:
                            sl = min(rows[z][2] for z in range(ir - 3, ir + 1)) if sig == "CE" else max(rows[z][1] for z in range(ir - 3, ir + 1))
                            risk = abs(c - sl)
                            if risk > c * 0.0025: risk = c * 0.0025
                            if risk <= 0 or risk / c < 0.0005: continue
                            tr = {"sig": sig, "ent": c, "risk": risk, "ek": ir, "sl_r": -1.0, "l15": False}
                    else:
                        lo_r = ((lo - tr["ent"]) if tr["sig"] == "CE" else (tr["ent"] - hi)) / tr["risk"]
                        hi_r = ((hi - tr["ent"]) if tr["sig"] == "CE" else (tr["ent"] - lo)) / tr["risk"]
                        cl_r = ((c - tr["ent"]) if tr["sig"] == "CE" else (tr["ent"] - c)) / tr["risk"]
                        ex_r = None
                        if lo_r <= tr["sl_r"]: ex_r = tr["sl_r"]
                        else:
                            if 1.5 <= hi_r < 2.0 and not tr["l15"]:
                                tr["l15"] = True; tr["sl_r"] = max(tr["sl_r"], 0.5)
                            if hi_r >= 1.0:
                                tr["sl_r"] = max(tr["sl_r"], float(int(hi_r) - 1))
                            if tm >= "15:20": ex_r = cl_r
                        if ex_r is not None:
                            bars = max(1, ir - tr["ek"])
                            pnl = (ex_r * tr["risk"] * 0.35 * lot) - (bars * 0.15 * lot) - 55.0
                            tk += 1; p1 += pnl
                            if pnl > 0: wins += 1; cur_ls = 0
                            else: cur_ls += 1; max_ls = max(max_ls, cur_ls)
                            break
        wr = (wins * 100.0 / tk) if tk else 0.0
        return tk, wr, max_ls, p1
    wl = [("09:20", "10:30"), ("13:30", "14:30")]
    # Build NIFTY gap map from Angel One data + Yahoo US/VIX maps
    ni_rows = data["NIFTY 50"][2]
    ni_days = {}
    for dt0, h0, l0, c0 in ni_rows:
        d0 = dt0.strftime("%Y-%m-%d")
        if d0 not in ni_days:
            ni_days[d0] = [c0, c0]  # [first_c, last_c]
        else:
            ni_days[d0][1] = c0
    s_nd = sorted(ni_days.keys())
    ni_gap = {s_nd[i]: (ni_days[s_nd[i]][0] - ni_days[s_nd[i-1]][1]) / ni_days[s_nd[i-1]][1] for i in range(1, len(s_nd))}

    def y_daily(sym):
        m = {}
        try:
            u = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?period1=1734300000&period2=1767300000&interval=1d"
            r = requests.get(u, headers={"User-Agent": "Mozilla/5.0"}, timeout=8).json()
            res = r["chart"]["result"][0]
            ts = res["timestamp"]
            cl = res["indicators"]["quote"][0]["close"]
            pts = [(datetime.fromtimestamp(t, IST).strftime("%Y-%m-%d"), c) for t, c in zip(ts, cl) if c]
            for i in range(1, len(pts)):
                m[pts[i][0]] = (pts[i][1], (pts[i][1] - pts[i-1][1]) / pts[i-1][1])
        except Exception:
            pass
        return m

    us_m = y_daily("%5EGSPC")
    vx_m = y_daily("%5EINDIAVIX")
    us_days = sorted(us_m.keys())
    us_prev = {d: next((us_m[u][1] for u in reversed(us_days) if u < d), None) for d in s_nd}
    vx_days = sorted(vx_m.keys())
    vx_prev = {d: next((vx_m[v][0] for v in reversed(vx_days) if v < d), None) for d in s_nd}

    def run_flt(day_flt=None, sig_flt=None):
        active, done_d, cur_d = {}, set(), None
        tk = wins = cur_ls = max_ls = 0
        p1 = 0.0
        for dt in all_dts:
            day = dt.strftime("%Y-%m-%d")
            if day < "2025-01-01" or day > "2025-12-31": continue
            if day != cur_d: cur_d = day; done_d.clear()
            tm = dt.strftime("%H:%M")
            for nm, (lot, _, rows, bdt) in data.items():
                row = bdt.get(dt)
                if not row: continue
                k, h, l, c, e10, e50, e200, adx = row
                if nm in active:
                    tr = active[nm]; rk, ent = tr["risk"], tr["ent"]
                    hi_r, lo_r, cl_r = ((h-ent)/rk, (l-ent)/rk, (c-ent)/rk) if tr["sig"]=="CE" else ((ent-l)/rk, (ent-h)/rk, (ent-c)/rk)
                    ex_r = None
                    if lo_r <= tr["sl_r"]: ex_r = tr["sl_r"]
                    else:
                        if hi_r >= 2.0: tr["sl_r"] = max(tr["sl_r"], float(int(hi_r - 1)))
                        elif hi_r >= 1.0: tr["sl_r"] = max(tr["sl_r"], 0.0)
                        if tm >= "15:20": ex_r = cl_r
                    if ex_r is not None:
                        bars = max(1, k - tr["ek"])
                        pnl = (ex_r * rk * 0.35 * lot) - (bars * 0.15 * lot) - 55.0
                        tk += 1; p1 += pnl
                        if pnl > 0: wins += 1; cur_ls = 0
                        else: cur_ls += 1; max_ls = max(max_ls, cur_ls)
                        del active[nm]
                if nm in active or nm in done_d or k < 205: continue
                if day_flt and not day_flt(day): continue
                if not any(a <= tm <= b for a, b in wl) or adx < 14.0: continue
                prow = bdt.get(rows[k - 1][0])
                if not prow: continue
                pe10, pe50 = prow[4], prow[5]
                sig = "CE" if (pe10 <= pe50 and e10 > e50 and c > e200) else ("PE" if (pe10 >= pe50 and e10 < e50 and c < e200) else None)
                if not sig: continue
                if sig_flt and not sig_flt(day, sig): continue
                sl = min(rows[x][2] for x in range(k-5, k+1)) if sig=="CE" else max(rows[x][1] for x in range(k-5, k+1))
                rk = abs(c - sl)
                if rk <= 0 or rk / c < 0.0005: continue
                rk = min(rk, c * 0.0025)
                done_d.add(nm)
                active[nm] = {"sig": sig, "ent": c, "risk": rk, "ek": k, "sl_r": -1.0}
        wr = (wins * 100.0 / tk) if tk else 0.0
        return tk, wr, max_ls, p1

    def run_sahil(mode):
        active, done_d, cur_d = {}, set(), None
        tk = wins = cur_ls = max_ls = 0
        p1 = 0.0
        for dt in all_dts:
            day = dt.strftime("%Y-%m-%d")
            if day < "2026-01-01" or day > "2026-12-31": continue
            if day != cur_d: cur_d = day; done_d.clear()
            tm = dt.strftime("%H:%M")
            for nm, (lot, _, rows, bdt) in data.items():
                row = bdt.get(dt)
                if not row: continue
                k, h, l, c, e10, e50, e200, adx = row
                if nm in active:
                    tr = active[nm]; rk, ent = tr["risk"], tr["ent"]
                    hi_r, lo_r, cl_r = ((h-ent)/rk, (l-ent)/rk, (c-ent)/rk) if tr["sig"]=="CE" else ((ent-l)/rk, (ent-h)/rk, (ent-c)/rk)
                    ex_r = None
                    if lo_r <= tr["sl_r"]: ex_r = tr["sl_r"]
                    else:
                        if hi_r >= 2.0: tr["sl_r"] = max(tr["sl_r"], float(int(hi_r - 1)))
                        elif hi_r >= 1.0: tr["sl_r"] = max(tr["sl_r"], 0.0)
                        if tm >= "15:20": ex_r = cl_r
                    if ex_r is not None:
                        bars = max(1, k - tr["ek"])
                        pnl = (ex_r * rk * 0.35 * lot) - (bars * 0.15 * lot) - 55.0
                        tk += 1; p1 += pnl
                        if pnl > 0: wins += 1; cur_ls = 0
                        else: cur_ls += 1; max_ls = max(max_ls, cur_ls)
                        del active[nm]
                if nm in active or nm in done_d or k < 205: continue
                sig = sl = None
                if mode == "BASE":
                    if not any(a <= tm <= b for a, b in wl) or adx < 14.0: continue
                    prow = bdt.get(rows[k - 1][0])
                    if not prow: continue
                    pe10, pe50 = prow[4], prow[5]
                    sig = "CE" if (pe10 <= pe50 and e10 > e50 and c > e200) else ("PE" if (pe10 >= pe50 and e10 < e50 and c < e200) else None)
                    if sig:
                        sl = min(rows[x][2] for x in range(k-5, k+1)) if sig=="CE" else max(rows[x][1] for x in range(k-5, k+1))
                elif mode in ("SL_HUNT", "SL_HUNT_200"):
                    if tm < "09:25" or tm > "14:45": continue
                    sw_h = max(rows[x][1] for x in range(k-15, k))
                    sw_l = min(rows[x][2] for x in range(k-15, k))
                    midp = (h + l) * 0.5
                    if h > sw_h and c < sw_h and c < midp:
                        if mode == "SL_HUNT" or c < e200:
                            sig, sl = "PE", h + c * 0.0003
                    elif l < sw_l and c > sw_l and c > midp:
                        if mode == "SL_HUNT" or c > e200:
                            sig, sl = "CE", l - c * 0.0003
                elif mode == "FIB":
                    if tm < "09:30" or tm > "14:45": continue
                    hi = max(rows[x][1] for x in range(k-20, k))
                    lo = min(rows[x][2] for x in range(k-20, k))
                    rng = hi - lo
                    if rng < c * 0.0015: continue
                    midp = (h + l) * 0.5
                    if e10 > e50 and c > e200:
                        f50, f618, f786 = hi - 0.50*rng, hi - 0.618*rng, hi - 0.786*rng
                        if l <= f50 and l >= f786 and c > midp and c >= f618:
                            sig, sl = "CE", f786
                    elif e10 < e50 and c < e200:
                        f50, f618, f786 = lo + 0.50*rng, lo + 0.618*rng, lo + 0.786*rng
                        if h >= f50 and h <= f786 and c < midp and c <= f618:
                            sig, sl = "PE", f786
                if not sig: continue
                rk = abs(c - sl)
                if rk <= 0 or rk / c < 0.0005: continue
                rk = min(rk, c * 0.0025)
                done_d.add(nm)
                active[nm] = {"sig": sig, "ent": c, "risk": rk, "ek": k, "sl_r": -1.0}
        wr = (wins * 100.0 / tk) if tk else 0.0
        return tk, wr, max_ls, p1

    d26 = [d for d in all_dts if d.strftime("%Y-%m-%d") >= "2026-01-01"]
    rng_s = f"{d26[0].strftime('%m-%d')}..{d26[-1].strftime('%m-%d')}" if d26 else "EMPTY"
    out = [f"<b>YEAR 2026: SAHIL vs BASE ({rng_s})</b>"]
    for lbl, m in [
        ("1) BASE LIVE (ADX 14+)", "BASE"),
        ("2) SAHIL: SL HUNTING (5m)", "SL_HUNT"),
        ("3) SAHIL: SL HUNT + EMA200", "SL_HUNT_200"),
        ("4) SAHIL: FIB 0.5-0.618", "FIB"),
    ]:
        tk, wr, mls, p1 = run_sahil(m)
        out.append(f"\n<b>{lbl}</b>\nT:{tk} | W:{wr:.0f}% | MaxSL:{mls} | 1L:₹{p1:+,.0f}")
    return "\n".join(out)
