import bisect, time, requests
from collections import deque
from datetime import datetime, timedelta, timezone
import angel_api

IST = timezone(timedelta(hours=5, minutes=30))
MARKETS = [
    ("NIFTY 50", "NSE", "99926000", 65),
    ("SENSEX", "BSE", "99919000", 20),
]
PAGE_SIZE = 35
MIN_PROFIT = 10000.0
THETA_PER_BAR = 0.09
CHARGES = 55.0
DELTA = 0.35
RRS = tuple(range(1, 11))  # 1:1 .. 1:10 (no trailing)
SL_MODES = ("LV", "2C", "1C")
CANDLE_URL = "https://apiconnect.angelone.in/rest/secure/angelbroking/historical/v1/getCandleData"

# 6 official Angel One native intervals (NO 1m)
TF_ORDER = ("3m", "5m", "15m", "30m", "1H", "1D")
TF_META = {
    # (angel_interval, chunk_days, bar_seconds, theta_mult, min_days_expected)
    "3m":  ("THREE_MINUTE",   20,  180,   1.0,  220),
    "5m":  ("FIVE_MINUTE",    30,  300,   1.67, 220),
    "15m": ("FIFTEEN_MINUTE", 60,  900,   5.0,  220),
    "30m": ("THIRTY_MINUTE",  90,  1800,  10.0, 220),
    "1H":  ("ONE_HOUR",       120, 3600,  20.0, 220),
    "1D":  ("ONE_DAY",        365, 86400, 125.0, 220),
}
LTF_LIST = ("3m", "5m", "15m", "30m", "1H")
HTF_LIST = ("NONE", "5m", "15m", "30m", "1H", "1D")
TF_RANK = {t: i for i, t in enumerate(TF_ORDER)}

MODES = ("SWP", "FVG", "OB", "BOS", "CH", "ORB", "PDL")
MODE_TITLES = {
    "SWP": "Liquidity Sweep (+ FVG)",
    "FVG": "Fair Value Gap (Retest/Cont)",
    "OB":  "Order Block (Retest/Break)",
    "BOS": "Break of Structure (+ OB)",
    "CH":  "CHoCH (+ FVG/OB)",
    "ORB": "Opening Range Breakout",
    "PDL": "Prev Day High/Low (PDH/PDL)",
}
BIAS_TYPES = ("STR", "EMA", "MOM")

# Bounded LRU-ish cache for Render 512MB RAM safety: keep up to 4 (year, tf) entries
_TF_CACHE = {}
_TF_ORDER_USED = []


def _log(msg):
    print(f"[pa_mtf] {msg}", flush=True)


def _bar(pct):
    pct = max(0, min(100, int(pct)))
    fill = pct // 10
    return ("#" * fill) + ("-" * (10 - fill)) + f" {pct}%"


def _parse_ts_sec(ts_str):
    # Angel One format: "2026-01-05T09:15:00+05:30" or "2026-01-05 09:15"
    y = int(ts_str[0:4])
    mo = int(ts_str[5:7])
    d = int(ts_str[8:10])
    if len(ts_str) >= 16 and ts_str[10] in ("T", " "):
        hh = int(ts_str[11:13])
        mm = int(ts_str[14:16])
    else:
        hh, mm = 0, 0
    return int(datetime(y, mo, d, hh, mm, tzinfo=IST).timestamp())


def _cache_put(year, tf, val):
    key = (year, tf)
    if key in _TF_CACHE:
        _TF_CACHE[key] = val
        if key in _TF_ORDER_USED:
            _TF_ORDER_USED.remove(key)
        _TF_ORDER_USED.append(key)
        return
    # Always keep 1D (tiny) and cap total heavy intraday TFs to 4
    while len(_TF_ORDER_USED) >= 4:
        old_k = _TF_ORDER_USED.pop(0)
        _TF_CACHE.pop(old_k, None)
    _TF_CACHE[key] = val
    _TF_ORDER_USED.append(key)


