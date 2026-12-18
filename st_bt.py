import time, requests
from datetime import datetime, timedelta, timezone
import angel_api

IST = timezone(timedelta(hours=5, minutes=30))
MARKETS = [
    ("NIFTY 50", "NSE", "99926000", 65),
    ("SENSEX", "BSE", "99919000", 20),
]
BATCH_SIZE = 5
PAGE_SIZE = 50
MIN_PROFIT = 10000.0
THETA_PER_BAR = 0.09
CHARGES = 55.0
DELTA = 0.35
RRS = tuple(range(1, 11))  # 1:1 .. 1:10 (no trailing)
MULTS = tuple(round(i * 0.1, 1) for i in range(1, 201))  # 0.1 .. 20.0 (200 values)
CANDLE_URL = "https://apiconnect.angelone.in/rest/secure/angelbroking/historical/v1/getCandleData"

_CACHE = {}


def _log(msg):
    print(f"[st_bt] {msg}", flush=True)


def _bar(pct):
    pct = max(0, min(100, int(pct)))
    fill = pct // 10
    return ("#" * fill) + ("-" * (10 - fill)) + f" {pct}%"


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

        # 2nd-pass recovery for any missed chunk (fresh login + slow retry)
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
        cs, hs, ls, hl2 = [], [], [], []
        day_end = [0] * len(rows)
        d_strs = [r[0][:10] for r in rows]
        in_win = []
        for idx, r in enumerate(rows):
            d_s = d_strs[idx]
            days.add(d_s)
            h, l, c = float(r[2]), float(r[3]), float(r[4])
            hs.append(h)
            ls.append(l)
            cs.append(c)
            hl2.append((h + l) * 0.5)
            mins = int(r[0][11:13]) * 60 + int(r[0][14:16])
            ok_time = (560 <= mins <= 630) or (810 <= mins <= 870)
            in_win.append(ok_time and d_s >= yr_prefix)

        if len(days) < 230:
            all_ok = False
        n = len(rows)
        tr_arr = [0.0] * n
        if n > 0:
            tr_arr[0] = hs[0] - ls[0]
            for i in range(1, n):
                pc = cs[i - 1]
                hl = hs[i] - ls[i]
                hc = abs(hs[i] - pc)
                lc = abs(ls[i] - pc)
                tr_arr[i] = hl if (hl >= hc and hl >= lc) else (hc if hc >= lc else lc)

        i = 0
        while i < n:
            k = i
            cur_d = d_strs[i]
            while k + 1 < n and d_strs[k + 1] == cur_d:
                k += 1
            for m in range(i, k + 1):
                day_end[m] = k
            i = k + 1

        cand_idx = []
        cand_de = []
        n_rr = len(RRS)
        L_r = [[] for _ in range(n_rr)]
        L_p = [[] for _ in range(n_rr)]
        S_r = [[] for _ in range(n_rr)]
        S_p = [[] for _ in range(n_rr)]
        has_L = []
        has_S = []

        for i in range(1, n):
            if not in_win[i]:
                continue
            de = day_end[i]
            if i >= de:
                continue
            entry = cs[i]
            min_rk = entry * 0.0005
            max_rk = entry * 0.0016

            sl_l_raw = ls[i - 1] if ls[i - 1] < ls[i] else ls[i]
            rk_l = entry - sl_l_raw
            ok_l = rk_l >= min_rk
            if ok_l:
                if rk_l > max_rk:
                    rk_l = max_rk
                sl_l = entry - rk_l
                eod_r_l = (cs[de] - entry) / rk_l
                eod_held = de - i

            sl_s_raw = hs[i - 1] if hs[i - 1] > hs[i] else hs[i]
            rk_s = sl_s_raw - entry
            ok_s = rk_s >= min_rk
            if ok_s:
                if rk_s > max_rk:
                    rk_s = max_rk
                sl_s = entry + rk_s
                eod_r_s = (entry - cs[de]) / rk_s
                eod_held = de - i

            if not (ok_l or ok_s):
                continue

            cand_idx.append(i)
            cand_de.append(de)
            has_L.append(ok_l)
            has_S.append(ok_s)

            if ok_l:
                tgts = [entry + rr * rk_l for rr in RRS]
                done_l = [False] * n_rr
                ex_rs = [eod_r_l] * n_rr
                ex_bs = [eod_held] * n_rr
                rem = n_rr
                for m in range(i + 1, de + 1):
                    if ls[m] <= sl_l:
                        hm = m - i
                        for ri in range(n_rr):
                            if not done_l[ri]:
                                ex_rs[ri] = -1.0
                                ex_bs[ri] = hm
                        rem = 0
                        break
                    h_m = hs[m]
                    for ri in range(n_rr):
                        if not done_l[ri] and h_m >= tgts[ri]:
                            done_l[ri] = True
                            ex_rs[ri] = float(RRS[ri])
                            ex_bs[ri] = m - i
                            rem -= 1
                    if rem == 0:
                        break
                scale_l = rk_l * DELTA * lot
                t_lot = THETA_PER_BAR * lot
                for ri in range(n_rr):
                    L_r[ri].append(ex_rs[ri])
                    L_p[ri].append(ex_rs[ri] * scale_l - ex_bs[ri] * t_lot - CHARGES)
            else:
                for ri in range(n_rr):
                    L_r[ri].append(0.0)
                    L_p[ri].append(0.0)

            if ok_s:
                tgts = [entry - rr * rk_s for rr in RRS]
                done_s = [False] * n_rr
                ex_rs = [eod_r_s] * n_rr
                ex_bs = [eod_held] * n_rr
                rem = n_rr
                for m in range(i + 1, de + 1):
                    if hs[m] >= sl_s:
                        hm = m - i
                        for ri in range(n_rr):
                            if not done_s[ri]:
                                ex_rs[ri] = -1.0
                                ex_bs[ri] = hm
                        rem = 0
                        break
                    l_m = ls[m]
                    for ri in range(n_rr):
                        if not done_s[ri] and l_m <= tgts[ri]:
                            done_s[ri] = True
                            ex_rs[ri] = float(RRS[ri])
                            ex_bs[ri] = m - i
                            rem -= 1
                    if rem == 0:
                        break
                scale_s = rk_s * DELTA * lot
                t_lot = THETA_PER_BAR * lot
                for ri in range(n_rr):
                    S_r[ri].append(ex_rs[ri])
                    S_p[ri].append(ex_rs[ri] * scale_s - ex_bs[ri] * t_lot - CHARGES)
            else:
                for ri in range(n_rr):
                    S_r[ri].append(0.0)
                    S_p[ri].append(0.0)

        first_d = d_strs[0] if d_strs else "-"
        last_d = d_strs[-1] if d_strs else "-"
        extra = f" | ERR: {last_err}" if (n == 0 and last_err) else ""
        audit.append(f"{nm}: {len(days)}d | {n} bars | {first_d}..{last_d} | MISS:{still_missed}{extra}")
        _log(f"Loaded {nm}: {len(days)}d | {n} bars | cand={len(cand_idx)}{extra}")
        loaded[nm] = (cs, hl2, tr_arr, cand_idx, cand_de, has_L, has_S, L_r, L_p, S_r, S_p)

    if all_ok:
        _CACHE.clear()
        _CACHE[year] = (loaded, audit)
    return loaded, audit


