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
        return float(d.get("availablecash") or d.get("net") or 0)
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
    _scrip["rows"] = [x for x in raw if x.get("exch_seg") == "NFO" and x.get("instrumenttype") == "OPTIDX" and x.get("name") in ("NIFTY", "BANKNIFTY", "FINNIFTY")]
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
        r = requests.post(LTP_URL, headers=_hdr(ak, jwt), json={"exchange": "NFO", "tradingsymbol": sym, "symboltoken": str(tok)}, proxies=px, timeout=10).json()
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
        "transactiontype": side, "exchange": "NFO", "ordertype": "LIMIT",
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
            q = requests.post(f"{BASE}/rest/secure/angelbroking/market/v1/quote/", headers=_hdr(ak, jwt), json={"mode": "FULL", "exchangeTokens": {"NFO": [c[2] for c in cands]}}, proxies=px, timeout=12).json()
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

    for k in range(0, 11):
        st = atm + k * step if opt_type == "CE" else atm - k * step
        if st not in by_str: continue
        sym, tok, lot = by_str[st]
        ltp = get_ltp(sym, tok)
        if ltp and min_p <= ltp <= max_p: return sym, tok, lot, ltp
    return None, None, None, None

CANDLE_URL = f"{BASE}/rest/secure/angelbroking/historical/v1/getCandleData"
IDX_TOKS = {"BANKNIFTY": "99926009", "FINNIFTY": "99926037", "NIFTY 50": "99926000"}