def _fetch_tf(year, tf, prog=None):
    key = (year, tf)
    if key in _TF_CACHE:
        return _TF_CACHE[key]

    import os
    interval, chunk_days, bar_sec, theta_mult, min_days = TF_META[tf]
    # Extra warmup for HTF EMA20 / Swings
    warm_days = 90 if tf == "1D" else 20
    start_dt = datetime(year - 1, 12, 15, 9, 15, tzinfo=IST) - timedelta(days=warm_days - 17)
    now_ist = datetime.now(IST)
    end_dt = min(datetime(year, 12, 31, 15, 30, tzinfo=IST), now_ist)
    yr_prefix = f"{year}-01-01"

    ak = os.environ.get("ANGEL_API_KEY", "").strip()
    px_str = os.environ.get("STATIC_PROXY_URL", "").strip()
    px_d = {"http": px_str, "https": px_str} if px_str else None
    url = getattr(angel_api, "CANDLE_URL", CANDLE_URL)

    rl = angel_api.ensure_login(force=True)
    jwt = rl[0] if isinstance(rl, (tuple, list)) else (rl if isinstance(rl, str) else getattr(angel_api, "_jwt", ""))
    hdr = angel_api._hdr(ak, str(jwt or ""))

    loaded = {}
    audit = []
    all_ok = True
    for nm, exch, tok, lot in MARKETS:
        _log(f"Loading {year} {tf} {nm} ({interval})...")
        if prog:
            prog(f"Loading {year} {tf}: {nm}...")
        raw_map = {}
        missed_bodies = []
        last_err = ""
        if nm != "NIFTY 50":
            time.sleep(2.0)
        cur = start_dt
        est_chunks = max(1, (end_dt - start_dt).days // chunk_days + 1)
        c_done = 0
        while cur < end_dt:
            nxt = min(cur + timedelta(days=chunk_days), end_dt)
            c_done += 1
            if prog:
                m_base = 0 if nm == "NIFTY 50" else 50
                pct = m_base + int(50 * min(c_done, est_chunks) / est_chunks)
                prog(f"Loading {year} {tf}: {nm}\n{_bar(pct)} ({c_done}/{est_chunks})")
            body = {
                "exchange": exch,
                "symboltoken": tok,
                "interval": interval,
                "fromdate": cur.strftime("%Y-%m-%d 09:15"),
                "todate": nxt.strftime("%Y-%m-%d 15:30"),
            }
            chunk_ok = False
            for att in range(6):
                try:
                    r = requests.post(url, headers=hdr, json=body, proxies=px_d, timeout=22).json()
                    d_arr = r.get("data") or []
                    if d_arr:
                        for x in d_arr:
                            raw_map[x[0]] = x
                        chunk_ok = True
                        break
                    last_err = str(r.get("message") or r.get("errorcode") or r)[:80]
                    if "Invalid" in last_err or "Token" in last_err:
                        rl2 = angel_api.ensure_login(force=True)
                        jwt = rl2[0] if isinstance(rl2, (tuple, list)) else (rl2 if isinstance(rl2, str) else getattr(angel_api, "_jwt", jwt))
                        hdr = angel_api._hdr(ak, str(jwt))
                except Exception as ex:
                    last_err = str(ex)[:80]
                time.sleep(1.5 + att * 0.8)
            if not chunk_ok:
                missed_bodies.append(dict(body))
                _log(f"MISS1 {tf} {nm} {body['fromdate']}..{body['todate']} | {last_err}")
            time.sleep(0.55)
            cur = nxt + timedelta(days=1)

        still_missed = 0
        if missed_bodies:
            _log(f"Retrying {len(missed_bodies)} missed {tf} chunks for {nm}...")
            time.sleep(4.0)
            rl3 = angel_api.ensure_login(force=True)
            jwt = rl3[0] if isinstance(rl3, (tuple, list)) else (rl3 if isinstance(rl3, str) else getattr(angel_api, "_jwt", jwt))
            hdr = angel_api._hdr(ak, str(jwt))
            for mb in missed_bodies:
                ok2 = False
                for att in range(5):
                    try:
                        r = requests.post(url, headers=hdr, json=mb, proxies=px_d, timeout=25).json()
                        d_arr = r.get("data") or []
                        if d_arr:
                            for x in d_arr:
                                raw_map[x[0]] = x
                            ok2 = True
                            _log(f"RECOVERED {tf} {nm} {mb['fromdate']}..{mb['todate']}")
                            break
                        last_err = str(r.get("message") or r.get("errorcode") or r)[:80]
                    except Exception as ex:
                        last_err = str(ex)[:80]
                    time.sleep(2.5 + att * 1.0)
                if not ok2:
                    still_missed += 1
                    all_ok = False
                    _log(f"MISS2 {tf} {nm} {mb['fromdate']}..{mb['todate']} | {last_err}")
                time.sleep(1.0)

        rows = [raw_map[k] for k in sorted(raw_map.keys())]
        if not rows:
            all_ok = False
        days = set()
        os_, hs, ls, cs, mins_a, ts_open = [], [], [], [], [], []
        d_strs = [r[0][:10] for r in rows]
        in_win = []
        for idx, r in enumerate(rows):
            d_s = d_strs[idx]
            days.add(d_s)
            os_.append(float(r[1]))
            hs.append(float(r[2]))
            ls.append(float(r[3]))
            cs.append(float(r[4]))
            t_sec = _parse_ts_sec(r[0])
            ts_open.append(t_sec)
            if tf == "1D":
                mm = 930
                ok_time = False
            else:
                mm = int(r[0][11:13]) * 60 + int(r[0][14:16])
                ok_time = (560 <= mm <= 630) or (810 <= mm <= 870)
            mins_a.append(mm)
            in_win.append(ok_time and d_s >= yr_prefix)

        n = len(rows)
        if len(days) < min_days:
            all_ok = False
        day_start = [0] * n
        day_end = [0] * n
        pdh = [0.0] * n
        pdl = [0.0] * n
        prev_h = 0.0
        prev_l = 0.0
        i = 0
        while i < n:
            k = i
            cur_d = d_strs[i]
            dh = hs[i]
            dl = ls[i]
            while k + 1 < n and d_strs[k + 1] == cur_d:
                k += 1
                if hs[k] > dh: dh = hs[k]
                if ls[k] < dl: dl = ls[k]
            for m in range(i, k + 1):
                day_start[m] = i
                day_end[m] = k
                pdh[m] = prev_h
                pdl[m] = prev_l
            prev_h = dh
            prev_l = dl
            i = k + 1

        # Exact completion timestamps for zero-lookahead HTF lookup
        if tf == "1D":
            ts_close = [t + 86399 for t in ts_open]  # completed after end of day
        else:
            ts_close = [t + bar_sec for t in ts_open]

        first_d = d_strs[0] if d_strs else "-"
        last_d = d_strs[-1] if d_strs else "-"
        extra = f" | ERR: {last_err}" if (n == 0 and last_err) else ""
        audit.append(f"{tf} {nm}: {len(days)}d | {n}b | {first_d}..{last_d} | MISS:{still_missed}{extra}")
        _log(f"Loaded {tf} {nm}: {len(days)}d | {n}b | MISS:{still_missed}{extra}")
        loaded[nm] = (lot, theta_mult, os_, hs, ls, cs, mins_a, day_start, day_end, in_win, pdh, pdl, ts_open, ts_close, {})

    val = (loaded, audit)
    if all_ok:
        _cache_put(year, tf, val)
    return val


def _swings(hs, ls, span):
    n = len(hs)
    sh, sl = [], []
    if n < 2 * span + 1:
        return sh, sl
    for p in range(span, n - span):
        ph, pl = hs[p], ls[p]
        ok_h = True
        ok_l = True
        for k in range(p - span, p + span + 1):
            if k == p:
                continue
            if hs[k] >= ph: ok_h = False
            if ls[k] <= pl: ok_l = False
            if not (ok_h or ok_l): break
        if ok_h: sh.append((p + span, ph))
        if ok_l: sl.append((p + span, pl))
    return sh, sl


def _compute_htf_bias(htf_loaded):
    """Precompute STR (swing BOS/CHoCH), EMA (close vs EMA20), and MOM (candle color) per HTF bar."""
    out = {}
    for nm, _, _, _ in MARKETS:
        mkt = htf_loaded[nm]
        os_, hs, ls, cs, ts_close = mkt[2], mkt[3], mkt[4], mkt[5], mkt[13]
        n = len(cs)
        # MOM: candle color
        mom = [1 if cs[i] > os_[i] else (-1 if cs[i] < os_[i] else 0) for i in range(n)]
        # EMA20
        ema_b = [0] * n
        if n > 0:
            k = 2.0 / 21.0
            e = cs[0]
            for i in range(n):
                e = cs[i] * k + e * (1.0 - k)
                ema_b[i] = 1 if cs[i] > e else (-1 if cs[i] < e else 0)
        # STR: confirmed swing trend (span=2 on HTF)
        sh, sl = _swings(hs, ls, 2)
        ih = il = 0
        last_sh = last_sl = None
        sh_b = sl_b = False
        tr = 0
        str_b = [0] * n
        for i in range(n):
            while ih < len(sh) and sh[ih][0] <= i:
                last_sh = sh[ih][1]; sh_b = False; ih += 1
            while il < len(sl) and sl[il][0] <= i:
                last_sl = sl[il][1]; sl_b = False; il += 1
            if last_sh is not None and not sh_b and cs[i] > last_sh:
                sh_b = True; tr = 1
            elif last_sl is not None and not sl_b and cs[i] < last_sl:
                sl_b = True; tr = -1
            str_b[i] = tr
        out[nm] = (ts_close, {"STR": str_b, "EMA": ema_b, "MOM": mom})
    return out


def _align_htf(ltf_ts_open, htf_ts_close, htf_arr):
    """For each LTF bar, return value from latest COMPLETED HTF bar (htf_close <= ltf_open)."""
    res = [0] * len(ltf_ts_open)
    for i, t in enumerate(ltf_ts_open):
        idx = bisect.bisect_right(htf_ts_close, t) - 1
        if idx >= 0:
            res[i] = htf_arr[idx]
    return res


def _sim_rr(entry, sl_raw, is_long, i, de, cs, hs, ls, lot, theta_mult):
    min_rk = entry * 0.0005
    max_rk = entry * 0.0016
    rk = (entry - sl_raw) if is_long else (sl_raw - entry)
    if rk < min_rk:
        return None
    if rk > max_rk:
        rk = max_rk
    sl = (entry - rk) if is_long else (entry + rk)
    n_rr = len(RRS)
    eod_r = ((cs[de] - entry) / rk) if is_long else ((entry - cs[de]) / rk)
    eod_held = de - i
    tgts = [(entry + rr * rk) if is_long else (entry - rr * rk) for rr in RRS]
    done = [False] * n_rr
    ex_rs = [eod_r] * n_rr
    ex_bs = [eod_held] * n_rr
    rem = n_rr
    if is_long:
        for m in range(i + 1, de + 1):
            if ls[m] <= sl:
                hm = m - i
                for ri in range(n_rr):
                    if not done[ri]:
                        ex_rs[ri] = -1.0; ex_bs[ri] = hm
                break
            h_m = hs[m]
            for ri in range(n_rr):
                if not done[ri] and h_m >= tgts[ri]:
                    done[ri] = True; ex_rs[ri] = float(RRS[ri]); ex_bs[ri] = m - i; rem -= 1
            if rem == 0: break
    else:
        for m in range(i + 1, de + 1):
            if hs[m] >= sl:
                hm = m - i
                for ri in range(n_rr):
                    if not done[ri]:
                        ex_rs[ri] = -1.0; ex_bs[ri] = hm
                break
            l_m = ls[m]
            for ri in range(n_rr):
                if not done[ri] and l_m <= tgts[ri]:
                    done[ri] = True; ex_rs[ri] = float(RRS[ri]); ex_bs[ri] = m - i; rem -= 1
            if rem == 0: break
    scale = rk * DELTA * lot
    t_lot = THETA_PER_BAR * theta_mult * lot
    ex_ps = [ex_rs[ri] * scale - ex_bs[ri] * t_lot - CHARGES for ri in range(n_rr)]
    return ex_rs, ex_ps


def _get_sim(mkt, is_long, entry_i, lv_price, sl_i):
    lot, theta_mult, _, hs, ls, cs, _, _, day_end, _, _, _, _, _, sim_cache = mkt
    de = day_end[entry_i]
    if entry_i >= de:
        return None
    if sl_i == 0:
        sl_raw = lv_price
        key = (is_long, entry_i, 0, round(lv_price, 2))
    elif sl_i == 1:
        if entry_i < 1: return None
        sl_raw = (ls[entry_i - 1] if ls[entry_i - 1] < ls[entry_i] else ls[entry_i]) if is_long else (hs[entry_i - 1] if hs[entry_i - 1] > hs[entry_i] else hs[entry_i])
        key = (is_long, entry_i, 1, 0.0)
    else:
        sl_raw = ls[entry_i] if is_long else hs[entry_i]
        key = (is_long, entry_i, 2, 0.0)
    if key in sim_cache:
        return sim_cache[key]
    out = _sim_rr(cs[entry_i], sl_raw, is_long, entry_i, de, cs, hs, ls, lot, theta_mult)
    sim_cache[key] = out
    return out


def _eval_signals(label, sigs_map, loaded, winners, htf_tag="NONE", aligned_bias=None):
    if not any(sigs_map.values()):
        return 0
    n_rr = len(RRS)
    best_tot = -1e18
    best_sl_i = best_rr_i = best_tr = 0
    best_r = 0.0
    best_sims = {}

    for sl_i in range(len(SL_MODES)):
        t_sums = [0.0] * n_rr
        r_sums = [0.0] * n_rr
        tr_cnt = 0
        taken_sims = {}
        for nm, _, _, _ in MARKETS:
            raw_sigs = sigs_map.get(nm)
            if not raw_sigs:
                continue
            mkt = loaded[nm]
            day_end = mkt[8]
            bias_arr = aligned_bias[nm] if aligned_bias is not None else None
            busy = -1
            tk = []
            for entry_i, is_l, lv_p in raw_sigs:
                if entry_i <= busy:
                    continue
                if bias_arr is not None:
                    b = bias_arr[entry_i]
                    if is_l and b != 1: continue
                    if (not is_l) and b != -1: continue
                sim = _get_sim(mkt, is_l, entry_i, lv_p, sl_i)
                if sim is None:
                    continue
                busy = day_end[entry_i]
                tr_cnt += 1
                rs, ps = sim
                tk.append(ps)
                for ri in range(n_rr):
                    t_sums[ri] += ps[ri]
                    r_sums[ri] += rs[ri]
            taken_sims[nm] = tk
        if tr_cnt == 0:
            continue
        for ri in range(n_rr):
            if t_sums[ri] > best_tot:
                best_tot = t_sums[ri]
                best_sl_i = sl_i
                best_rr_i = ri
                best_r = r_sums[ri]
                best_tr = tr_cnt
                best_sims = taken_sims

    if best_tot >= MIN_PROFIT:
        dd_all = 0.0
        for tk in best_sims.values():
            eq = pk = dd = 0.0
            for ps in tk:
                eq += ps[best_rr_i]
                if eq > pk: pk = eq
                elif pk - eq > dd: dd = pk - eq
            dd_all += dd
        winners.append((best_tot, best_r, best_tr, dd_all, label, htf_tag, SL_MODES[best_sl_i], RRS[best_rr_i]))
    return 1


def _build_signals(mode, loaded):
    """Build list of (label, sigs_map) for the requested clean SMC/PA mode."""
    items = []
    if mode == "SWP":
        lbs = (5, 8, 10, 12, 15, 20, 30, 40, 60)
        fvg_ws = (0, 2, 3, 5)
        fvg_gs = (0.0, 0.0002, 0.0005)
        rejs = ("A", "C", "W4", "W5")
        fvg_map, wk_map = {}, {}
        for nm, _, _, _ in MARKETS:
            m = loaded[nm]
            os_, hs, ls, cs = m[2], m[3], m[4], m[5]
            n = len(cs)
            bf = [0.0]*n; sf = [0.0]*n; bw = [0.0]*n; sw = [0.0]*n; ig = [False]*n; ir = [False]*n
            for i in range(n):
                if i >= 2:
                    if ls[i] > hs[i - 2]: bf[i] = (ls[i] - hs[i - 2]) / cs[i]
                    if hs[i] < ls[i - 2]: sf[i] = (ls[i - 2] - hs[i]) / cs[i]
                rng = hs[i] - ls[i]
                ig[i] = cs[i] > os_[i]; ir[i] = cs[i] < os_[i]
                if rng > 0.0:
                    bw[i] = (min(os_[i], cs[i]) - ls[i]) / rng
                    sw[i] = (hs[i] - max(os_[i], cs[i])) / rng
            fvg_map[nm] = (bf, sf); wk_map[nm] = (bw, sw, ig, ir)
        for lb in lbs:
            ev_map = {}
            for nm, _, _, _ in MARKETS:
                m = loaded[nm]
                hs, ls, cs = m[3], m[4], m[5]
                bw, sw, ig, ir = wk_map[nm]
                dq_min, dq_max = deque(), deque()
                bev, sev = [], []
                for j in range(len(cs)):
                    if j >= lb:
                        p_min = ls[dq_min[0]]; p_max = hs[dq_max[0]]
                        if ls[j] < p_min and cs[j] > p_min:
                            rm = 1 | (2 if ig[j] else 0) | (4 if bw[j] >= 0.40 else 0) | (8 if bw[j] >= 0.50 else 0)
                            bev.append((j, ls[j], rm))
                        if hs[j] > p_max and cs[j] < p_max:
                            rm = 1 | (2 if ir[j] else 0) | (4 if sw[j] >= 0.40 else 0) | (8 if sw[j] >= 0.50 else 0)
                            sev.append((j, hs[j], rm))
                    cut = j - lb + 1
                    while dq_min and dq_min[0] < cut: dq_min.popleft()
                    while dq_min and ls[dq_min[-1]] >= ls[j]: dq_min.pop()
                    dq_min.append(j)
                    while dq_max and dq_max[0] < cut: dq_max.popleft()
                    while dq_max and hs[dq_max[-1]] <= hs[j]: dq_max.pop()
                    dq_max.append(j)
                ev_map[nm] = (bev, sev)
            for r_i, rc in enumerate(rejs):
                rb = 1 << r_i
                for w in fvg_ws:
                    for g in ((0.0,) if w == 0 else fvg_gs):
                        sm = {}
                        for nm, _, _, _ in MARKETS:
                            de, iw = loaded[nm][8], loaded[nm][9]
                            bf, sf = fvg_map[nm]; bev, sev = ev_map[nm]
                            sigs = []
                            if w == 0:
                                for j, sp, rm in bev:
                                    if (rm & rb) and iw[j] and j < de[j]: sigs.append((j, True, sp))
                                for j, sp, rm in sev:
                                    if (rm & rb) and iw[j] and j < de[j]: sigs.append((j, False, sp))
                            else:
                                for j, sp, rm in bev:
                                    if not (rm & rb): continue
                                    for k in range(j, min(de[j] - 1, j + w) + 1):
                                        if bf[k] >= g and iw[k]: sigs.append((k, True, sp)); break
                                for j, sp, rm in sev:
                                    if not (rm & rb): continue
                                    for k in range(j, min(de[j] - 1, j + w) + 1):
                                        if sf[k] >= g and iw[k]: sigs.append((k, False, sp)); break
                            if sigs: sigs.sort(key=lambda x: x[0])
                            sm[nm] = sigs
                        lbl = f"SWP N{lb} {'NOFVG' if w == 0 else f'W{w}G{g*100:.2f}'} {rc}"
                        items.append((lbl, sm))

    elif mode == "FVG":
        for g in (0.0001, 0.0002, 0.0003, 0.0005, 0.0008, 0.0010, 0.0015):
            for em in ("CONT", "RET"):
                for wt in ((0,) if em == "CONT" else (3, 5, 8, 12, 20)):
                    sm = {}
                    for nm, _, _, _ in MARKETS:
                        m = loaded[nm]
                        hs, ls, cs, de, iw = m[3], m[4], m[5], m[8], m[9]
                        sigs = []
                        for i in range(2, len(cs)):
                            c_i = cs[i]
                            if ls[i] > hs[i - 2] and (ls[i] - hs[i - 2]) / c_i >= g:
                                if em == "CONT":
                                    if iw[i] and i < de[i]: sigs.append((i, True, ls[i - 1]))
                                else:
                                    zhi, zlo = ls[i], hs[i - 2]
                                    for k in range(i + 1, min(de[i] - 1, i + wt) + 1):
                                        if ls[k] <= zhi and cs[k] >= zlo:
                                            if iw[k]: sigs.append((k, True, zlo))
                                            break
                            elif hs[i] < ls[i - 2] and (ls[i - 2] - hs[i]) / c_i >= g:
                                if em == "CONT":
                                    if iw[i] and i < de[i]: sigs.append((i, False, hs[i - 1]))
                                else:
                                    zlo, zhi = hs[i], ls[i - 2]
                                    for k in range(i + 1, min(de[i] - 1, i + wt) + 1):
                                        if hs[k] >= zlo and cs[k] <= zhi:
                                            if iw[k]: sigs.append((k, False, zhi))
                                            break
                        if sigs: sigs.sort(key=lambda x: x[0])
                        sm[nm] = sigs
                    items.append((f"FVG {em} G{g*100:.2f}" + ("" if em == "CONT" else f" W{wt}"), sm))

    elif mode == "OB":
        for imp in (0.0008, 0.0010, 0.0015, 0.0020, 0.0025, 0.0030):
            for em in ("RET", "BRK"):
                for wt in ((0,) if em == "BRK" else (5, 10, 15, 25, 40)):
                    sm = {}
                    for nm, _, _, _ in MARKETS:
                        m = loaded[nm]
                        os_, hs, ls, cs, de, iw = m[2], m[3], m[4], m[5], m[8], m[9]
                        sigs = []
                        for i in range(1, len(cs)):
                            bm = (cs[i] - os_[i]) / cs[i]
                            if bm >= imp and cs[i - 1] < os_[i - 1]:
                                lo, hi = ls[i - 1], hs[i - 1]
                                if em == "BRK":
                                    if iw[i] and i < de[i]: sigs.append((i, True, lo))
                                else:
                                    for k in range(i + 1, min(de[i] - 1, i + wt) + 1):
                                        if ls[k] <= hi and cs[k] >= lo:
                                            if iw[k]: sigs.append((k, True, lo))
                                            break
                            elif bm <= -imp and cs[i - 1] > os_[i - 1]:
                                lo, hi = ls[i - 1], hs[i - 1]
                                if em == "BRK":
                                    if iw[i] and i < de[i]: sigs.append((i, False, hi))
                                else:
                                    for k in range(i + 1, min(de[i] - 1, i + wt) + 1):
                                        if hs[k] >= lo and cs[k] <= hi:
                                            if iw[k]: sigs.append((k, False, hi))
                                            break
                        if sigs: sigs.sort(key=lambda x: x[0])
                        sm[nm] = sigs
                    items.append((f"OB {em} I{imp*100:.2f}" + ("" if em == "BRK" else f" W{wt}"), sm))

    elif mode in ("BOS", "CH"):
        fvg_opts = (0, 3, 5) if mode == "CH" else (0,)
        for span in (2, 3, 4, 5, 6, 8, 10, 12, 15):
            raw_map = {}
            for nm, _, _, _ in MARKETS:
                m = loaded[nm]
                hs, ls, cs = m[3], m[4], m[5]
                sh, sl = _swings(hs, ls, span)
                ih = il = tr = 0; lsh = lsl = None; shb = slb = False; evs = []
                for i in range(len(cs)):
                    while ih < len(sh) and sh[ih][0] <= i: lsh = sh[ih][1]; shb = False; ih += 1
                    while il < len(sl) and sl[il][0] <= i: lsl = sl[il][1]; slb = False; il += 1
                    if lsh is not None and not shb and cs[i] > lsh:
                        shb = True
                        if (mode == "BOS" and tr >= 0) or (mode == "CH" and tr == -1):
                            evs.append((i, True, lsl if lsl is not None else ls[i]))
                        tr = 1
                    elif lsl is not None and not slb and cs[i] < lsl:
                        slb = True
                        if (mode == "BOS" and tr <= 0) or (mode == "CH" and tr == 1):
                            evs.append((i, False, lsh if lsh is not None else hs[i]))
                        tr = -1
                raw_map[nm] = evs
            for fw in fvg_opts:
                for uob in (False, True):
                    sm = {}
                    for nm, _, _, _ in MARKETS:
                        m = loaded[nm]
                        os_, hs, ls, cs, de, iw = m[2], m[3], m[4], m[5], m[8], m[9]
                        sigs = []
                        for i, isl, lvp in raw_map[nm]:
                            if i >= de[i]: continue
                            if uob:
                                obi = i - 1
                                for bk in range(i - 1, max(0, i - 6), -1):
                                    if (isl and cs[bk] < os_[bk]) or ((not isl) and cs[bk] > os_[bk]):
                                        obi = bk; break
                                lvp = ls[obi] if isl else hs[obi]
                            if fw == 0:
                                if iw[i]: sigs.append((i, isl, lvp))
                            else:
                                for k in range(i, min(de[i] - 1, i + fw) + 1):
                                    okf = (k >= 2 and ls[k] > hs[k - 2]) if isl else (k >= 2 and hs[k] < ls[k - 2])
                                    if okf and iw[k]: sigs.append((k, isl, lvp)); break
                        if sigs: sigs.sort(key=lambda x: x[0])
                        sm[nm] = sigs
                    items.append((f"{mode} S{span}" + ("+OB" if uob else "") + ("" if fw == 0 else f"+F{fw}"), sm))

    elif mode == "ORB":
        for em in (570, 585, 600, 615):
            for om in ("BRK", "RET"):
                for buf in (0.0, 0.0002, 0.0005):
                    sm = {}
                    for nm, _, _, _ in MARKETS:
                        m = loaded[nm]
                        hs, ls, cs, mins_a, ds_a, de_a, iw = m[3], m[4], m[5], m[6], m[7], m[8], m[9]
                        sigs = []; i = 0; n = len(cs)
                        while i < n:
                            ds, de = ds_a[i], de_a[i]
                            rh, rl = -1e18, 1e18
                            for k in range(ds, de + 1):
                                if mins_a[k] < em:
                                    if hs[k] > rh: rh = hs[k]
                                    if ls[k] < rl: rl = ls[k]
                            if rh > rl and rh > 0:
                                bd = 0
                                for k in range(ds, de):
                                    if mins_a[k] < em: continue
                                    if bd == 0:
                                        if cs[k] > rh * (1.0 + buf):
                                            if om == "BRK" and iw[k]: sigs.append((k, True, rl)); break
                                            bd = 1
                                        elif cs[k] < rl * (1.0 - buf):
                                            if om == "BRK" and iw[k]: sigs.append((k, False, rh)); break
                                            bd = -1
                                    else:
                                        if bd == 1 and ls[k] <= rh and cs[k] >= rh:
                                            if iw[k]: sigs.append((k, True, ls[k])); break
                                        elif bd == -1 and hs[k] >= rl and cs[k] <= rl:
                                            if iw[k]: sigs.append((k, False, hs[k])); break
                            i = de + 1
                        sm[nm] = sigs
                    items.append((f"ORB {em-555}m {om} B{buf*100:.2f}", sm))

    else:  # PDL
        for pm in ("BRK", "REJ"):
            for buf in (0.0, 0.0002, 0.0005, 0.0008):
                sm = {}
                for nm, _, _, _ in MARKETS:
                    m = loaded[nm]
                    hs, ls, cs, de, iw, pdh, pdl = m[3], m[4], m[5], m[8], m[9], m[10], m[11]
                    sigs = []
                    for i in range(1, len(cs)):
                        ph, pl = pdh[i], pdl[i]
                        if ph <= 0 or pl <= 0 or not iw[i] or i >= de[i]: continue
                        if pm == "BRK":
                            if cs[i - 1] <= ph * (1.0 + buf) and cs[i] > ph * (1.0 + buf): sigs.append((i, True, ls[i]))
                            elif cs[i - 1] >= pl * (1.0 - buf) and cs[i] < pl * (1.0 - buf): sigs.append((i, False, hs[i]))
                        else:
                            if hs[i] > ph * (1.0 + buf) and cs[i] < ph: sigs.append((i, False, hs[i]))
                            elif ls[i] < pl * (1.0 - buf) and cs[i] > pl: sigs.append((i, True, ls[i]))
                    sm[nm] = sigs
                items.append((f"PDHL {pm} B{buf*100:.2f}", sm))
    return items


def run_mtf(mode="SWP", ltf="3m", htf="15m", year=2026, page=0, prog=None):
    if mode == "PORTFINAL":
        import pa_port_final as _pf
        return _pf.run_port_final(prog=prog)
    elif mode == "XTEST1000":
        import pa_xtest1000 as _xt
        return _xt.run_xtest_1000(prog=prog)
    elif mode == "FULL10YR":
        import pa_full10yr as _f10
        return _f10.run_full_10yr_each(start_year=year, prog=prog)
    elif mode == "AUTO10YR":
        import pa_auto10yr
        return pa_auto10yr.run_auto_10yr(prog=prog)
    if mode == "PORT10":
        import pa_port10_bt
        return pa_port10_bt.run_portfolio_10(prog=prog)
    if mode == "PORT5YR":
        import pa_port_bt
        return pa_port_bt.run_portfolio_5yr(prog=prog)
    if mode == "WF5YR":
        import pa_wf_bt
        return pa_wf_bt.run_waterfall_5yr(page=page, prog=prog)
    if mode == "FULL26":
        import pa_r23_bt
        return pa_r23_bt.run_full_2026(page=page, prog=prog)
    if mode == "XC22":
        return run_xcheck_22(page=page, prog=prog)
    if mode == "XC23":
        return run_xcheck_23(page=page, prog=prog)
    if mode == "XC24":
        return run_xcheck_24(page=page, prog=prog)
    mode = mode.upper()
    if mode == "ALL":
        return run_all_mtf(year=year, page=page, prog=prog)
    if mode == "XC":
        return run_xcheck_26_25(page=page, prog=prog)
    if mode not in MODES: mode = "SWP"
    if ltf not in LTF_LIST: ltf = "3m"
    if htf not in HTF_LIST: htf = "15m"
    # Force valid HTF > LTF (or NONE)
    if htf != "NONE" and TF_RANK[htf] <= TF_RANK[ltf]:
        htf = "NONE"
    page = max(0, int(page))

    ltf_loaded, ltf_audit = _fetch_tf(year, ltf, prog=prog)
    audit = list(ltf_audit)
    aligned_list = [("NONE", None)]  # (tag, {nm: bias_arr})

    if htf != "NONE":
        htf_loaded, htf_audit = _fetch_tf(year, htf, prog=prog)
        audit += htf_audit
        hb = _compute_htf_bias(htf_loaded)
        aligned_list = []
        for bt in BIAS_TYPES:
            amap = {}
            for nm, _, _, _ in MARKETS:
                ltf_ts_open = ltf_loaded[nm][12]
                htf_ts_close, bdict = hb[nm]
                amap[nm] = _align_htf(ltf_ts_open, htf_ts_close, bdict[bt])
            aligned_list.append((f"{htf}:{bt}", amap))

    if prog:
        prog(f"Scanning {year} {mode} (Entry:{ltf} Check:{htf})...")
    _log(f"Running {year} mode={mode} ltf={ltf} htf={htf}")
    t0 = time.time()
    sig_items = _build_signals(mode, ltf_loaded)
    winners = []
    tested = 0
    for lbl, sm in sig_items:
        for tag, amap in aligned_list:
            tested += 1
            _eval_signals(lbl, sm, ltf_loaded, winners, htf_tag=tag, aligned_bias=amap)
    dt = time.time() - t0
    winners.sort(key=lambda x: x[0], reverse=True)
    _log(f"Done {year} {mode} {ltf}/{htf}: tested={tested} winners={len(winners)} in {dt:.1f}s")

    total_w = len(winners)
    total_pg = max(1, (total_w + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(total_pg - 1, page))
    s_idx = page * PAGE_SIZE
    e_idx = min(total_w, s_idx + PAGE_SIZE)
    chunk = winners[s_idx:e_idx]

    htf_lbl = "NONE" if htf == "NONE" else f"{htf} (STR/EMA/MOM)"
    lines = [
        f"<b>{year} MTF {mode} — Entry:{ltf} | Check:{htf_lbl}</b>",
        "<b>Win: 09:20-10:30, 13:30-14:30 | SL:LV/2C/1C (Under ₹1k) | RR 1:1-1:10 | 1T/d</b>",
        f"<b>Tested: {tested} x 30 SL/RR ({dt:.1f}s) | ₹10k+: {s_idx+1 if chunk else 0}-{e_idx} of {total_w}</b>",
        "",
    ]
    lines += audit
    lines.append("")
    if not chunk:
        lines.append(f"0 setups at least ₹10,000 for {mode} ({ltf} / {htf}, {year}). Try another TF or mode.")
    else:
        for i_w, (tot, rr_sum, tr, dd, lbl, htag, sl_m, best_rr) in enumerate(chunk, s_idx + 1):
            t_str = "" if htag == "NONE" else f" [{htag}]"
            lines.append(f"{i_w}. {lbl}{t_str} | {sl_m} 1:{best_rr} | T:{tr} | {rr_sum:+.1f}R | ₹{tot:+,.0f} | DD:₹{dd:,.0f}")

    btns = []
    if page + 1 < total_pg:
        rem = total_w - e_idx
        btns.append([{"text": f"Next ({rem} more)", "callback_data": f"mtf:{mode}:{ltf}:{htf}:{year}:{page + 1}"}])
    # Mode buttons
    btns.append([{"text": ("✅" if m == mode else "") + m, "callback_data": f"mtf:{m}:{ltf}:{htf}:{year}:0"} for m in ("SWP", "FVG", "OB", "BOS")])
    btns.append([{"text": ("✅" if m == mode else "") + m, "callback_data": f"mtf:{m}:{ltf}:{htf}:{year}:0"} for m in ("CH", "ORB", "PDL")])
    # LTF (Entry TF) buttons
    btns.append([{"text": ("E:" + t if t != ltf else f"✅E:{t}"), "callback_data": f"mtf:{mode}:{t}:{htf if (htf == 'NONE' or TF_RANK[htf] > TF_RANK[t]) else 'NONE'}:{year}:0"} for t in LTF_LIST])
    # HTF (Check TF) buttons (only valid HTF > LTF, plus NONE)
    valid_htfs = ["NONE"] + [t for t in HTF_LIST[1:] if TF_RANK[t] > TF_RANK[ltf]]
    btns.append([{"text": ("C:" + ("OFF" if t == "NONE" else t) if t != htf else "✅C:" + ("OFF" if t == "NONE" else t)), "callback_data": f"mtf:{mode}:{ltf}:{t}:{year}:0"} for t in valid_htfs])
    # Year buttons
    btns.append([{"text": (f"✅{y}" if y == year else str(y)), "callback_data": f"mtf:{mode}:{ltf}:{htf}:{y}:0"} for y in (2026, 2025, 2024, 2023)])
    return "\n".join(lines), btns


_ALL_CACHE = {}

def run_all_mtf(year=2026, page=0, prog=None):
    page = max(0, int(page))
    if year in _ALL_CACHE:
        winners, audit, tested, dt = _ALL_CACHE[year]
    else:
        t0 = time.time()
        all_tfs = ("1D", "1H", "30m", "15m", "5m", "3m")
        tf_data, tf_bias, audit = {}, {}, []
        for idx_tf, tf in enumerate(all_tfs):
            if prog:
                prog(f"ALL MTF: Loading {tf} ({idx_tf+1}/6)\n{_bar(int(100 * idx_tf / 6))}")
            ld, aud = _fetch_tf(year, tf, prog=None)
            tf_data[tf] = ld
            tf_bias[tf] = _compute_htf_bias(ld)
            n_ok = "MISS:0" if all("MISS:0" in a for a in aud) else "MISS!"
            n_d = aud[0].split(":")[1].split("|")[0].strip() if aud else "?"
            audit.append(f"{tf}:{n_d}({n_ok})")
            _log(f"ALL fetched {tf}: {audit[-1]}")
        winners, tested = [], 0
        total_steps = len(LTF_LIST) * len(MODES)
        step = 0
        for ltf in LTF_LIST:
            ld = tf_data[ltf]
            lr = TF_RANK[ltf]
            htf_aligns = [("NONE", None)]
            for htf in ("5m", "15m", "30m", "1H", "1D"):
                if TF_RANK[htf] <= lr:
                    continue
                hb = tf_bias[htf]
                for bt in BIAS_TYPES:
                    amap = {nm: _align_htf(ld[nm][12], hb[nm][0], hb[nm][1][bt]) for nm, _, _, _ in MARKETS}
                    htf_aligns.append((f"{htf}:{bt}", amap))
            for mode in MODES:
                step += 1
                if prog:
                    prog(f"ALL MTF {year}: {ltf} {mode} ({step}/{total_steps})\n{_bar(int(100 * step / total_steps))}")
                _log(f"ALL scanning {year} {ltf} {mode} ({step}/{total_steps})")
                for lbl, sm in _build_signals(mode, ld):
                    fl = f"[{ltf}] {lbl}"
                    for tag, amap in htf_aligns:
                        tested += 1
                        _eval_signals(fl, sm, ld, winners, htf_tag=tag, aligned_bias=amap)
            for nm, _, _, _ in MARKETS:
                ld[nm][14].clear()
        winners.sort(key=lambda x: x[0], reverse=True)
        dt = time.time() - t0
        _ALL_CACHE.clear()
        _ALL_CACHE[year] = (winners, audit, tested, dt)
        _log(f"ALL DONE {year}: tested={tested} winners={len(winners)} in {dt:.1f}s")
    ps = 30
    total_w = len(winners)
    total_pg = max(1, (total_w + ps - 1) // ps)
    page = max(0, min(total_pg - 1, page))
    s_idx = page * ps
    e_idx = min(total_w, s_idx + ps)
    chunk = winners[s_idx:e_idx]
    lines = [
        f"<b>{year} AUTO ALL-MTF LEADERBOARD (3m-1D x 7 Rules)</b>",
        "<b>Win: 09:20-10:30, 13:30-14:30 | SL:LV/2C/1C (&lt;₹1k) | RR 1:1-1:10 | 1T/d</b>",
        f"<b>Tested: {tested} x 30 SL/RR ({dt:.1f}s) | ₹10k+: {s_idx+1 if chunk else 0}-{e_idx} of {total_w}</b>",
        " ".join(audit),
        "",
    ]
    if not chunk:
        lines.append(f"0 setups at least ₹10,000 in ALL-MTF ({year}).")
    else:
        for i_w, (tot, rr_sum, tr, dd, lbl, htag, sl_m, best_rr) in enumerate(chunk, s_idx + 1):
            t_str = "" if htag == "NONE" else f" C:{htag}"
            lines.append(f"{i_w}. {lbl}{t_str} | {sl_m} 1:{best_rr} | T:{tr} | {rr_sum:+.1f}R | ₹{tot:+,.0f} | DD:₹{dd:,.0f}")
    btns = []
    if page + 1 < total_pg:
        btns.append([{"text": f"Next ({total_w - e_idx} more)", "callback_data": f"mtf:ALL:3m:NONE:{year}:{page + 1}"}])
    btns.append([{"text": (f"✅{y}" if y == year else str(y)), "callback_data": f"mtf:ALL:3m:NONE:{y}:0"} for y in (2026, 2025, 2024, 2023)])
    btns.append([{"text": "Manual 3m/15m SWP", "callback_data": f"mtf:SWP:3m:15m:{year}:0"}])
    return "\n".join(lines), btns


_XC_CACHE = {}

def _eval_fixed(sigs_map, loaded, htf_bias_map, sl_m, rr_val):
    sl_i = SL_MODES.index(sl_m)
    rr_i = RRS.index(rr_val)
    tot = r_sum = dd_all = 0.0
    tr_cnt = 0
    for nm, _, _, _ in MARKETS:
        raw_sigs = sigs_map.get(nm)
        if not raw_sigs:
            continue
        mkt = loaded[nm]
        day_end = mkt[8]
        bias_arr = htf_bias_map[nm] if htf_bias_map is not None else None
        busy = -1
        eq = pk = dd = 0.0
        for entry_i, is_l, lv_p in raw_sigs:
            if entry_i <= busy:
                continue
            if bias_arr is not None:
                b = bias_arr[entry_i]
                if is_l and b != 1: continue
                if (not is_l) and b != -1: continue
            sim = _get_sim(mkt, is_l, entry_i, lv_p, sl_i)
            if sim is None:
                continue
            busy = day_end[entry_i]
            tr_cnt += 1
            rs, ps = sim
            p = ps[rr_i]
            tot += p; r_sum += rs[rr_i]; eq += p
            if eq > pk: pk = eq
            elif pk - eq > dd: dd = pk - eq
        dd_all += dd
    return tot, r_sum, tr_cnt, dd_all

def _send_tg_csv(fname, rows_header, rows_data, caption=""):
    import os, io, csv
    tok = os.environ.get("INDIA_TELEGRAM_TOKEN", "").strip()
    cid = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not cid:
        try:
            import smc_bot
            cid = str(getattr(smc_bot, "TELEGRAM_CHAT_ID", "")).strip()
        except Exception:
            pass
    if not tok or not cid:
        _log(f"Skip CSV ({fname}): missing token/cid")
        return False
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(rows_header)
    w.writerows(rows_data)
    data = buf.getvalue().encode("utf-8")
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{tok}/sendDocument",
            data={"chat_id": cid, "caption": caption[:900]},
            files={"document": (fname, data, "text/csv")},
            timeout=30,
        )
        _log(f"Sent CSV {fname} ({len(data)}B) status={r.status_code}")
        return r.status_code == 200
    except Exception as ex:
        _log(f"CSV err {fname}: {ex}")
        return False

def run_xcheck_26_25(page=0, prog=None):
    page = max(0, int(page))
    if "26_25" in _XC_CACHE:
        surv, audit26, audit25, n_26, dt = _XC_CACHE["26_25"]
    else:
        t0 = time.time()
        if 2026 not in _ALL_CACHE:
            run_all_mtf(year=2026, page=0, prog=prog)
        w26, audit26, _, _ = _ALL_CACHE[2026]
        n_26 = len(w26)
        _send_tg_csv(
            "mtf_2026_10k.csv",
            ["rank", "profit_2026", "R_2026", "trades_2026", "dd_2026", "setup", "check_htf", "sl_mode", "rr"],
            [[i, f"{t:.0f}", f"{r:.1f}", tr, f"{dd:.0f}", lbl, ht, slm, f"1:{rr}"]
             for i, (t, r, tr, dd, lbl, ht, slm, rr) in enumerate(w26, 1)],
            caption=f"2026 AUTO ALL-MTF: All {n_26} setups >= ₹10,000",
        )
        by_lm = {}
        for tot26, r26, tr26, dd26, flbl, htag, slm, rr in w26:
            ltf = flbl[1:flbl.index("]")]
            base_lbl = flbl[flbl.index("]") + 2:]
            mode = base_lbl.split(" ")[0]
            if mode == "PDHL": mode = "PDL"
            by_lm.setdefault((ltf, mode), []).append((base_lbl, htag, slm, rr, tot26, r26, tr26, dd26))
        _TF_CACHE.clear(); _TF_ORDER_USED.clear()
        tf_data25, tf_bias25, audit25 = {}, {}, []
        for idx_tf, tf in enumerate(("1D", "1H", "30m", "15m", "5m", "3m")):
            if prog:
                prog(f"XCHECK 26→25: Loading 2025 {tf} ({idx_tf+1}/6)\n{_bar(int(100 * idx_tf / 6))}")
            ld, aud = _fetch_tf(2025, tf, prog=None)
            tf_data25[tf] = ld
            tf_bias25[tf] = _compute_htf_bias(ld)
            n_ok = "MISS:0" if all("MISS:0" in a for a in aud) else "MISS!"
            n_d = aud[0].split(":")[1].split("|")[0].strip() if aud else "?"
            audit25.append(f"{tf}:{n_d}({n_ok})")
            _log(f"XC25 fetched {tf}: {audit25[-1]}")
        surv = []
        keys_lm = sorted(by_lm.keys())
        for s_i, (ltf, mode) in enumerate(keys_lm, 1):
            if prog:
                prog(f"XCHECK 26→25: {ltf} {mode} ({s_i}/{len(keys_lm)})\n{_bar(int(100 * s_i / len(keys_lm)))}")
            ld = tf_data25[ltf]
            sig_dict = dict(_build_signals(mode, ld))
            aligned_cache = {"NONE": None}
            for base_lbl, htag, slm, rr, tot26, r26, tr26, dd26 in by_lm[(ltf, mode)]:
                sm = sig_dict.get(base_lbl)
                if not sm: continue
                if htag not in aligned_cache:
                    htf, bt = htag.split(":")
                    hb = tf_bias25[htf]
                    aligned_cache[htag] = {nm: _align_htf(ld[nm][12], hb[nm][0], hb[nm][1][bt]) for nm, _, _, _ in MARKETS}
                tot25, r25, tr25, dd25 = _eval_fixed(sm, ld, aligned_cache[htag], slm, rr)
                if tot25 >= MIN_PROFIT:
                    surv.append((tot25 + tot26, tot25, tot26, r25, tr25, dd25, dd26, f"[{ltf}] {base_lbl}", htag, slm, rr))
            for nm, _, _, _ in MARKETS:
                ld[nm][14].clear()
        surv.sort(key=lambda x: x[0], reverse=True)
        dt = time.time() - t0
        _XC_CACHE["26_25"] = (surv, audit26, audit25, n_26, dt)
        _log(f"XCHECK 26->25 DONE: {len(surv)}/{n_26} survived in {dt:.1f}s")
        if surv:
            _send_tg_csv(
                "mtf_25_26_survivors.csv",
                ["rank", "total_2yr", "profit_2025", "profit_2026", "R_2025", "trades_2025", "dd_2025", "dd_2026", "setup", "check_htf", "sl_mode", "rr"],
                [[i, f"{t2:.0f}", f"{p25:.0f}", f"{p26:.0f}", f"{r25:.1f}", tr25, f"{d25:.0f}", f"{d26:.0f}", lbl, ht, slm, f"1:{rr}"]
                 for i, (t2, p25, p26, r25, tr25, d25, d26, lbl, ht, slm, rr) in enumerate(surv, 1)],
                caption=f"2025+2026 SURVIVORS: {len(surv)} of {n_26} (>= ₹10k in BOTH years)",
            )
    ps = 25
    total_w = len(surv)
    total_pg = max(1, (total_w + ps - 1) // ps)
    page = max(0, min(total_pg - 1, page))
    s_idx = page * ps
    e_idx = min(total_w, s_idx + ps)
    chunk = surv[s_idx:e_idx]
    lines = [
        f"<b>2025+2026 AUTO MTF SURVIVORS ({total_w} of {n_26})</b>",
        "<b>Locked Rule+TF+Bias+SL+RR | Both years &gt;= ₹10k | 1T/d</b>",
        f"<b>Done in {dt:.1f}s | Showing {s_idx+1 if chunk else 0}-{e_idx} of {total_w}</b>",
        "25: " + " ".join(audit25),
        "",
    ]
    if not chunk:
        lines.append(f"0 of {n_26} setups made ₹10,000+ in BOTH 2025 and 2026.")
    else:
        for i_w, (t2, p25, p26, r25, tr25, d25, d26, lbl, ht, slm, rr) in enumerate(chunk, s_idx + 1):
            ts = "" if ht == "NONE" else f" C:{ht}"
            lines.append(f"{i_w}. {lbl}{ts} | {slm} 1:{rr} | 2yr:₹{t2:+,.0f} (25:₹{p25:+,.0f} DD:₹{d25:,.0f} | 26:₹{p26:+,.0f} DD:₹{d26:,.0f})")
    btns = []
    if page + 1 < total_pg:
        btns.append([{"text": f"Next ({total_w - e_idx} more)", "callback_data": f"mtf:XC:3m:NONE:2025:{page + 1}"}])
    btns.append([{"text": "2026 ALL-MTF", "callback_data": "mtf:ALL:3m:NONE:2026:0"}])
    return "\n".join(lines), btns


_TOP_25_26 = [
    ("3m",  "FVG CONT G0.15",    "1H:STR",  "LV", 4,  17467, 16898,  6996,  7941),
    ("3m",  "FVG CONT G0.15",    "1D:MOM",  "LV", 2,  10984, 10741,  6368,  6467),
    ("3m",  "SWP N20 W2G0.02 W4","1H:MOM",  "LV", 9,  21171, 15748,  6289,  4250),
    ("3m",  "SWP N15 W2G0.02 W4","1H:MOM",  "LV", 9,  17848, 14874,  7552,  6924),
    ("3m",  "SWP N30 W2G0.05 W4","1H:MOM",  "LV", 9,  10844, 15259,  2779,  3942),
    ("3m",  "SWP N20 W2G0.05 W4","1H:MOM",  "LV", 9,  13114, 11793,  2851,  6424),
    ("3m",  "SWP N40 W2G0.05 C", "1H:MOM",  "LV", 9,  16374, 12132,  4362,  5803),
    ("3m",  "SWP N15 W2G0.05 C", "1H:MOM",  "LV", 7,  18115, 21362,  7286,  9511),
    ("3m",  "SWP N15 W2G0.05 A", "1H:MOM",  "LV", 7,  22594, 18127,  6958, 11762),
    ("15m", "ORB 15m RET B0.00", "1D:MOM",  "LV", 3,  19661, 20649, 10582,  9653),
    ("15m", "ORB 15m RET B0.05", "1D:MOM",  "2C", 3,  11050, 18566, 11233,  8823),
    ("3m",  "ORB 45m RET B0.05", "1D:MOM",  "2C", 4,  10944, 13502,  4466,  4475),
    ("5m",  "ORB 45m RET B0.02", "1D:EMA",  "LV", 4,  17757, 11118,  5836,  6796),
    ("5m",  "ORB 45m RET B0.02", "1H:EMA",  "LV", 4,  12219, 13753,  6911,  9304),
    ("5m",  "BOS S15",           "1D:EMA",  "LV", 3,  15450, 14317,  9877,  6923),
    ("15m", "BOS S10+OB",        "NONE",    "LV", 3,  11534, 16423,  6981, 10215),
    ("5m",  "CH S15+F3",         "30m:MOM", "1C", 4,  18933, 12288,  7998,  8482),
    ("5m",  "CH S15+F3",         "NONE",    "1C", 10, 26474, 19873,  9056, 14786),
    ("5m",  "OB RET I0.15 W5",   "30m:EMA", "1C", 8,  41154, 10567,  9796, 10849),
    ("5m",  "OB RET I0.15 W5",   "1D:MOM",  "1C", 8,  25888, 19275, 12449, 10553),
    ("3m",  "OB BRK I0.30",      "5m:STR",  "LV", 6,  18212, 13104,   890,  1771),
    ("3m",  "OB BRK I0.25",      "5m:STR",  "LV", 6,  15367, 15388,  4949,  2815),
    ("3m",  "OB BRK I0.30",      "15m:EMA", "LV", 5,  15120, 14170,   980,     0),
    ("1H",  "CH S2+F5",          "1D:STR",  "2C", 4,  10485, 10341,  5598,  7269),
    ("15m", "FVG RET G0.01 W12", "1D:MOM",  "1C", 9,  42623, 16012, 27155, 23013),
]

def _eval_fixed_wr(sigs_map, loaded, htf_bias_map, sl_m, rr_val):
    sl_i = SL_MODES.index(sl_m)
    rr_i = RRS.index(rr_val)
    tot = r_sum = dd_all = 0.0
    tr_cnt = wins = 0
    for nm, _, _, _ in MARKETS:
        raw_sigs = sigs_map.get(nm)
        if not raw_sigs:
            continue
        mkt = loaded[nm]
        day_end = mkt[8]
        bias_arr = htf_bias_map[nm] if htf_bias_map is not None else None
        busy = -1
        eq = pk = dd = 0.0
        for entry_i, is_l, lv_p in raw_sigs:
            if entry_i <= busy:
                continue
            if bias_arr is not None:
                b = bias_arr[entry_i]
                if is_l and b != 1: continue
                if (not is_l) and b != -1: continue
            sim = _get_sim(mkt, is_l, entry_i, lv_p, sl_i)
            if sim is None:
                continue
            busy = day_end[entry_i]
            tr_cnt += 1
            rs, ps = sim
            p = ps[rr_i]
            if p > 0:
                wins += 1
            tot += p; r_sum += rs[rr_i]; eq += p
            if eq > pk: pk = eq
            elif pk - eq > dd: dd = pk - eq
        dd_all += dd
    return tot, r_sum, tr_cnt, wins, dd_all

def run_xcheck_24(page=0, prog=None):
    t0 = time.time()
    page = max(0, int(page))
    if "26_25" in _XC_CACHE:
        surv, _, _, _, _ = _XC_CACHE["26_25"]
        src_name = f"ALL {len(surv)} 25+26 SURVIVORS"
        items = []
        for t2, p25, p26, r25, tr25, d25, d26, flbl, htag, slm, rr in surv:
            ltf = flbl[1:flbl.index("]")]
            bl = flbl[flbl.index("]") + 2:]
            items.append((ltf, bl, htag, slm, rr, p25, p26, d25, d26))
    else:
        src_name = f"TOP {len(_TOP_25_26)} CURATED 25+26 SURVIVORS"
        items = list(_TOP_25_26)

    by_lm = {}
    for ltf, bl, htag, slm, rr, p25, p26, d25, d26 in items:
        mode = bl.split(" ")[0]
        if mode == "PDHL": mode = "PDL"
        by_lm.setdefault((ltf, mode), []).append((bl, htag, slm, rr, p25, p26, d25, d26))

    _TF_CACHE.clear(); _TF_ORDER_USED.clear()
    tf_data24, tf_bias24, audit24 = {}, {}, []
    for idx_tf, tf in enumerate(("1D", "1H", "30m", "15m", "5m", "3m")):
        if prog:
            prog(f"XCHECK 2024: Loading {tf} ({idx_tf+1}/6)\n{_bar(int(100 * idx_tf / 6))}")
        ld, aud = _fetch_tf(2024, tf, prog=None)
        tf_data24[tf] = ld
        tf_bias24[tf] = _compute_htf_bias(ld)
        n_ok = "MISS:0" if all("MISS:0" in a for a in aud) else "MISS!"
        n_d = aud[0].split(":")[1].split("|")[0].strip() if aud else "?"
        audit24.append(f"{tf}:{n_d}({n_ok})")
        _log(f"XC24 fetched {tf}: {audit24[-1]}")

    out = []
    keys_lm = sorted(by_lm.keys())
    for s_i, (ltf, mode) in enumerate(keys_lm, 1):
        if prog:
            prog(f"XCHECK 2024: {ltf} {mode} ({s_i}/{len(keys_lm)})\n{_bar(int(100 * s_i / len(keys_lm)))}")
        ld = tf_data24[ltf]
        sig_dict = dict(_build_signals(mode, ld))
        aligned_cache = {"NONE": None}
        for bl, htag, slm, rr, p25, p26, d25, d26 in by_lm[(ltf, mode)]:
            sm = sig_dict.get(bl)
            if not sm:
                continue
            if htag not in aligned_cache:
                htf, bt = htag.split(":")
                hb = tf_bias24[htf]
                aligned_cache[htag] = {nm: _align_htf(ld[nm][12], hb[nm][0], hb[nm][1][bt]) for nm, _, _, _ in MARKETS}
            p24, r24, tr24, w24, d24 = _eval_fixed_wr(sm, ld, aligned_cache[htag], slm, rr)
            wr24 = (100.0 * w24 / tr24) if tr24 else 0.0
            out.append((p24 + p25 + p26, p24, r24, tr24, wr24, d24, p25, p26, d25, d26, f"[{ltf}] {bl}", htag, slm, rr))
        for nm, _, _, _ in MARKETS:
            ld[nm][14].clear()

    out.sort(key=lambda x: x[1], reverse=True)
    dt = time.time() - t0
    _send_tg_csv(
        "mtf_2024_xcheck.csv",
        ["rank", "total_3yr", "profit_2024", "R_2024", "trades_2024", "wr_2024", "dd_2024", "profit_2025", "profit_2026", "dd_2025", "dd_2026", "setup", "check_htf", "sl_mode", "rr"],
        [[i, f"{x[0]:.0f}", f"{x[1]:.0f}", f"{x[2]:.1f}", x[3], f"{x[4]:.1f}%", f"{x[5]:.0f}", f"{x[6]:.0f}", f"{x[7]:.0f}", f"{x[8]:.0f}", f"{x[9]:.0f}", x[10], x[11], x[12], f"1:{x[13]}"] for i, x in enumerate(out, 1)],
        caption=f"2024 XCHECK ({len(out)} setups | {src_name})",
    )
    pos24 = sum(1 for x in out if x[1] > 0)
    k10_24 = sum(1 for x in out if x[1] >= 10000)
    ps = 25
    s_idx = page * ps
    chunk = out[s_idx:s_idx + ps]
    lines = [
        f"<b>2024 XCHECK ({src_name})</b>",
        f"Pos(&gt;0): <b>{pos24}/{len(out)}</b> | &gt;=₹10k: <b>{k10_24}/{len(out)}</b> | {dt:.1f}s",
        "24: " + " ".join(audit24),
        "",
    ]
    for i, x in enumerate(chunk, s_idx + 1):
        t3, p24, r24, tr24, wr24, d24, p25, p26, d25, d26, lbl, ht, slm, rr = x
        c_tag = f" C:{ht}" if ht != "NONE" else ""
        lines.append(f"{i}. {lbl}{c_tag} | {slm} 1:{rr} | 24:<b>₹{p24:+,.0f}</b> T:{tr24} WR:{wr24:.0f}% DD:₹{d24:,.0f} | 3yr:₹{t3:+,.0f}")
    return "\n".join(lines), None


_TOP_3YR = [
    ("3m", "SWP N40 W2G0.05 C",  "1H:MOM",  "LV", 9,  18898, 16374, 12132,  4437, 4362,  5803),
    ("3m", "SWP N20 W2G0.02 W4", "1H:MOM",  "LV", 9,  15633, 21171, 15748,  8966, 6289,  4250),
    ("5m", "CH S15+F3",          "30m:MOM", "1C", 4,  12511, 18933, 12288, 13491, 7998,  8482),
    ("3m", "SWP N15 W2G0.02 W4", "1H:MOM",  "LV", 9,  10277, 17848, 14874, 18107, 7552,  6924),
    ("3m", "SWP N15 W2G0.05 A",  "1H:MOM",  "LV", 7,   8219, 22594, 18127, 13075, 6958, 11762),
    ("3m", "SWP N15 W2G0.05 C",  "1H:MOM",  "LV", 7,   4473, 18115, 21362,  7460, 7286,  9511),
    ("3m", "ORB 45m RET B0.05",  "1D:MOM",  "2C", 4,   4385, 10944, 13502, 11152, 4466,  4475),
    ("5m", "CH S15+F3",          "NONE",    "1C", 10,  3047, 26474, 19873, 19843, 9056, 14786),
    ("3m", "OB BRK I0.25",       "5m:STR",  "LV", 6,   2685, 15367, 15388, 11377, 4949,  2815),
    ("1H", "CH S2+F5",           "1D:STR",  "2C", 4,   2112, 10485, 10341, 11664, 5598,  7269),
    ("3m", "SWP N30 W2G0.05 W4", "1H:MOM",  "LV", 9,   1143, 10844, 15259,  7148, 2779,  3942),
]

def run_xcheck_23(page=0, prog=None):
    t0 = time.time()
    by_lm = {}
    for ltf, bl, htag, slm, rr, p24, p25, p26, d24, d25, d26 in _TOP_3YR:
        mode = bl.split(" ")[0]
        if mode == "PDHL": mode = "PDL"
        by_lm.setdefault((ltf, mode), []).append((bl, htag, slm, rr, p24, p25, p26, d24, d25, d26))

    _TF_CACHE.clear(); _TF_ORDER_USED.clear()
    tf_data23, tf_bias23, audit23 = {}, {}, []
    need_tfs = ("1D", "1H", "30m", "5m", "3m")
    for idx_tf, tf in enumerate(need_tfs):
        if prog:
            prog(f"XCHECK 2023: Loading {tf} ({idx_tf+1}/{len(need_tfs)})\n{_bar(int(100 * idx_tf / len(need_tfs)))}")
        ld, aud = _fetch_tf(2023, tf, prog=None)
        tf_data23[tf] = ld
        tf_bias23[tf] = _compute_htf_bias(ld)
        n_ok = "MISS:0" if all("MISS:0" in a for a in aud) else "MISS!"
        n_d = aud[0].split(":")[1].split("|")[0].strip() if aud else "?"
        audit23.append(f"{tf}:{n_d}({n_ok})")
        _log(f"XC23 fetched {tf}: {audit23[-1]}")

    out = []
    keys_lm = sorted(by_lm.keys())
    for s_i, (ltf, mode) in enumerate(keys_lm, 1):
        if prog:
            prog(f"XCHECK 2023: {ltf} {mode} ({s_i}/{len(keys_lm)})\n{_bar(int(100 * s_i / len(keys_lm)))}")
        ld = tf_data23[ltf]
        sig_dict = dict(_build_signals(mode, ld))
        aligned_cache = {"NONE": None}
        for bl, htag, slm, rr, p24, p25, p26, d24, d25, d26 in by_lm[(ltf, mode)]:
            sm = sig_dict.get(bl)
            if not sm:
                continue
            if htag not in aligned_cache:
                htf, bt = htag.split(":")
                hb = tf_bias23[htf]
                aligned_cache[htag] = {nm: _align_htf(ld[nm][12], hb[nm][0], hb[nm][1][bt]) for nm, _, _, _ in MARKETS}
            p23, r23, tr23, w23, d23 = _eval_fixed_wr(sm, ld, aligned_cache[htag], slm, rr)
            wr23 = (100.0 * w23 / tr23) if tr23 else 0.0
            out.append((p23 + p24 + p25 + p26, p23, r23, tr23, wr23, d23, p24, p25, p26, d24, d25, d26, f"[{ltf}] {bl}", htag, slm, rr))
        for nm, _, _, _ in MARKETS:
            ld[nm][14].clear()

    out.sort(key=lambda x: x[1], reverse=True)
    dt = time.time() - t0
    _send_tg_csv(
        "mtf_2023_xcheck.csv",
        ["rank", "total_4yr", "profit_2023", "R_2023", "trades_2023", "wr_2023", "dd_2023", "profit_2024", "profit_2025", "profit_2026", "dd_2024", "dd_2025", "dd_2026", "setup", "check_htf", "sl_mode", "rr"],
        [[i, f"{x[0]:.0f}", f"{x[1]:.0f}", f"{x[2]:.1f}", x[3], f"{x[4]:.1f}%", f"{x[5]:.0f}", f"{x[6]:.0f}", f"{x[7]:.0f}", f"{x[8]:.0f}", f"{x[9]:.0f}", f"{x[10]:.0f}", f"{x[11]:.0f}", x[12], x[13], x[14], f"1:{x[15]}"] for i, x in enumerate(out, 1)],
        caption=f"2023 XCHECK ({len(out)} of 11 3yr winners)",
    )
    pos23 = sum(1 for x in out if x[1] > 0)
    lines = [
        f"<b>2023 XCHECK (11 3yr WINNERS)</b>",
        f"4/4 Pos(&gt;0): <b>{pos23}/{len(out)}</b> | {dt:.1f}s",
        "23: " + " ".join(audit23),
        "",
    ]
    for i, x in enumerate(out, 1):
        t4, p23, r23, tr23, wr23, d23, p24, p25, p26, d24, d25, d26, lbl, ht, slm, rr = x
        c_tag = f" C:{ht}" if ht != "NONE" else ""
        lines.append(f"{i}. {lbl}{c_tag} | {slm} 1:{rr} | 23:<b>₹{p23:+,.0f}</b> T:{tr23} WR:{wr23:.0f}% DD:₹{d23:,.0f} | 4yr:₹{t4:+,.0f}")
    return "\n".join(lines), []


_TOP_4_SETUPS = [
    ("3m", "SWP N20 W2G0.02 W4", "1H:MOM", "LV", 9, 16264, 15633, 21171, 15748,  9794,  8966, 6289,  4250),
    ("3m", "SWP N15 W2G0.02 W4", "1H:MOM", "LV", 9, 14369, 10277, 17848, 14874, 11717, 18107, 7552,  6924),
    ("3m", "SWP N15 W2G0.05 A",  "1H:MOM", "LV", 7,  5247,  8219, 22594, 18127,  9465, 13075, 6958, 11762),
    ("3m", "SWP N15 W2G0.05 C",  "1H:MOM", "LV", 7,  3820,  4473, 18115, 21362,  8400,  7460, 7286,  9511),
]

def run_xcheck_22(page=0, prog=None):
    t0 = time.time()
    _TF_CACHE.clear(); _TF_ORDER_USED.clear()
    tf_data22, tf_bias22, audit22, raw_aud = {}, {}, [], []
    need_tfs = ("1D", "1H", "3m")
    for idx_tf, tf in enumerate(need_tfs):
        if prog:
            prog(f"XCHECK 2022: Loading {tf} ({idx_tf+1}/3)\n{_bar(int(100 * idx_tf / 3))}")
        ld, aud = _fetch_tf(2022, tf, prog=None)
        tf_data22[tf] = ld
        tf_bias22[tf] = _compute_htf_bias(ld)
        n_ok = "MISS:0" if all("MISS:0" in a for a in aud) else "MISS!"
        n_d = aud[0].split(":")[1].split("|")[0].strip() if aud else "?"
        audit22.append(f"{tf}:{n_d}({n_ok})")
        raw_aud.append(f"{tf}: " + " ; ".join(aud))
        _log(f"XC22 fetched {tf}: {raw_aud[-1]}")

    ld = tf_data22["3m"]
    sig_dict = dict(_build_signals("SWP", ld))
    hb = tf_bias22["1H"]
    aligned_1h_mom = {nm: _align_htf(ld[nm][12], hb[nm][0], hb[nm][1]["MOM"]) for nm, _, _, _ in MARKETS}

    out = []
    for ltf, bl, htag, slm, rr, p23, p24, p25, p26, d23, d24, d25, d26 in _TOP_4_SETUPS:
        sm = sig_dict.get(bl)
        if not sm:
            out.append((p23+p24+p25+p26, 0.0, 0.0, 0, 0.0, 0.0, p23, p24, p25, p26, d23, d24, d25, d26, f"[{ltf}] {bl}", htag, slm, rr))
            continue
        p22, r22, tr22, w22, d22 = _eval_fixed_wr(sm, ld, aligned_1h_mom, slm, rr)
        wr22 = (100.0 * w22 / tr22) if tr22 else 0.0
        out.append((p22+p23+p24+p25+p26, p22, r22, tr22, wr22, d22, p23, p24, p25, p26, d23, d24, d25, d26, f"[{ltf}] {bl}", htag, slm, rr))

    for nm, _, _, _ in MARKETS:
        ld[nm][14].clear()

    dt = time.time() - t0
    _send_tg_csv(
        "mtf_2022_xcheck.csv",
        ["rank", "total_5yr", "profit_2022", "R_2022", "trades_2022", "wr_2022", "dd_2022", "profit_2023", "profit_2024", "profit_2025", "profit_2026", "dd_2023", "dd_2024", "dd_2025", "dd_2026", "setup", "check_htf", "sl_mode", "rr", "audit_2022"],
        [[i, f"{x[0]:.0f}", f"{x[1]:.0f}", f"{x[2]:.1f}", x[3], f"{x[4]:.1f}%", f"{x[5]:.0f}", f"{x[6]:.0f}", f"{x[7]:.0f}", f"{x[8]:.0f}", f"{x[9]:.0f}", f"{x[10]:.0f}", f"{x[11]:.0f}", f"{x[12]:.0f}", f"{x[13]:.0f}", x[14], x[15], x[16], f"1:{x[17]}", " | ".join(audit22)] for i, x in enumerate(out, 1)],
        caption="2022 XCHECK (Top 4 4yr Champions) | " + " ".join(audit22),
    )
    lines = [
        "<b>2022 XCHECK (TOP 4 CHAMPIONS)</b>",
        "22: " + " ".join(audit22) + f" | {dt:.1f}s",
        "",
    ]
    for i, x in enumerate(out, 1):
        t5, p22, r22, tr22, wr22, d22, p23, p24, p25, p26, d23, d24, d25, d26, lbl, ht, slm, rr = x
        lines.append(f"{i}. {lbl} C:{ht} | {slm} 1:{rr} | 22:<b>₹{p22:+,.0f}</b> ({r22:+.1f}R, T:{tr22}, WR:{wr22:.1f}%, DD:₹{d22:,.0f}) | 5yr:₹{t5:+,.0f}")
    return "\n".join(lines), []
