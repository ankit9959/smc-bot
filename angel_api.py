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

    def fetch_26(nm):
        nonlocal jwt
        tok = IDX_TOKS.get(nm)
        if not tok:
            return []
        exch = "BSE" if nm == "SENSEX" else "NSE"
        cur = datetime(2025, 12, 1, 9, 15, tzinfo=IST)
        end = datetime(2026, 12, 16, 15, 30, tzinfo=IST)
        rows, seen = [], set()
        while cur < end:
            nxt = min(cur + timedelta(days=28), end)
            p = {
                "exchange": exch,
                "symboltoken": tok,
                "interval": "FIVE_MINUTE",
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
            time.sleep(0.35)
            cur = nxt + timedelta(days=1)
        rows.sort(key=lambda z: z[0])
        return rows

    def supertrend(rows, length=100, factor=2.0):
        n = len(rows)
        if n < length + 5:
            return [0] * n
        trs = [rows[0][1] - rows[0][2]]
        for i in range(1, n):
            _, h, l, _ = rows[i]
            pc = rows[i - 1][3]
            trs.append(max(h - l, abs(h - pc), abs(l - pc)))
        atrs = [0.0] * n
        atrs[length - 1] = sum(trs[:length]) / length
        for i in range(length, n):
            atrs[i] = (atrs[i - 1] * (length - 1) + trs[i]) / length
        fub, flb, dirs = [0.0] * n, [0.0] * n, [1] * n
        for i in range(length - 1, n):
            _, h, l, c = rows[i]
            hl2 = (h + l) * 0.5
            bub = hl2 + factor * atrs[i]
            blb = hl2 - factor * atrs[i]
            if i == length - 1:
                fub[i], flb[i] = bub, blb
                dirs[i] = 1 if c >= hl2 else -1
            else:
                pc = rows[i - 1][3]
                fub[i] = bub if (bub < fub[i - 1] or pc > fub[i - 1]) else fub[i - 1]
                flb[i] = blb if (blb > flb[i - 1] or pc < flb[i - 1]) else flb[i - 1]
                if dirs[i - 1] == 1:
                    dirs[i] = -1 if c < flb[i] else 1
                else:
                    dirs[i] = 1 if c > fub[i] else -1
        return dirs

    idx_data = []
    for nm, lot in [("NIFTY 50", 65), ("BANKNIFTY", 30), ("FINNIFTY", 65), ("SENSEX", 20)]:
        r = fetch_26(nm)
        if r:
            idx_data.append((nm, lot, r, supertrend(r, 100, 2.0)))

    def sim_st(nm, lot, rows, dirs, mode, tgt_r=3.0):
        all_r = []
        tot_pnl = 0.0
        wins = sls = 0
        cur_d = None
        sig_cnt = real_cnt = 0
        pend = None
        pos = None
        v_pos = None
        v_sl_hit = False
        t1_hit = False

        def rec_real(ex_r, bars, p_obj):
            nonlocal tot_pnl, wins, sls
            pnl = (ex_r * p_obj["rk"] * 0.35 * lot) - (bars * 0.15 * lot) - 55.0
            tot_pnl += pnl
            all_r.append(p_obj["max_r"])
            if pnl > 0: wins += 1
            if ex_r < 0: sls += 1

        for k in range(105, len(rows)):
            dt, h, l, c = rows[k]
            day = dt.strftime("%Y-%m-%d")
            tm = dt.strftime("%H:%M")
            if day != cur_d:
                if pos is not None and cur_d >= "2026-01-01":
                    cl_r = (rows[k-1][3] - pos["ent"])/pos["rk"] if pos["sig"]=="CE" else (pos["ent"] - rows[k-1][3])/pos["rk"]
                    ex_r = tgt_r if pos["max_r"] >= tgt_r else (0.0 if pos["be"] else cl_r)
                    rec_real(ex_r, max(1, k - pos["ek"]), pos)
                cur_d = day
                sig_cnt = real_cnt = 0
                pend = pos = v_pos = None
                v_sl_hit = t1_hit = False

            if day < "2026-01-01" or day > "2026-12-16":
                continue

            if v_pos is not None:
                ent, rk, sig = v_pos["ent"], v_pos["rk"], v_pos["sig"]
                hi_r, lo_r = ((h - ent)/rk, (l - ent)/rk) if sig=="CE" else ((ent - l)/rk, (ent - h)/rk)
                sl_lvl = 0.0 if v_pos["be"] else -1.0
                if lo_r <= sl_lvl:
                    if sl_lvl < 0: v_sl_hit = True
                    v_pos = None
                elif hi_r >= tgt_r:
                    v_pos = None
                else:
                    if hi_r >= 1.0: v_pos["be"] = True
                    if tm >= "15:20": v_pos = None

            if pos is not None:
                ent, rk, sig = pos["ent"], pos["rk"], pos["sig"]
                hi_r, lo_r, cl_r = ((h-ent)/rk, (l-ent)/rk, (c-ent)/rk) if sig=="CE" else ((ent-l)/rk, (ent-h)/rk, (ent-c)/rk)
                pos["max_r"] = max(pos["max_r"], hi_r)
                sl_lvl = 0.0 if pos["be"] else -1.0
                ex_r = None
                if lo_r <= sl_lvl: ex_r = sl_lvl
                elif hi_r >= tgt_r:
                    ex_r = tgt_r
                    if pos["snum"] == 1: t1_hit = True
                else:
                    if hi_r >= 1.0: pos["be"] = True
                    if tm >= "15:20": ex_r = cl_r
                if ex_r is not None:
                    rec_real(ex_r, max(1, k - pos["ek"]), pos)
                    pos = None

            if pos is None and v_pos is None and pend is not None:
                psig, pent, psl = pend
                if (h >= pent) if psig == "CE" else (l <= pent):
                    rk = abs(pent - psl)
                    if rk > 0:
                        sig_cnt += 1
                        take_real = False
                        if mode == "BASE":
                            take_real = (real_cnt < 2)
                        elif mode == "WAIT1_SL2":
                            if sig_cnt == 1:
                                v_pos = {"sig": psig, "ent": pent, "rk": rk, "be": False}
                                hi_r, lo_r = ((h-pent)/rk, (l-pent)/rk) if psig=="CE" else ((pent-l)/rk, (pent-h)/rk)
                                if lo_r <= -1.0:
                                    v_sl_hit = True; v_pos = None
                                elif hi_r >= tgt_r:
                                    v_pos = None
                                elif hi_r >= 1.0:
                                    v_pos["be"] = True
                            elif sig_cnt == 2 and v_sl_hit and real_cnt == 0:
                                take_real = True
                        elif mode == "TGT1_SKIP2_3":
                            if sig_cnt == 1:
                                take_real = True
                            elif sig_cnt == 2 and not t1_hit and real_cnt < 2:
                                take_real = True
                            elif sig_cnt == 3 and t1_hit and real_cnt < 2:
                                take_real = True

                        if take_real:
                            real_cnt += 1
                            pos = {"sig": psig, "ent": pent, "rk": rk, "max_r": 0.0, "be": False, "ek": k, "snum": sig_cnt}
                            hi_r, lo_r = ((h-pent)/rk, (l-pent)/rk) if psig=="CE" else ((pent-l)/rk, (pent-h)/rk)
                            pos["max_r"] = max(0.0, hi_r)
                            if lo_r <= -1.0:
                                rec_real(-1.0, 1, pos); pos = None
                            elif hi_r >= tgt_r:
                                if sig_cnt == 1: t1_hit = True
                                rec_real(tgt_r, 1, pos); pos = None
                            elif hi_r >= 1.0:
                                pos["be"] = True
                    pend = None

            if pos is None and v_pos is None and "09:20" <= tm <= "15:10":
                if dirs[k] != dirs[k - 1]:
                    pend = ("CE", h, l) if dirs[k] == 1 else ("PE", l, h)

        return len(all_r), wins, sls, all_r, tot_pnl

    out = ["<b>2026 SUPERTREND (100,2) | 3 TESTS</b>"]
    out.append("\n<b>1) 1:1 / 1:2 / 1:3 COUNTS (BASE)</b>")
    for nm, lot, r, d in idx_data:
        t, w, s, ar, p3 = sim_st(nm, lot, r, d, "BASE", 3.0)
        _, _, _, _, p2 = sim_st(nm, lot, r, d, "BASE", 2.0)
        c1 = sum(1 for x in ar if x >= 1.0)
        c2 = sum(1 for x in ar if x >= 2.0)
        c3 = sum(1 for x in ar if x >= 3.0)
        out.append(f"<b>{nm}</b>: T:{t} SL:{s} | 1:1({c1}) 1:2({c2}) 1:3({c3}) | 1:2:₹{p2:+,.0f} | 1:3:₹{p3:+,.0f}")

    for title, md in [
        ("\n<b>2) WAIT 1st -> 2nd ONLY IF 1st SL (1:3)</b>", "WAIT1_SL2"),
        ("\n<b>3) 1st TGT HIT -> SKIP 2nd, ENTER 3rd (1:3)</b>", "TGT1_SKIP2_3"),
    ]:
        out.append(title)
        gt = gw = gs = 0
        gp = 0.0
        for nm, lot, r, d in idx_data:
            t, w, s, _, pnl = sim_st(nm, lot, r, d, md, 3.0)
            gt += t; gw += w; gs += s; gp += pnl
            wr = (w * 100.0 / t) if t else 0.0
            out.append(f"{nm}: T:{t} W:{wr:.0f}% SL:{s} | ₹{pnl:+,.0f}")
        gwr = (gw * 100.0 / gt) if gt else 0.0
        out.append(f"<b>ALL 4 TOT: T:{gt} W:{gwr:.0f}% SL:{gs} | 1L:₹{gp:+,.0f}</b>")

    return "\n".join(out)