def get_5m_candles(idx_name):
    tok = IDX_TOKS.get(idx_name)
    if not tok: return None
    ak, _, _, _, px = _cfg()
    jwt, _ = ensure_login()
    if not jwt: return None
    now = datetime.now(IST)
    payload = {
        "exchange": "NSE", "symboltoken": tok, "interval": "FIVE_MINUTE",
        "fromdate": (now - timedelta(days=25)).strftime("%Y-%m-%d 09:15"),
        "todate": now.strftime("%Y-%m-%d %H:%M"),
    }
    try:
        r = requests.post(CANDLE_URL, headers=_hdr(ak, jwt), json=payload, proxies=px, timeout=12).json()
        rows = r.get("data") or []
        if len(rows) < 210: return None
        return [{"t": int(datetime.fromisoformat(x[0]).timestamp()), "h": float(x[2]), "l": float(x[3]), "c": float(x[4])} for x in rows]
    except Exception:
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
    idxs = [("BANKNIFTY", 30, 8250.0), ("FINNIFTY", 60, 8250.0), ("NIFTY 50", 65, 8125.0)]
    raw_d = {}
    for name, lot, cost1 in idxs:
        time.sleep(1.0)
        rows = fetch_1y_5m(name)
        n = len(rows)
        e8, e10, e13, e34, e50, adx_v, pdi_v, ndi_v, wr_v, kc_hi, kc_lo, tenk, kij, mean_d = [0.0]*n, [0.0]*n, [0.0]*n, [0.0]*n, [0.0]*n, [0.0]*n, [0.0]*n, [0.0]*n, [-50.0]*n, [0.0]*n, [0.0]*n, [0.0]*n, [0.0]*n, [0.0]*n
        v8 = v10 = v13 = v34 = v50 = v20 = None
        atr = psm = nsm = adx = 0.0
        cur_d, d_sum, d_cnt = None, 0.0, 0
        for k, (dt, h, l, c, e9, e21, e200) in enumerate(rows):
            v8 = c if v8 is None else c*(2/9) + v8*(7/9)
            v10 = c if v10 is None else c*(2/11) + v10*(9/11)
            v13 = c if v13 is None else c*(2/14) + v13*(12/14)
            v20 = c if v20 is None else c*(2/21) + v20*(19/21)
            v34 = c if v34 is None else c*(2/35) + v34*(33/35)
            v50 = c if v50 is None else c*(2/51) + v50*(49/51)
            e8[k], e10[k], e13[k], e34[k], e50[k] = v8, v10, v13, v34, v50
            if dt.date() != cur_d:
                cur_d, d_sum, d_cnt = dt.date(), 0.0, 0
            d_sum += (h + l + c) / 3.0; d_cnt += 1
            mean_d[k] = d_sum / d_cnt
            if k >= 14:
                hh = max(rows[j][1] for j in range(k-13, k+1))
                ll = min(rows[j][2] for j in range(k-13, k+1))
                wr_v[k] = -100.0*(hh - c)/(hh - ll) if hh > ll else -50.0
            if k >= 26:
                tenk[k] = (max(rows[j][1] for j in range(k-8, k+1)) + min(rows[j][2] for j in range(k-8, k+1))) / 2.0
                kij[k] = (max(rows[j][1] for j in range(k-25, k+1)) + min(rows[j][2] for j in range(k-25, k+1))) / 2.0
            if k > 0:
                _, ph, pl, pc = rows[k-1][:4]
                tr = max(h - l, abs(h - pc), abs(l - pc))
                up, dn = h - ph, pl - l
                pdm = up if (up > dn and up > 0) else 0.0
                ndm = dn if (dn > up and dn > 0) else 0.0
                atr = atr*(13/14) + tr/14
                psm = psm*(13/14) + pdm/14
                nsm = nsm*(13/14) + ndm/14
                pdi = (100*psm/atr) if atr > 0 else 0.0
                ndi = (100*nsm/atr) if atr > 0 else 0.0
                dx = (100*abs(pdi-ndi)/(pdi+ndi)) if (pdi+ndi) > 0 else 0.0
                adx = adx*(13/14) + dx/14
                adx_v[k], pdi_v[k], ndi_v[k] = adx, pdi, ndi
                kc_hi[k], kc_lo[k] = v20 + 1.5*atr, v20 - 1.5*atr
        raw_d[name] = (lot, cost1, rows, e8, e10, e13, e34, e50, adx_v, pdi_v, ndi_v, wr_v, kc_hi, kc_lo, tenk, kij, mean_d)

    engines = ["COMBO9/21", "10/50EMA", "8/34Fib", "13/34Fib", "Ichimoku", "Keltner", "Will%R", "DMI+Mean", "Mean200", "9:15Brk", "2:20Setup", "PinBar21", "3Candle"]
    trig_cache = {eng: [] for eng in engines}
    for name, (lot, cost1, rows, e8, e10, e13, e34, e50, adx_v, pdi_v, ndi_v, wr_v, kc_hi, kc_lo, tenk, kij, mean_d) in raw_d.items():
        n = len(rows)
        first_hl, b220 = {}, {}
        for i in range(250, n - 1):
            dt, hi, lo, c, e9, e21, e200 = rows[i]
            day, hm = dt.date(), dt.strftime("%H:%M")
            if hm == "09:15": first_hl[day] = (hi, lo)
            if hm == "14:15": b220[day] = (hi, lo)
            if not ("09:20" <= hm <= "14:30"): continue
            pdt, ph, pl, pc, p9, p21, pe200 = rows[i-1]
            sigs = {}
            if p9 <= p21 and e9 > e21 and c > e200: sigs["COMBO9/21"] = "CE"
            elif p9 >= p21 and e9 < e21 and c < e200: sigs["COMBO9/21"] = "PE"
            if e10[i] > e50[i] and e10[i-1] <= e50[i-1] and c > e200: sigs["10/50EMA"] = "CE"
            elif e10[i] < e50[i] and e10[i-1] >= e50[i-1] and c < e200: sigs["10/50EMA"] = "PE"
            if e8[i] > e34[i] and e8[i-1] <= e34[i-1] and c > e200: sigs["8/34Fib"] = "CE"
            elif e8[i] < e34[i] and e8[i-1] >= e34[i-1] and c < e200: sigs["8/34Fib"] = "PE"
            if e13[i] > e34[i] and e13[i-1] <= e34[i-1] and c > e200: sigs["13/34Fib"] = "CE"
            elif e13[i] < e34[i] and e13[i-1] >= e34[i-1] and c < e200: sigs["13/34Fib"] = "PE"
            if tenk[i] > kij[i] and tenk[i-1] <= kij[i-1] and c > e200: sigs["Ichimoku"] = "CE"
            elif tenk[i] < kij[i] and tenk[i-1] >= kij[i-1] and c < e200: sigs["Ichimoku"] = "PE"
            if c > kc_hi[i] and pc <= kc_hi[i-1] and c > e200: sigs["Keltner"] = "CE"
            elif c < kc_lo[i] and pc >= kc_lo[i-1] and c < e200: sigs["Keltner"] = "PE"
            if wr_v[i] > -80 and wr_v[i-1] <= -80 and c > e200: sigs["Will%R"] = "CE"
            elif wr_v[i] < -20 and wr_v[i-1] >= -20 and c < e200: sigs["Will%R"] = "PE"
            if pdi_v[i] > ndi_v[i] and pdi_v[i-1] <= ndi_v[i-1] and c > mean_d[i]: sigs["DMI+Mean"] = "CE"
            elif ndi_v[i] > pdi_v[i] and ndi_v[i-1] <= pdi_v[i-1] and c < mean_d[i]: sigs["DMI+Mean"] = "PE"
            if c > mean_d[i] and pc <= mean_d[i-1] and c > e200: sigs["Mean200"] = "CE"
            elif c < mean_d[i] and pc >= mean_d[i-1] and c < e200: sigs["Mean200"] = "PE"
            if day in first_hl:
                fh, fl = first_hl[day]
                if c > fh and pc <= fh and c > e200: sigs["9:15Brk"] = "CE"
                elif c < fl and pc >= fl and c < e200: sigs["9:15Brk"] = "PE"
            if day in b220 and hm >= "14:20":
                bh, bl = b220[day]
                if c > bh and c > e200: sigs["2:20Setup"] = "CE"
                elif c < bl and c < e200: sigs["2:20Setup"] = "PE"
            rng_c = max(1e-6, hi - lo)
            if c > e200 and lo <= e21 and c > e9 and (min(rows[i][3], rows[i-1][3]) - lo)/rng_c > 0.5: sigs["PinBar21"] = "CE"
            elif c < e200 and hi >= e21 and c < e9 and (hi - max(rows[i][3], rows[i-1][3]))/rng_c > 0.5: sigs["PinBar21"] = "PE"
            if c > pc > rows[i-2][3] > rows[i-3][3] and c > e200: sigs["3Candle"] = "CE"
            elif c < pc < rows[i-2][3] < rows[i-3][3] and c < e200: sigs["3Candle"] = "PE"
            if not sigs: continue
            for eng, sig in sigs.items():
                sl = min(rows[j][2] for j in range(i-5, i+1)) if sig == "CE" else max(rows[j][1] for j in range(i-5, i+1))
                risk = abs(c - sl)
                if risk <= 0 or risk / c < 0.0005 or risk / c > 0.01: continue
                sl_r, res_r, ex_dt, end_j = -1.0, 0.0, dt, i
                for j in range(i+1, n):
                    dtj, hj, lj, cj = rows[j][:4]
                    if dtj.date() != day: break
                    end_j, ex_dt = j, dtj
                    lo_r = ((lj - c) if sig == "CE" else (c - hj)) / risk
                    hi_r = ((hj - c) if sig == "CE" else (c - lj)) / risk
                    cl_r = ((cj - c) if sig == "CE" else (c - cj)) / risk
                    if lo_r <= sl_r: res_r = sl_r; break
                    if hi_r >= 1.0: sl_r = max(sl_r, float(int(hi_r) - 1))
                    if hi_r >= 1.5: sl_r = max(sl_r, 0.5)
                    if dtj.strftime("%H:%M") >= "15:15": res_r = cl_r; break
                pnl1 = (res_r * risk * 0.35 * lot) - ((end_j - i) * 0.15 * lot)
                trig_cache[eng].append((dt, ex_dt, name, cost1, pnl1, adx_v[i], hm, dt.weekday(), day))

    win_opts = [("2Win", lambda hm: ("09:20" <= hm <= "10:30") or ("13:30" <= hm <= "14:30")),
                ("Morn", lambda hm: "09:20" <= hm <= "11:30"),
                ("Full", lambda hm: "09:20" <= hm <= "14:30")]
    def eval_all(only_ni):
        res = []
        for eng in engines:
            for adx_m in (0.0, 22.0):
                for w_lbl, w_fn in win_opts:
                    for d_lbl, d_tup in (("TWF", (1,2,4)), ("5D", (0,1,2,3,4))):
                        done_d, sel = {}, []
                        for dt, ex_dt, nm, cost1, pnl1, av, hm, wd, day in trig_cache[eng]:
                            if only_ni and nm != "NIFTY 50": continue
                            if av < adx_m or wd not in d_tup or not w_fn(hm): continue
                            if (nm, day) in done_d: continue
                            done_d[(nm, day)] = True
                            sel.append((dt, ex_dt, nm, cost1, pnl1))
                        sel.sort(key=lambda x: (x[0], x[2]))
                        bal, add, low, tk, wins, act = 15000.0, 0.0, 15000.0, 0, 0, []
                        for ed, xd, nm, cost1, pnl1 in sel:
                            act_n = []
                            for ax, am, ap in act:
                                if ax <= ed:
                                    bal += ap; low = min(low, bal)
                                    if bal < 15000.0: top = 15000.0 - bal; bal += top; add += top
                                else: act_n.append((ax, am, ap))
                            act = act_n
                            free = bal - sum(x[1] for x in act)
                            if free < cost1: continue
                            lots = min(max(1, int(bal // 20000.0)), int(free // cost1))
                            net = (pnl1 * lots) - (55.0 + 10.0 * (lots - 1))
                            tk += 1
                            if net > 0: wins += 1
                            act.append((xd, lots * cost1, net))
                        for _, _, ap in act:
                            bal += ap; low = min(low, bal)
                            if bal < 15000.0: top = 15000.0 - bal; bal += top; add += top
                        res.append((bal - (15000.0 + add), (wins*100/tk) if tk else 0, tk, low, f"{eng} | ADX>={int(adx_m)} | {w_lbl} | {d_lbl}"))
        res.sort(reverse=True)
        return res[:8]

    out = ["<b>156 MORE YT STRATEGIES (Total 312+!)</b>", "\n<b>TOP 8: ONLY NIFTY 50</b>"]
    for i, (np, wr, tk, lo, lbl) in enumerate(eval_all(True), 1):
        out.append(f"{i}) {lbl}\n   T:{tk} Win:{wr:.0f}% Low:₹{lo:,.0f} <b>₹{np:+,.0f}</b>")
    out.append("\n<b>TOP 8: ALL 3 (BA+FI+NI)</b>")
    for i, (np, wr, tk, lo, lbl) in enumerate(eval_all(False), 1):
        out.append(f"{i}) {lbl}\n   T:{tk} Win:{wr:.0f}% Low:₹{lo:,.0f} <b>₹{np:+,.0f}</b>")
    return "\n".join(out)
