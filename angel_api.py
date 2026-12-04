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
    for k in range(0, 11):
        st = atm + k * step if opt_type == "CE" else atm - k * step
        if st in by_str:
            sym, tok, lot = by_str[st]
            cands.append((st, sym, str(tok), lot))
        if len(cands) >= 50: break

    # Bulk Quote (FULL) for Live Volume + LTP in 1 fast call
    ak, _, _, _, px = _cfg()
    jwt, _ = ensure_login()
    if jwt and cands:
        try:
            q = requests.post(f"{BASE}/rest/secure/angelbroking/market/v1/quote/", headers=_hdr(ak, jwt), json={"mode": "FULL", "exchangeTokens": {"NFO": [c[2] for c in cands]}}, proxies=px, timeout=12).json()
            qmap = {str(d.get("symbolToken")): (float(d.get("ltp") or 0), float(d.get("tradeVolume") or 0)) for d in ((q.get("data") or {}).get("fetched") or [])}
            in_rng, best_fb = [], None
            for st, sym, tok, lot in cands:
                ltp, vol = qmap.get(tok, (0.0, 0.0))
                if ltp <= 0: continue
                dist = abs(st - atm) / atm
                if min_p <= ltp <= max_p:
                    in_rng.append((vol, -abs(ltp - mid), 0, sym, tok, lot, ltp))
                else:
                    fb = (1 if dist <= 0.03 else 0, -abs(ltp - mid), vol, sym, tok, lot, ltp)
                    if best_fb is None or fb > best_fb: best_fb = fb
            if in_rng:
                in_rng.sort(reverse=True)
                _, _, _, sym, tok, lot, ltp = in_rng[0]
                return sym, tok, lot, ltp
            if best_fb:
                return best_fb[3], best_fb[4], best_fb[5], best_fb[6]
        except Exception: pass

    # Fallback to individual LTP if Quote API fails
    best = None
    for rng in (range(0, 15), range(-1, -11, -1)):
        for k in rng:
            st = atm + k * step if opt_type == "CE" else atm - k * step
            if st not in by_str: continue
            sym, tok, lot = by_str[st]
            ltp = get_ltp(sym, tok)
            if not ltp: continue
            if min_p <= ltp <= max_p: return sym, tok, lot, ltp
            diff = abs(ltp - mid)
            if best is None or diff < best[0]: best = (diff, sym, tok, lot, ltp)
            if k >= 0 and ltp < min_p * 0.7: break
            if k < 0 and ltp > max_p * 1.3: break
    return (best[1], best[2], best[3], best[4]) if best else (None, None, None, None)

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
    import math
    rows = fetch_1y_5m("NIFTY 50")
    n, lot, cost1 = len(rows), 65, 8125.0

    def calc_adx(r_list):
        m = len(r_list)
        av = [0.0]*m
        atr = psm = nsm = adx = 0.0
        for k in range(1, m):
            h, l, c = r_list[k][1], r_list[k][2], r_list[k][3]
            ph, pl, pc = r_list[k-1][1], r_list[k-1][2], r_list[k-1][3]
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
            av[k] = adx
        return av

    adx5 = calc_adx(rows)

    # Precompute daily PDH/PDL and 15m ORB
    by_d = {}
    for dt, h, l, c, *_ in rows:
        d = dt.date()
        if d not in by_d: by_d[d] = [h, l]
        else: by_d[d][0] = max(by_d[d][0], h); by_d[d][1] = min(by_d[d][1], l)
    ds = sorted(by_d.keys())
    pdhl = {ds[k]: (by_d[ds[k-1]][0], by_d[ds[k-1]][1]) for k in range(1, len(ds))}

    # Build 15m candles
    r15 = []
    for k in range(0, n - 2, 3):
        chunk = rows[k:k+3]
        if chunk[0][0].date() != chunk[-1][0].date(): continue
        r15.append([chunk[0][0], max(x[1] for x in chunk), min(x[2] for x in chunk), chunk[-1][3]])
    e9_15 = e21_15 = e200_15 = None
    for x in r15:
        c = x[3]
        e9_15 = c if e9_15 is None else c * 0.2 + e9_15 * 0.8
        e21_15 = c if e21_15 is None else c * (2/22) + e21_15 * (20/22)
        e200_15 = c if e200_15 is None else c * (2/201) + e200_15 * (199/201)
        x.extend([e9_15, e21_15, e200_15])
    adx15 = calc_adx(r15)

    # BB width on 5m
    bb_hi, bb_lo, bbw = [0.0]*n, [0.0]*n, [1.0]*n
    for k in range(20, n):
        cl20 = [rows[j][3] for j in range(k-19, k+1)]
        mn = sum(cl20) / 20.0
        sd = math.sqrt(sum((v - mn)**2 for v in cl20) / 20.0)
        bb_hi[k], bb_lo[k] = mn + 2*sd, mn - 2*sd
        bbw[k] = (4*sd / mn) if mn > 0 else 1.0

    def sim_evs(lbl, evs):
        def run(comp):
            bal, add, low, tk, wins, by_m = 14622.0, 0.0, 14622.0, 0, 0, {}
            for ym, p1 in evs:
                by_m.setdefault(ym, 0.0)
                lots = min(max(1, int(bal // 8000.0)), int(bal // cost1)) if comp else 1
                if lots <= 0: lots = 1
                net = (p1 * lots) - (55.0 + 10.0 * (lots - 1))
                bal += net; low = min(low, bal); by_m[ym] += net; tk += 1
                if net > 0: wins += 1
                if bal < 8500.0: top = 14622.0 - bal; bal += top; add += top
            pm = sum(1 for v in by_m.values() if v > 0)
            nm_c = sum(1 for v in by_m.values() if v <= 0)
            wr = (wins * 100 / tk) if tk else 0
            return tk, wr, pm, nm_c, add, low, bal, bal - (14622.0 + add)
        t1, w1, _, _, a1, l1, _, net1 = run(False)
        tc, wc, pc, nc, ac, lc, fc, netc = run(True)
        return f"<b>{lbl}</b>\n1L: T:{t1} Win:{w1:.0f}% | Low:₹{l1:,.0f} | <b>₹{net1:+,.0f}</b>\n8k/L: {pc}W/{nc}L | Add:₹{ac:,.0f} | Final:₹{fc:,.0f} | <b>Net:₹{netc:+,.0f}</b>"

    def run_5m(mode):
        evs, done, orb = [], set(), {}
        for i in range(250, n - 1):
            dt, hi, lo, c, e9, e21, e200 = rows[i]
            day, hm = dt.date(), dt.strftime("%H:%M")
            if "09:15" <= hm <= "09:25":
                if day not in orb: orb[day] = [hi, lo]
                else: orb[day][0] = max(orb[day][0], hi); orb[day][1] = min(orb[day][1], lo)
                continue
            if day in done or not ("09:30" <= hm <= "14:30") or adx5[i] < 22.0: continue
            sig = None
            if mode == "pdh":
                if day not in pdhl: continue
                ph, pl = pdhl[day]
                pc = rows[i-1][3]
                if c > ph and pc <= ph and c > e200: sig = "CE"
                elif c < pl and pc >= pl and c < e200: sig = "PE"
            elif mode == "orb":
                if day not in orb: continue
                oh, ol = orb[day]
                if c > oh and c > e200: sig = "CE"
                elif c < ol and c < e200: sig = "PE"
            elif mode == "bb":
                min_w = min(bbw[j] for j in range(i-20, i))
                if bbw[i-1] <= min_w * 1.15:
                    if c > bb_hi[i] and c > e200: sig = "CE"
                    elif c < bb_lo[i] and c < e200: sig = "PE"
            if not sig: continue
            ent = c
            sl = min(rows[j][2] for j in range(i-5, i+1)) if sig == "CE" else max(rows[j][1] for j in range(i-5, i+1))
            risk = abs(ent - sl)
            if risk <= 0 or risk / ent < 0.0005 or risk / ent > 0.01: continue
            sl_r, res_r, end_j = -1.0, 0.0, i
            for j in range(i+1, n):
                dtj, hj, lj, cj = rows[j][:4]
                if dtj.date() != day: break
                end_j = j
                lo_r = ((lj - ent) if sig == "CE" else (ent - hj)) / risk
                hi_r = ((hj - ent) if sig == "CE" else (ent - lj)) / risk
                cl_r = ((cj - ent) if sig == "CE" else (ent - cj)) / risk
                if lo_r <= sl_r: res_r = sl_r; break
                if hi_r >= 1.0: sl_r = max(sl_r, float(int(hi_r) - 1))
                if hi_r >= 1.5: sl_r = max(sl_r, 0.5)
                if dtj.strftime("%H:%M") >= "15:15": res_r = cl_r; break
            evs.append((dt.strftime("%Y-%m"), (res_r * risk * 0.35 * lot) - ((end_j - i) * 0.15 * lot)))
            done.add(day)
        return evs

    # 15m COMBO
    evs15, done15 = [], set()
    for i in range(210, len(r15) - 1):
        dt, hi, lo, c, e9, e21, e200 = r15[i]
        day, hm = dt.date(), dt.strftime("%H:%M")
        if day in done15 or not ("09:15" <= hm <= "14:30") or adx15[i] < 22.0: continue
        p9, p21 = r15[i-1][4], r15[i-1][5]
        sig = "CE" if (p9 <= p21 and e9 > e21 and c > e200) else ("PE" if (p9 >= p21 and e9 < e21 and c < e200) else None)
        if not sig: continue
        ent = c
        sl = min(r15[j][2] for j in range(i-3, i+1)) if sig == "CE" else max(r15[j][1] for j in range(i-3, i+1))
        risk = abs(ent - sl)
        if risk <= 0 or risk / ent < 0.0005 or risk / ent > 0.01: continue
        sl_r, res_r, end_j = -1.0, 0.0, i
        for j in range(i+1, len(r15)):
            dtj, hj, lj, cj = r15[j][:4]
            if dtj.date() != day: break
            end_j = j
            lo_r = ((lj - ent) if sig == "CE" else (ent - hj)) / risk
            hi_r = ((hj - ent) if sig == "CE" else (ent - lj)) / risk
            cl_r = ((cj - ent) if sig == "CE" else (ent - cj)) / risk
            if lo_r <= sl_r: res_r = sl_r; break
            if hi_r >= 1.0: sl_r = max(sl_r, float(int(hi_r) - 1))
            if hi_r >= 1.5: sl_r = max(sl_r, 0.5)
            if dtj.strftime("%H:%M") >= "15:15": res_r = cl_r; break
        evs15.append((dt.strftime("%Y-%m"), (res_r * risk * 0.35 * lot) - ((end_j - i) * 0.45 * lot)))
        done15.add(day)

    return f"<b>1Y NIFTY PRO SETUPS ({n}c | 8k/L)</b>\n\n" + "\n\n".join([
        sim_evs("1) 15m COMBO (5D, ADX>=22)", evs15),
        sim_evs("2) PDH/PDL Break + 200EMA + ADX>=22", run_5m("pdh")),
        sim_evs("3) 15m ORB + 200EMA + ADX>=22", run_5m("orb")),
        sim_evs("4) BB Squeeze + 200EMA + ADX>=22", run_5m("bb")),
    ])
