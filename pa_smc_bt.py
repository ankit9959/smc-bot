import time, requests
from collections import deque
from datetime import datetime, timedelta, timezone
import angel_api

IST = timezone(timedelta(hours=5, minutes=30))
MARKETS = [
    ("NIFTY 50", "NSE", "99926000", 65),
    ("SENSEX", "BSE", "99919000", 20),
]
PAGE_SIZE = 40
MIN_PROFIT = 10000.0
THETA_PER_BAR = 0.09
CHARGES = 55.0
DELTA = 0.35
RRS = tuple(range(1, 11))  # 1:1 .. 1:10 (no trailing)
SL_MODES = ("LV", "2C", "1C")  # Level/Sweep/OB wick, 2-candle widest, Entry candle
CANDLE_URL = "https://apiconnect.angelone.in/rest/secure/angelbroking/historical/v1/getCandleData"

# 7 clean, separate modes (zero khichdi)
MODES = ("SWP", "FVG", "OB", "BOS", "CH", "ORB", "PDL")
MODE_TITLES = {
    "SWP": "Liquidity Sweep (+ FVG)",
    "FVG": "Fair Value Gap (Retest/Cont)",
    "OB": "Order Block (+ BOS/CHoCH)",
    "BOS": "Break of Structure (+ OB)",
    "CH": "CHoCH (+ FVG/OB)",
    "ORB": "Opening Range Breakout",
    "PDL": "Prev Day High/Low (PDH/PDL)",
}

_CACHE = {}


def _log(msg):
    print(f"[pa_smc] {msg}", flush=True)


def _bar(pct):
    pct = max(0, min(100, int(pct)))
    fill = pct // 10
    return ("#" * fill) + ("-" * (10 - fill)) + f" {pct}%"


def _sim_rr(entry, sl_raw, is_long, i, de, cs, hs, ls, lot):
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
                        ex_rs[ri] = -1.0
                        ex_bs[ri] = hm
                break
            h_m = hs[m]
            for ri in range(n_rr):
                if not done[ri] and h_m >= tgts[ri]:
                    done[ri] = True
                    ex_rs[ri] = float(RRS[ri])
                    ex_bs[ri] = m - i
                    rem -= 1
            if rem == 0:
                break
    else:
        for m in range(i + 1, de + 1):
            if hs[m] >= sl:
                hm = m - i
                for ri in range(n_rr):
                    if not done[ri]:
                        ex_rs[ri] = -1.0
                        ex_bs[ri] = hm
                break
            l_m = ls[m]
            for ri in range(n_rr):
                if not done[ri] and l_m <= tgts[ri]:
                    done[ri] = True
                    ex_rs[ri] = float(RRS[ri])
                    ex_bs[ri] = m - i
                    rem -= 1
            if rem == 0:
                break
    scale = rk * DELTA * lot
    t_lot = THETA_PER_BAR * lot
    ex_ps = [ex_rs[ri] * scale - ex_bs[ri] * t_lot - CHARGES for ri in range(n_rr)]
    return ex_rs, ex_ps