def _wilder_atr(tr_arr, period):
    n = len(tr_arr)
    out = [0.0] * n
    if n == 0:
        return out
    if period <= 1:
        return list(tr_arr)
    s = 0.0
    inv_p = 1.0 / period
    pm1 = period - 1
    end_init = period if period <= n else n
    for i in range(end_init):
        s += tr_arr[i]
        out[i] = s / (i + 1)
    prev = out[end_init - 1]
    for i in range(end_init, n):
        prev = (prev * pm1 + tr_arr[i]) * inv_p
        out[i] = prev
    return out


def _eval_st_flips(cs, hl2, atr, mult, cand_idx, cand_de, has_L, has_S):
    n = len(cs)
    if n < 2 or not cand_idx:
        return []
    f_ub = hl2[0] + mult * atr[0]
    f_lb = hl2[0] - mult * atr[0]
    d = 1
    taken = []
    c_len = len(cand_idx)
    c_ptr = 0
    next_c = cand_idx[0]
    busy = -1

    for i in range(1, n):
        prev_c = cs[i - 1]
        c_i = cs[i]
        m_a = mult * atr[i]
        b_ub = hl2[i] + m_a
        b_lb = hl2[i] - m_a
        ub = b_ub if (b_ub < f_ub or prev_c > f_ub) else f_ub
        lb = b_lb if (b_lb > f_lb or prev_c < f_lb) else f_lb

        prev_d = d
        if prev_d == -1 and c_i > f_ub:
            d = 1
        elif prev_d == 1 and c_i < f_lb:
            d = -1
        f_ub = ub
        f_lb = lb

        if i == next_c:
            if i > busy and d != prev_d:
                if d == 1 and has_L[c_ptr]:
                    taken.append((c_ptr, True))
                    busy = cand_de[c_ptr]
                elif d == -1 and has_S[c_ptr]:
                    taken.append((c_ptr, False))
                    busy = cand_de[c_ptr]
            c_ptr += 1
            if c_ptr < c_len:
                next_c = cand_idx[c_ptr]
            else:
                break
    return taken