def _fetch_year(year, prog=None):
    import os
    start_dt = datetime(year - 1, 12, 15, 9, 15, tzinfo=IST)
    now_ist = datetime.now(IST)
    end_dt = min(datetime(year, 12, 31, 15, 30, tzinfo=IST), now_ist)
    yr_prefix = f"{year}-01-01"

    ak = os.environ.get("ANGEL_API_KEY", "").strip()
    px_str = os.environ.get("STATIC_PROXY_URL", "").strip()
    px_d = {"http": px_str, "https": px_str} if px_str else None
    url = getattr(angel_api, "CANDLE_URL", CANDLE_URL)

    res_login = angel_api.ensure_login(force=True)
    if isinstance(res_login, (tuple, list)):
        jwt = str(res_login[0] or "")
    elif isinstance(res_login, str):
        jwt = res_login
    else:
        jwt = str(getattr(angel_api, "_jwt", "") or "")
    hdr = angel_api._hdr(ak, jwt)

    loaded = {}
    audit = []
    all_ok = True
    for nm, exch, tok, lot in MARKETS:
        _log(f"Loading {year} 3m {nm}...")
        if prog:
            prog(f"Loading {year} 3m: {nm}...")
        raw_map = {}
        missed_bodies = []
        last_err = ""
        if nm != "NIFTY 50":
            time.sleep(2.0)
        cur = start_dt
        est_chunks = max(1, (end_dt - start_dt).days // 20 + 1)
        c_done = 0
        while cur < end_dt:
            nxt = min(cur + timedelta(days=20), end_dt)
            c_done += 1
            if prog:
                m_base = 0 if nm == "NIFTY 50" else 50
                pct = m_base + int(50 * min(c_done, est_chunks) / est_chunks)
                prog(f"Loading {year} 3m: {nm}\n{_bar(pct)} ({c_done}/{est_chunks})")
            body = {
                "exchange": exch,
                "symboltoken": tok,
                "interval": "THREE_MINUTE",
                "fromdate": cur.strftime("%Y-%m-%d 09:15"),
                "todate": nxt.strftime("%Y-%m-%d 15:30"),
            }
            chunk_ok = False
            for att in range(6):
                try:
                    r = requests.post(url, headers=hdr, json=body, proxies=px_d, timeout=20).json()
                    d_arr = r.get("data") or []
                    if d_arr:
                        for x in d_arr:
                            raw_map[x[0]] = x
                        chunk_ok = True
                        break
                    last_err = str(r.get("message") or r.get("errorcode") or r)[:80]
                    if "Invalid" in last_err or "Token" in last_err:
                        rl = angel_api.ensure_login(force=True)
                        jwt = rl[0] if isinstance(rl, (tuple, list)) else (rl if isinstance(rl, str) else getattr(angel_api, "_jwt", jwt))
                        hdr = angel_api._hdr(ak, str(jwt))
                except Exception as ex:
                    last_err = str(ex)[:80]
                time.sleep(1.5 + att * 0.8)
            if not chunk_ok:
                missed_bodies.append(dict(body))
                _log(f"MISS1 {nm} {body['fromdate']}..{body['todate']} | {last_err}")
            time.sleep(0.6)
            cur = nxt + timedelta(days=1)

        still_missed = 0
        if missed_bodies:
            _log(f"Retrying {len(missed_bodies)} missed chunks for {nm}...")
            time.sleep(4.0)
            rl = angel_api.ensure_login(force=True)
            jwt = rl[0] if isinstance(rl, (tuple, list)) else (rl if isinstance(rl, str) else getattr(angel_api, "_jwt", jwt))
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
                            _log(f"RECOVERED {nm} {mb['fromdate']}..{mb['todate']}")
                            break
                        last_err = str(r.get("message") or r.get("errorcode") or r)[:80]
                    except Exception as ex:
                        last_err = str(ex)[:80]
                    time.sleep(2.5 + att * 1.0)
                if not ok2:
                    still_missed += 1
                    all_ok = False
                    _log(f"MISS2 {nm} {mb['fromdate']}..{mb['todate']} | {last_err}")
                time.sleep(1.0)

        rows = [raw_map[k] for k in sorted(raw_map.keys())]
        if not rows:
            all_ok = False
        days = set()
        os_, hs, ls, cs, mins_a = [], [], [], [], []
        d_strs = [r[0][:10] for r in rows]
        in_win = []
        for idx, r in enumerate(rows):
            d_s = d_strs[idx]
            days.add(d_s)
            os_.append(float(r[1]))
            hs.append(float(r[2]))
            ls.append(float(r[3]))
            cs.append(float(r[4]))
            mm = int(r[0][11:13]) * 60 + int(r[0][14:16])
            mins_a.append(mm)
            ok_time = (560 <= mm <= 630) or (810 <= mm <= 870)
            in_win.append(ok_time and d_s >= yr_prefix)

        n = len(rows)
        if len(days) < 230:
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

        first_d = d_strs[0] if d_strs else "-"
        last_d = d_strs[-1] if d_strs else "-"
        extra = f" | ERR: {last_err}" if (n == 0 and last_err) else ""
        audit.append(f"{nm}: {len(days)}d | {n} bars | {first_d}..{last_d} | MISS:{still_missed}{extra}")
        _log(f"Loaded {nm}: {len(days)}d | {n} bars | MISS:{still_missed}{extra}")
        loaded[nm] = (lot, os_, hs, ls, cs, mins_a, day_start, day_end, in_win, pdh, pdl, {})

    if all_ok:
        _CACHE.clear()
        _CACHE[year] = (loaded, audit)
    return loaded, audit


def _get_sim(mkt, is_long, entry_i, lv_price, sl_i):
    lot, _, hs, ls, cs, _, _, day_end, _, _, _, sim_cache = mkt
    de = day_end[entry_i]
    if entry_i >= de:
        return None
    if sl_i == 0:
        sl_raw = lv_price
        key = (is_long, entry_i, 0, round(lv_price, 2))
    elif sl_i == 1:
        if entry_i < 1:
            return None
        sl_raw = (ls[entry_i - 1] if ls[entry_i - 1] < ls[entry_i] else ls[entry_i]) if is_long else (hs[entry_i - 1] if hs[entry_i - 1] > hs[entry_i] else hs[entry_i])
        key = (is_long, entry_i, 1, 0.0)
    else:
        sl_raw = ls[entry_i] if is_long else hs[entry_i]
        key = (is_long, entry_i, 2, 0.0)
    if key in sim_cache:
        return sim_cache[key]
    out = _sim_rr(cs[entry_i], sl_raw, is_long, entry_i, de, cs, hs, ls, lot)
    sim_cache[key] = out
    return out


def _eval_signals(label, sigs_map, loaded, winners):
    """Evaluate raw signals dict {nm: [(entry_i, is_long, lv_price), ...]} across 3 SL x 10 RR."""
    if not any(sigs_map.values()):
        return 0
    n_rr = len(RRS)
    best_tot = -1e18
    best_sl_i = 0
    best_rr_i = 0
    best_r = 0.0
    best_tr = 0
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
            day_end = mkt[7]
            busy = -1
            tk = []
            for entry_i, is_l, lv_p in raw_sigs:
                if entry_i <= busy:
                    continue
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
            eq = 0.0
            pk = 0.0
            dd = 0.0
            for ps in tk:
                eq += ps[best_rr_i]
                if eq > pk:
                    pk = eq
                elif pk - eq > dd:
                    dd = pk - eq
            dd_all += dd
        winners.append((best_tot, best_r, best_tr, dd_all, label, SL_MODES[best_sl_i], RRS[best_rr_i]))
    return 1


def _swings(hs, ls, span):
    """Strict pivot swing highs and lows confirmed after `span` bars (no lookahead)."""
    n = len(hs)
    sh = []  # (confirm_i, pivot_price)
    sl = []
    for p in range(span, n - span):
        ph = hs[p]
        pl = ls[p]
        ok_h = True
        ok_l = True
        for k in range(p - span, p + span + 1):
            if k == p:
                continue
            if hs[k] >= ph:
                ok_h = False
            if ls[k] <= pl:
                ok_l = False
            if not (ok_h or ok_l):
                break
        if ok_h:
            sh.append((p + span, ph))
        if ok_l:
            sl.append((p + span, pl))
    return sh, sl


def _scan_swp(loaded):
    winners = []
    tested = 0
    lbs = (5, 8, 10, 12, 15, 20, 25, 30, 40, 50, 60, 80, 100)
    fvg_ws = (0, 2, 3, 5)
    fvg_gs = (0.0, 0.0002, 0.0005)
    rejs = ("A", "C", "W4", "W5")

    fvg_map = {}
    wk_map = {}
    for nm, _, _, _ in MARKETS:
        _, os_, hs, ls, cs, _, _, _, _, _, _, _ = loaded[nm]
        n = len(cs)
        bf = [0.0] * n
        sf = [0.0] * n
        bw = [0.0] * n
        sw = [0.0] * n
        ig = [False] * n
        ir = [False] * n
        for i in range(n):
            if i >= 2:
                if ls[i] > hs[i - 2]: bf[i] = (ls[i] - hs[i - 2]) / cs[i]
                if hs[i] < ls[i - 2]: sf[i] = (ls[i - 2] - hs[i]) / cs[i]
            rng = hs[i] - ls[i]
            ig[i] = cs[i] > os_[i]
            ir[i] = cs[i] < os_[i]
            if rng > 0.0:
                bw[i] = (min(os_[i], cs[i]) - ls[i]) / rng
                sw[i] = (hs[i] - max(os_[i], cs[i])) / rng
        fvg_map[nm] = (bf, sf)
        wk_map[nm] = (bw, sw, ig, ir)

    for lb in lbs:
        ev_map = {}
        for nm, _, _, _ in MARKETS:
            _, _, hs, ls, cs, _, _, _, _, _, _, _ = loaded[nm]
            bw, sw, ig, ir = wk_map[nm]
            n = len(cs)
            dq_min = deque()
            dq_max = deque()
            bev = []
            sev = []
            for j in range(n):
                if j >= lb:
                    p_min = ls[dq_min[0]]
                    p_max = hs[dq_max[0]]
                    if ls[j] < p_min and cs[j] > p_min:
                        rm = 1 | (2 if ig[j] else 0) | (4 if bw[j] >= 0.40 else 0) | (8 if bw[j] >= 0.50 else 0)
                        bev.append((j, ls[j], rm))
                    if hs[j] > p_max and cs[j] < p_max:
                        rm = 1 | (2 if ir[j] else 0) | (4 if sw[j] >= 0.40 else 0) | (8 if sw[j] >= 0.50 else 0)
                        sev.append((j, hs[j], rm))
                cutoff = j - lb + 1
                while dq_min and dq_min[0] < cutoff: dq_min.popleft()
                while dq_min and ls[dq_min[-1]] >= ls[j]: dq_min.pop()
                dq_min.append(j)
                while dq_max and dq_max[0] < cutoff: dq_max.popleft()
                while dq_max and hs[dq_max[-1]] <= hs[j]: dq_max.pop()
                dq_max.append(j)
            ev_map[nm] = (bev, sev)

        for r_i, rc in enumerate(rejs):
            r_bit = 1 << r_i
            for w in fvg_ws:
                gs = (0.0,) if w == 0 else fvg_gs
                for g in gs:
                    sigs_map = {}
                    for nm, _, _, _ in MARKETS:
                        day_end = loaded[nm][7]
                        in_win = loaded[nm][8]
                        bf, sf = fvg_map[nm]
                        bev, sev = ev_map[nm]
                        sigs = []
                        if w == 0:
                            for j, sp, rm in bev:
                                if (rm & r_bit) and in_win[j] and j < day_end[j]:
                                    sigs.append((j, True, sp))
                            for j, sp, rm in sev:
                                if (rm & r_bit) and in_win[j] and j < day_end[j]:
                                    sigs.append((j, False, sp))
                        else:
                            for j, sp, rm in bev:
                                if not (rm & r_bit): continue
                                for k in range(j, min(day_end[j] - 1, j + w) + 1):
                                    if bf[k] >= g and in_win[k]:
                                        sigs.append((k, True, sp)); break
                            for j, sp, rm in sev:
                                if not (rm & r_bit): continue
                                for k in range(j, min(day_end[j] - 1, j + w) + 1):
                                    if sf[k] >= g and in_win[k]:
                                        sigs.append((k, False, sp)); break
                        if sigs: sigs.sort(key=lambda x: x[0])
                        sigs_map[nm] = sigs
                    lbl = f"SWP N{lb} {'NOFVG' if w == 0 else f'W{w}G{g*100:.2f}'} {rc}"
                    tested += 1
                    _eval_signals(lbl, sigs_map, loaded, winners)
    return tested, winners


def _scan_fvg(loaded):
    winners = []
    tested = 0
    gaps = (0.0001, 0.0002, 0.0003, 0.0005, 0.0008, 0.0010, 0.0015)
    entry_modes = ("CONT", "RET")  # Immediate continuation vs retest into gap
    for g in gaps:
        for em in entry_modes:
            waits = (0,) if em == "CONT" else (3, 5, 8, 12, 20)
            for wt in waits:
                sigs_map = {}
                for nm, _, _, _ in MARKETS:
                    _, _, hs, ls, cs, _, _, day_end, in_win, _, _, _ = loaded[nm]
                    n = len(cs)
                    sigs = []
                    for i in range(2, n):
                        c_i = cs[i]
                        # Bullish FVG: ls[i] > hs[i-2]
                        if ls[i] > hs[i - 2] and (ls[i] - hs[i - 2]) / c_i >= g:
                            if em == "CONT":
                                if in_win[i] and i < day_end[i]:
                                    sigs.append((i, True, ls[i - 1]))
                            else:
                                z_hi = ls[i]
                                z_lo = hs[i - 2]
                                for k in range(i + 1, min(day_end[i] - 1, i + wt) + 1):
                                    if ls[k] <= z_hi and cs[k] >= z_lo:
                                        if in_win[k]:
                                            sigs.append((k, True, z_lo))
                                        break
                        # Bearish FVG: hs[i] < ls[i-2]
                        elif hs[i] < ls[i - 2] and (ls[i - 2] - hs[i]) / c_i >= g:
                            if em == "CONT":
                                if in_win[i] and i < day_end[i]:
                                    sigs.append((i, False, hs[i - 1]))
                            else:
                                z_lo = hs[i]
                                z_hi = ls[i - 2]
                                for k in range(i + 1, min(day_end[i] - 1, i + wt) + 1):
                                    if hs[k] >= z_lo and cs[k] <= z_hi:
                                        if in_win[k]:
                                            sigs.append((k, False, z_hi))
                                        break
                    if sigs: sigs.sort(key=lambda x: x[0])
                    sigs_map[nm] = sigs
                lbl = f"FVG {em} G{g*100:.2f}" + ("" if em == "CONT" else f" W{wt}")
                tested += 1
                _eval_signals(lbl, sigs_map, loaded, winners)
    return tested, winners


def _scan_ob(loaded):
    """Order Block: last opposite candle before strong impulse candle(s); entry on retest."""
    winners = []
    tested = 0
    imp_pcts = (0.0008, 0.0010, 0.0015, 0.0020, 0.0025, 0.0030)
    waits = (5, 10, 15, 25, 40)
    modes = ("RET", "BRK")  # Retest OB zone vs Immediate impulse close
    for imp in imp_pcts:
        for mode in modes:
            ws = (0,) if mode == "BRK" else waits
            for wt in ws:
                sigs_map = {}
                for nm, _, _, _ in MARKETS:
                    _, os_, hs, ls, cs, _, _, day_end, in_win, _, _, _ = loaded[nm]
                    n = len(cs)
                    sigs = []
                    for i in range(1, n):
                        body_move = (cs[i] - os_[i]) / cs[i]
                        # Bullish impulse after bearish OB candle (i-1)
                        if body_move >= imp and cs[i - 1] < os_[i - 1]:
                            ob_lo, ob_hi = ls[i - 1], hs[i - 1]
                            if mode == "BRK":
                                if in_win[i] and i < day_end[i]:
                                    sigs.append((i, True, ob_lo))
                            else:
                                for k in range(i + 1, min(day_end[i] - 1, i + wt) + 1):
                                    if ls[k] <= ob_hi and cs[k] >= ob_lo:
                                        if in_win[k]:
                                            sigs.append((k, True, ob_lo))
                                        break
                        # Bearish impulse after bullish OB candle (i-1)
                        elif body_move <= -imp and cs[i - 1] > os_[i - 1]:
                            ob_lo, ob_hi = ls[i - 1], hs[i - 1]
                            if mode == "BRK":
                                if in_win[i] and i < day_end[i]:
                                    sigs.append((i, False, ob_hi))
                            else:
                                for k in range(i + 1, min(day_end[i] - 1, i + wt) + 1):
                                    if hs[k] >= ob_lo and cs[k] <= ob_hi:
                                        if in_win[k]:
                                            sigs.append((k, False, ob_hi))
                                        break
                    if sigs: sigs.sort(key=lambda x: x[0])
                    sigs_map[nm] = sigs
                lbl = f"OB {mode} I{imp*100:.2f}" + ("" if mode == "BRK" else f" W{wt}")
                tested += 1
                _eval_signals(lbl, sigs_map, loaded, winners)
    return tested, winners


def _scan_struct(loaded, want_mode):
    """BOS (trend continuation) or CH (CHoCH reversal) using strict confirmed swings (+ optional FVG/OB)."""
    winners = []
    tested = 0
    spans = (2, 3, 4, 5, 6, 8, 10, 12, 15)
    fvg_opts = (0, 3, 5) if want_mode == "CH" else (0,)
    ob_opts = (False, True)
    for span in spans:
        # Collect BOS / CHoCH raw events per market
        raw_map = {}
        for nm, _, _, _ in MARKETS:
            _, os_, hs, ls, cs, _, _, day_end, in_win, _, _, _ = loaded[nm]
            n = len(cs)
            sh, sl = _swings(hs, ls, span)
            ih = 0
            il = 0
            last_sh = None
            last_sl = None
            sh_broken = False
            sl_broken = False
            trend = 0  # 1=up, -1=down
            evs = []  # (i, is_long, lv_price)
            for i in range(n):
                while ih < len(sh) and sh[ih][0] <= i:
                    last_sh = sh[ih][1]; sh_broken = False; ih += 1
                while il < len(sl) and sl[il][0] <= i:
                    last_sl = sl[il][1]; sl_broken = False; il += 1
                if last_sh is not None and not sh_broken and cs[i] > last_sh:
                    sh_broken = True
                    if want_mode == "BOS" and trend >= 0:
                        evs.append((i, True, last_sl if last_sl is not None else ls[i]))
                    elif want_mode == "CH" and trend == -1:
                        evs.append((i, True, last_sl if last_sl is not None else ls[i]))
                    trend = 1
                elif last_sl is not None and not sl_broken and cs[i] < last_sl:
                    sl_broken = True
                    if want_mode == "BOS" and trend <= 0:
                        evs.append((i, False, last_sh if last_sh is not None else hs[i]))
                    elif want_mode == "CH" and trend == 1:
                        evs.append((i, False, last_sh if last_sh is not None else hs[i]))
                    trend = -1
            raw_map[nm] = evs

        for fw in fvg_opts:
            for use_ob in ob_opts:
                sigs_map = {}
                for nm, _, _, _ in MARKETS:
                    _, os_, hs, ls, cs, _, _, day_end, in_win, _, _, _ = loaded[nm]
                    sigs = []
                    for i, is_l, lv_p in raw_map[nm]:
                        de = day_end[i]
                        if i >= de:
                            continue
                        if use_ob:
                            # Simple OB: last opposite candle within prior 5 bars
                            ob_i = i - 1
                            for back in range(i - 1, max(0, i - 6), -1):
                                if (is_l and cs[back] < os_[back]) or ((not is_l) and cs[back] > os_[back]):
                                    ob_i = back; break
                            lv_p = ls[ob_i] if is_l else hs[ob_i]
                        if fw == 0:
                            if in_win[i]:
                                sigs.append((i, is_l, lv_p))
                        else:
                            for k in range(i, min(de - 1, i + fw) + 1):
                                ok_f = (k >= 2 and ls[k] > hs[k - 2]) if is_l else (k >= 2 and hs[k] < ls[k - 2])
                                if ok_f and in_win[k]:
                                    sigs.append((k, is_l, lv_p)); break
                    if sigs: sigs.sort(key=lambda x: x[0])
                    sigs_map[nm] = sigs
                lbl = f"{want_mode} S{span}" + ("+OB" if use_ob else "") + ("" if fw == 0 else f"+FVG{fw}")
                tested += 1
                _eval_signals(lbl, sigs_map, loaded, winners)
    return tested, winners


def _scan_orb(loaded):
    """Opening Range Breakout: 15m/30m/45m/60m high/low break (BRK vs RETEST)."""
    winners = []
    tested = 0
    end_mins_list = (570, 585, 600, 615)  # 09:30, 09:45, 10:00, 10:15
    modes = ("BRK", "RET")
    bufs = (0.0, 0.0002, 0.0005)
    for em in end_mins_list:
        for mode in modes:
            for buf in bufs:
                sigs_map = {}
                for nm, _, _, _ in MARKETS:
                    _, _, hs, ls, cs, mins_a, day_start, day_end, in_win, _, _, _ = loaded[nm]
                    n = len(cs)
                    sigs = []
                    i = 0
                    while i < n:
                        ds = day_start[i]
                        de = day_end[i]
                        rh = -1e18
                        rl = 1e18
                        for k in range(ds, de + 1):
                            if mins_a[k] < em:
                                if hs[k] > rh: rh = hs[k]
                                if ls[k] < rl: rl = ls[k]
                        if rh > rl and rh > 0:
                            brk_dir = 0
                            for k in range(ds, de):
                                if mins_a[k] < em:
                                    continue
                                if brk_dir == 0:
                                    if cs[k] > rh * (1.0 + buf):
                                        if mode == "BRK" and in_win[k]:
                                            sigs.append((k, True, rl)); break
                                        brk_dir = 1
                                    elif cs[k] < rl * (1.0 - buf):
                                        if mode == "BRK" and in_win[k]:
                                            sigs.append((k, False, rh)); break
                                        brk_dir = -1
                                else:
                                    if brk_dir == 1 and ls[k] <= rh and cs[k] >= rh:
                                        if in_win[k]:
                                            sigs.append((k, True, ls[k])); break
                                    elif brk_dir == -1 and hs[k] >= rl and cs[k] <= rl:
                                        if in_win[k]:
                                            sigs.append((k, False, hs[k])); break
                        i = de + 1
                    sigs_map[nm] = sigs
                lbl = f"ORB {em - 555}m {mode} B{buf*100:.2f}"
                tested += 1
                _eval_signals(lbl, sigs_map, loaded, winners)
    return tested, winners


def _scan_pdl(loaded):
    """Previous Day High / Low (PDH / PDL): breakout vs rejection (sweep & close inside)."""
    winners = []
    tested = 0
    modes = ("BRK", "REJ")
    bufs = (0.0, 0.0002, 0.0005, 0.0008)
    for mode in modes:
        for buf in bufs:
            sigs_map = {}
            for nm, _, _, _ in MARKETS:
                _, _, hs, ls, cs, _, _, day_end, in_win, pdh, pdl, _ = loaded[nm]
                n = len(cs)
                sigs = []
                for i in range(1, n):
                    ph = pdh[i]
                    pl = pdl[i]
                    if ph <= 0 or pl <= 0 or not in_win[i] or i >= day_end[i]:
                        continue
                    if mode == "BRK":
                        if cs[i - 1] <= ph * (1.0 + buf) and cs[i] > ph * (1.0 + buf):
                            sigs.append((i, True, ls[i]))
                        elif cs[i - 1] >= pl * (1.0 - buf) and cs[i] < pl * (1.0 - buf):
                            sigs.append((i, False, hs[i]))
                    else:
                        if hs[i] > ph * (1.0 + buf) and cs[i] < ph:
                            sigs.append((i, False, hs[i]))
                        elif ls[i] < pl * (1.0 - buf) and cs[i] > pl:
                            sigs.append((i, True, ls[i]))
                sigs_map[nm] = sigs
            lbl = f"PDHL {mode} B{buf*100:.2f}"
            tested += 1
            _eval_signals(lbl, sigs_map, loaded, winners)
    return tested, winners


def run_mode(mode="SWP", year=2026, page=0, prog=None):
    mode = mode.upper()
    if mode not in MODES:
        mode = "SWP"
    page = max(0, int(page))
    if year in _CACHE:
        loaded, audit = _CACHE[year]
    else:
        loaded, audit = _fetch_year(year, prog=prog)

    if prog:
        prog(f"Scanning {year} {mode}: {MODE_TITLES[mode]}...")
    _log(f"Running {year} mode={mode}")
    t0 = time.time()
    if mode == "SWP":
        tested, winners = _scan_swp(loaded)
    elif mode == "FVG":
        tested, winners = _scan_fvg(loaded)
    elif mode == "OB":
        tested, winners = _scan_ob(loaded)
    elif mode in ("BOS", "CH"):
        tested, winners = _scan_struct(loaded, mode)
    elif mode == "ORB":
        tested, winners = _scan_orb(loaded)
    else:
        tested, winners = _scan_pdl(loaded)
    dt = time.time() - t0
    winners.sort(key=lambda x: x[0], reverse=True)
    _log(f"Done {year} {mode}: tested={tested} winners={len(winners)} in {dt:.1f}s")

    total_w = len(winners)
    total_pg = max(1, (total_w + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(total_pg - 1, page))
    s_idx = page * PAGE_SIZE
    e_idx = min(total_w, s_idx + PAGE_SIZE)
    chunk = winners[s_idx:e_idx]

    lines = [
        f"<b>{year} 3m {mode} — {MODE_TITLES[mode]}</b>",
        "<b>Win: 09:20-10:30, 13:30-14:30 | SL:LV/2C/1C (Under ₹1k) | RR 1:1-1:10 | 1T/d</b>",
        f"<b>Tested: {tested} setups x 30 SL/RR ({dt:.1f}s) | ₹10k+: {s_idx+1 if chunk else 0}-{e_idx} of {total_w}</b>",
        "",
    ]
    lines += audit
    lines.append("")
    if not chunk:
        lines.append(f"0 setups at least ₹10,000 in {mode} ({year}). Try another button below.")
    else:
        for i_w, (tot, rr_sum, tr, dd, lbl, sl_m, best_rr) in enumerate(chunk, s_idx + 1):
            lines.append(f"{i_w}. {lbl} | {sl_m} 1:{best_rr} | T:{tr} | {rr_sum:+.1f}R | ₹{tot:+,.0f} | DD:₹{dd:,.0f}")

    btns = []
    if page + 1 < total_pg:
        rem = total_w - e_idx
        btns.append([{"text": f"Next ({rem} more in {mode})", "callback_data": f"pa:{mode}:{year}:{page + 1}"}])

    btns.append([{"text": ("✅" if m == mode else "") + m, "callback_data": f"pa:{m}:{year}:0"} for m in ("SWP", "FVG", "OB", "BOS")])
    btns.append([{"text": ("✅" if m == mode else "") + m, "callback_data": f"pa:{m}:{year}:0"} for m in ("CH", "ORB", "PDL")])
    btns.append([
        {"text": ("✅2026" if year == 2026 else "2026"), "callback_data": f"pa:{mode}:2026:0"},
        {"text": ("✅2025" if year == 2025 else "2025"), "callback_data": f"pa:{mode}:2025:0"},
        {"text": ("✅2024" if year == 2024 else "2024"), "callback_data": f"pa:{mode}:2024:0"},
        {"text": ("✅2023" if year == 2023 else "2023"), "callback_data": f"pa:{mode}:2023:0"},
    ])
    return "\n".join(lines), btns