def _scan_one_batch(year, p_start, loaded, prog=None):
    p_end = min(200, p_start + BATCH_SIZE - 1)
    periods = list(range(p_start, p_end + 1))
    n_rr = len(RRS)
    winners = []
    tested = 0
    total_pairs = len(periods) * len(MULTS)
    done_pairs = 0

    for p in periods:
        atr_map = {nm: _wilder_atr(loaded[nm][2], p) for nm, _, _, _ in MARKETS}
        for mi, mult in enumerate(MULTS):
            done_pairs += 1
            tested += 1
            if prog and (mi == 0 or (mi + 1) % 50 == 0 or mi + 1 == len(MULTS)):
                pct = done_pairs * 100 // total_pairs
                msg = f"Scanning {year} ST P{p_start}-{p_end} (P={p}, M={mult})\n{_bar(pct)} ({done_pairs}/{total_pairs})"
                prog(msg)
                _log(f"{year} P{p_start}-{p_end}: P={p} M={mult} ({done_pairs}/{total_pairs})")

            taken_map = {}
            tot_tr = 0
            for nm, _, _, _ in MARKETS:
                cs, hl2, _, cand_idx, cand_de, has_L, has_S, _, _, _, _ = loaded[nm]
                tk = _eval_st_flips(cs, hl2, atr_map[nm], mult, cand_idx, cand_de, has_L, has_S)
                taken_map[nm] = tk
                tot_tr += len(tk)
            if tot_tr == 0:
                continue

            best_tot = -1e18
            best_rr_idx = 0
            best_rr_sum = 0.0
            for ri in range(n_rr):
                t_sum = 0.0
                r_sum = 0.0
                for nm, _, _, _ in MARKETS:
                    tk = taken_map[nm]
                    if not tk:
                        continue
                    lr = loaded[nm][7][ri]
                    lp = loaded[nm][8][ri]
                    sr = loaded[nm][9][ri]
                    sp = loaded[nm][10][ri]
                    for cpos, is_l in tk:
                        if is_l:
                            t_sum += lp[cpos]
                            r_sum += lr[cpos]
                        else:
                            t_sum += sp[cpos]
                            r_sum += sr[cpos]
                if t_sum > best_tot:
                    best_tot = t_sum
                    best_rr_idx = ri
                    best_rr_sum = r_sum

            if best_tot >= MIN_PROFIT:
                dd_all = 0.0
                for nm, _, _, _ in MARKETS:
                    tk = taken_map[nm]
                    if not tk:
                        continue
                    lp = loaded[nm][8][best_rr_idx]
                    sp = loaded[nm][10][best_rr_idx]
                    eq = 0.0
                    pk = 0.0
                    dd = 0.0
                    for cpos, is_l in tk:
                        eq += lp[cpos] if is_l else sp[cpos]
                        if eq > pk:
                            pk = eq
                        elif pk - eq > dd:
                            dd = pk - eq
                    dd_all += dd
                winners.append((best_tot, best_rr_sum, tot_tr, dd_all, p, mult, RRS[best_rr_idx]))

    winners.sort(key=lambda x: x[0], reverse=True)
    _log(f"Batch {year} P{p_start}-{p_end} DONE: tested={tested} winners={len(winners)}")
    return p_end, tested, winners


def run_batch(year=2026, p_start=1, page=0, prog=None):
    p_start = max(1, min(200, int(p_start)))
    page = max(0, int(page))
    if year in _CACHE:
        loaded, audit = _CACHE[year]
    else:
        loaded, audit = _fetch_year(year, prog=prog)

    orig_start = p_start
    skipped_batches = 0
    total_tested = 0
    winners = []
    p_end = p_start
    cur_start = p_start
    while cur_start <= 200 and skipped_batches < 10:
        if prog:
            prog(f"Scanning {year} ST P{cur_start}-{min(200, cur_start + BATCH_SIZE - 1)} x M0.1-20.0...")
        p_end, tested, winners = _scan_one_batch(year, cur_start, loaded, prog=prog)
        total_tested += tested
        if winners or page > 0:
            p_start = cur_start
            break
        skipped_batches += 1
        cur_start = p_end + 1
        if cur_start > 200:
            p_start = 200
            break
    else:
        p_start = max(orig_start, p_end - BATCH_SIZE + 1)

    total_w = len(winners)
    total_pg = max(1, (total_w + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(total_pg - 1, page))
    s_idx = page * PAGE_SIZE
    e_idx = min(total_w, s_idx + PAGE_SIZE)
    chunk = winners[s_idx:e_idx]

    skip_note = f" | Skipped Empty: {skipped_batches}" if skipped_batches else ""
    lines = [
        f"<b>{year} 3m SUPERTREND | P {p_start}-{p_end} x M 0.1-20.0</b>",
        "<b>Win: 09:20-10:30, 13:30-14:30 | SL(2-candle, Under ₹1k) | Fixed RR 1:1-1:10 | 1T/d</b>",
        f"<b>Scanned: P{orig_start}-{p_end} ({total_tested} pairs x 10 RR){skip_note}</b>",
        f"<b>₹10k+: {s_idx + 1 if chunk else 0}-{e_idx} of {total_w}</b>",
        "",
    ]
    lines += audit
    lines.append("")
    if not chunk:
        if p_end >= 200:
            lines.append("DONE! Reached Period 200 - all ₹10,000+ Supertrend setups complete.")
        else:
            lines.append(f"0 setups at least ₹10,000 in P{orig_start}-{p_end}. Tap Next to continue.")
    else:
        for i_w, (tot, rr_sum, tr, dd, p, mult, best_rr) in enumerate(chunk, s_idx + 1):
            lines.append(f"{i_w}. ST {p}/{mult:.1f} | RR 1:{best_rr} | T:{tr} | {rr_sum:+.1f}R | ₹{tot:+,.0f} | DD:₹{dd:,.0f}")

    btns = []
    if page + 1 < total_pg:
        rem = total_w - e_idx
        btns.append([{"text": f"Next ({rem} more in P{p_start}-{p_end})", "callback_data": f"sb:{year}:{p_start}:{page + 1}"}])
    elif p_end < 200:
        np = p_end + 1
        btns.append([{"text": f"Next (from P{np}+)", "callback_data": f"sb:{year}:{np}:0"}])

    btns.append([
        {"text": ("✅2026" if year == 2026 else "2026"), "callback_data": "sb:2026:1:0"},
        {"text": ("✅2025" if year == 2025 else "2025"), "callback_data": "sb:2025:1:0"},
        {"text": ("✅2024" if year == 2024 else "2024"), "callback_data": "sb:2024:1:0"},
        {"text": ("✅2023" if year == 2023 else "2023"), "callback_data": "sb:2023:1:0"},
    ])
    btns.append([
        {"text": ("✅2022" if year == 2022 else "2022"), "callback_data": "sb:2022:1:0"},
        {"text": ("✅2021" if year == 2021 else "2021"), "callback_data": "sb:2021:1:0"},
        {"text": ("✅2020" if year == 2020 else "2020"), "callback_data": "sb:2020:1:0"},
    ])
    return "\n".join(lines), btns
