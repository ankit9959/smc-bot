import json, os, time, requests
from datetime import datetime, timedelta, timezone
import angel_api

IST = timezone(timedelta(hours=5, minutes=30))
MARKETS = [
    ("NIFTY 50", "NSE", "99926000", 65),
    ("SENSEX", "BSE", "99919000", 20),
]
BATCH_SIZE = 5
PAGE_SIZE = 75
MIN_PROFIT = 10000.0
THETA_PER_BAR = 0.09
CHARGES = 55.0
DELTA = 0.35
SURV_FILE = "ema_2026_10k.json"
SURV_MODE = 900

_CACHE = {}

def _proxies_dict(px):
    if isinstance(px, dict):
        return px
    if isinstance(px, str) and px.strip():
        return {"http": px.strip(), "https": px.strip()}
    return None

def _bar(pct):
    pct = max(0, min(100, int(pct)))
    fill = pct // 10
    return ("█" * fill) + ("░" * (10 - fill)) + f" {pct}%"

def _fetch_year(year, prog=None):
    start_dt = datetime(year - 1, 12, 15, 9, 15, tzinfo=IST)
    now_ist = datetime.now(IST)
    end_dt = min(datetime(year, 12, 31, 15, 30, tzinfo=IST), now_ist)
    yr_prefix = f"{year}-01-01"

    ak = os.environ.get("ANGEL_API_KEY", "").strip()
    px_str = os.environ.get("STATIC_PROXY_URL", "").strip()
    px_d = {"http": px_str, "https": px_str} if px_str else None
    url = getattr(
        angel_api,
        "CANDLE_URL",
        "https://apiconnect.angelone.in/rest/secure/angelbroking/historical/v1/getCandleData",
    )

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
        if prog:
            prog(f"⏳ Loading {year} 3m: {nm}...")
        raw_map = {}
        last_err = ""
        cur = start_dt
        est_chunks = max(1, (end_dt - start_dt).days // 20 + 1)
        c_done = 0
        while cur < end_dt:
            nxt = min(cur + timedelta(days=20), end_dt)
            c_done += 1
            if prog:
                m_base = 0 if nm == "NIFTY 50" else 50
                pct = m_base + int(50 * min(c_done, est_chunks) / est_chunks)
                prog(f"⏳ Loading {year} 3m: {nm}\n{_bar(pct)} ({c_done}/{est_chunks})")
            body = {
                "exchange": exch,
                "symboltoken": tok,
                "interval": "THREE_MINUTE",
                "fromdate": cur.strftime("%Y-%m-%d 09:15"),
                "todate": nxt.strftime("%Y-%m-%d 15:30"),
            }
            for _ in range(3):
                try:
                    r = requests.post(url, headers=hdr, json=body, proxies=px_d, timeout=15).json()
                    d_arr = r.get("data") or []
                    if d_arr:
                        for x in d_arr:
                            raw_map[x[0]] = x
                        break
                    last_err = str(r.get("message") or r.get("errorcode") or r)[:80]
                    if "Invalid" in last_err or "Token" in last_err:
                        rl = angel_api.ensure_login(force=True)
                        jwt = rl[0] if isinstance(rl, (tuple, list)) else (
                            rl if isinstance(rl, str) else getattr(angel_api, "_jwt", jwt)
                        )
                        hdr = angel_api._hdr(ak, str(jwt))
                except Exception as ex:
                    last_err = str(ex)[:80]
                time.sleep(1.0)
            time.sleep(0.3)
            cur = nxt + timedelta(days=1)

        rows = [raw_map[k] for k in sorted(raw_map.keys())]
        if not rows:
            all_ok = False
        days = set()
        cs, hs, ls = [], [], []
        day_end = [0] * len(rows)
        d_strs = [r[0][:10] for r in rows]
        in_win = []
        for idx, r in enumerate(rows):
            d_s = d_strs[idx]
            days.add(d_s)
            h, l, c = float(r[2]), float(r[3]), float(r[4])
            hs.append(h); ls.append(l); cs.append(c)
            mins = int(r[0][11:13]) * 60 + int(r[0][14:16])
            ok_time = (560 <= mins <= 630) or (810 <= mins <= 870)
            in_win.append(ok_time and d_s >= yr_prefix)

        n = len(rows)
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
        L_ex, L_r, L_p = {}, {}, {}
        S_ex, S_r, S_p = {}, {}, {}
        for i in range(5, n):
            if not in_win[i]:
                continue
            de = day_end[i]
            if i >= de:
                continue
            entry = cs[i]
            min_rk = entry * 0.0005
            max_rk = entry * 0.0016
            has_any = False

            rk_l = entry - min(ls[i - 5 : i + 1])
            if rk_l >= min_rk:
                if rk_l > max_rk:
                    rk_l = max_rk
                lock_r = -1.0
                sl = entry - rk_l
                ex_bar = de
                ex_r = (cs[de] - entry) / rk_l
                for m in range(i + 1, de + 1):
                    if ls[m] <= sl:
                        ex_bar = m; ex_r = lock_r; break
                    fav_r = (hs[m] - entry) / rk_l
                    nl = lock_r
                    if fav_r >= 1.5 and 0.5 > nl:
                        nl = 0.5
                    if fav_r >= 1.0:
                        step_l = float(int(fav_r) - 1)
                        if step_l > nl:
                            nl = step_l
                    if nl > lock_r:
                        lock_r = nl; sl = entry + lock_r * rk_l
                held = ex_bar - i
                pnl = (ex_r * rk_l * DELTA * lot) - (held * THETA_PER_BAR * lot) - CHARGES
                L_ex[i] = de; L_r[i] = ex_r; L_p[i] = pnl
                has_any = True

            rk_s = max(hs[i - 5 : i + 1]) - entry
            if rk_s >= min_rk:
                if rk_s > max_rk:
                    rk_s = max_rk
                lock_r = -1.0
                sl = entry + rk_s
                ex_bar = de
                ex_r = (entry - cs[de]) / rk_s
                for m in range(i + 1, de + 1):
                    if hs[m] >= sl:
                        ex_bar = m; ex_r = lock_r; break
                    fav_r = (entry - ls[m]) / rk_s
                    nl = lock_r
                    if fav_r >= 1.5 and 0.5 > nl:
                        nl = 0.5
                    if fav_r >= 1.0:
                        step_l = float(int(fav_r) - 1)
                        if step_l > nl:
                            nl = step_l
                    if nl > lock_r:
                        lock_r = nl; sl = entry - lock_r * rk_s
                held = ex_bar - i
                pnl = (ex_r * rk_s * DELTA * lot) - (held * THETA_PER_BAR * lot) - CHARGES
                S_ex[i] = de; S_r[i] = ex_r; S_p[i] = pnl
                has_any = True

            if has_any:
                cand_idx.append(i)

        first_d = d_strs[0] if d_strs else "-"
        last_d = d_strs[-1] if d_strs else "-"
        extra = f" | ERR:{last_err}" if (n == 0 and last_err) else ""
        audit.append(f"{nm}: {len(days)}d | {n} bars | {first_d}..{last_d}{extra}")
        if prog:
            prog(f"✅ Loaded {nm}: {len(days)}d | {n} bars")
        loaded[nm] = (cs, cand_idx, L_ex, L_r, L_p, S_ex, S_r, S_p)

    if all_ok:
        _CACHE.clear()
        _CACHE[year] = (loaded, audit)
    return loaded, audit

def _ema(vals, p):
    n = len(vals)
    if n == 0:
        return []
    out = [vals[0]] * n
    k = 2.0 / (p + 1.0)
    ik = 1.0 - k
    prev = vals[0]
    for i in range(1, n):
        prev = vals[i] * k + prev * ik
        out[i] = prev
    return out

def _eval_pair(ef, es, cand_idx, L_ex, L_r, L_p, S_ex, S_r, S_p):
    busy = -1
    tr = 0
    rr = 0.0
    tot = 0.0
    pk = 0.0
    dd = 0.0
    for i in cand_idx:
        if i <= busy:
            continue
        p_diff = ef[i - 1] - es[i - 1]
        c_diff = ef[i] - es[i]
        if p_diff <= 0.0 and c_diff > 0.0:
            if i in L_ex:
                busy = L_ex[i]
                tr += 1
                rr += L_r[i]
                tot += L_p[i]
                if tot > pk:
                    pk = tot
                if pk - tot > dd:
                    dd = pk - tot
        elif p_diff >= 0.0 and c_diff < 0.0:
            if i in S_ex:
                busy = S_ex[i]
                tr += 1
                rr += S_r[i]
                tot += S_p[i]
                if tot > pk:
                    pk = tot
                if pk - tot > dd:
                    dd = pk - tot
    return tot, rr, tr, dd

def _scan_one_batch(year, f_start, loaded, prog=None):
    f_end = min(200, f_start + BATCH_SIZE - 1)
    fasts = list(range(f_start, f_end + 1))
    fast_emas = {}
    for nm, _, _, _ in MARKETS:
        cs = loaded[nm][0]
        fast_emas[nm] = {f: _ema(cs, f) for f in fasts}
    winners = []
    tested = 0
    for s_p in range(1, 201):
        if prog and (s_p == 1 or s_p % 20 == 0 or s_p == 200):
            prog(f"⚙️ Scanning {year} Fast {f_start}-{f_end}\n{_bar(s_p * 100 // 200)} (Slow {s_p}/200)")
        es_map = {nm: _ema(loaded[nm][0], s_p) for nm, _, _, _ in MARKETS}
        for f in fasts:
            tested += 1
            if f == s_p:
                continue
            tot_all = 0.0; rr_all = 0.0; tr_all = 0; dd_all = 0.0
            for nm, _, _, _ in MARKETS:
                _, cand_idx, L_ex, L_r, L_p, S_ex, S_r, S_p = loaded[nm]
                t, r, c, d = _eval_pair(fast_emas[nm][f], es_map[nm], cand_idx, L_ex, L_r, L_p, S_ex, S_r, S_p)
                tot_all += t; rr_all += r; tr_all += c; dd_all += d
            if tot_all >= MIN_PROFIT and tr_all > 0:
                winners.append((tot_all, rr_all, tr_all, f, s_p, dd_all))
    winners.sort(key=lambda x: x[0], reverse=True)
    return f_end, tested, winners

def _ensure_2026_list(prog=None):
    if os.path.exists(SURV_FILE):
        try:
            with open(SURV_FILE, "r") as fh:
                data = json.load(fh)
            if isinstance(data, list) and data:
                return data
        except Exception:
            pass

    if 2026 in _CACHE:
        l26, _ = _CACHE[2026]
    else:
        l26, _ = _fetch_year(2026, prog=prog)

    surv = []
    for f_start in range(1, 201, BATCH_SIZE):
        if prog:
            prog(f"📥 Building 2026 ₹10k+ list\n{_bar((f_start - 1) * 100 // 200)} (Fast {f_start}/200 | Found: {len(surv)})")
        _, _, w = _scan_one_batch(2026, f_start, l26, prog=None)
        for tot, _, _, f, s_p, _ in w:
            surv.append([f, s_p, round(tot)])

    _CACHE.clear()
    try:
        with open(SURV_FILE, "w") as fh:
            json.dump(surv, fh)
    except Exception:
        pass
    return surv

def _year_btns(year, btns):
    btns.append([
        {"text": ("⚡✅2025" if year == 2025 else "⚡2025"), "callback_data": f"eb:2025:{SURV_MODE}:0"},
        {"text": ("⚡✅2024" if year == 2024 else "⚡2024"), "callback_data": f"eb:2024:{SURV_MODE}:0"},
        {"text": ("⚡✅2023" if year == 2023 else "⚡2023"), "callback_data": f"eb:2023:{SURV_MODE}:0"},
    ])
    btns.append([
        {"text": ("✅2026" if year == 2026 else "2026"), "callback_data": "eb:2026:1:0"},
        {"text": ("✅2025" if year == 2025 else "2025"), "callback_data": "eb:2025:1:0"},
        {"text": ("✅2024" if year == 2024 else "2024"), "callback_data": "eb:2024:1:0"},
        {"text": ("✅2023" if year == 2023 else "2023"), "callback_data": "eb:2023:1:0"},
    ])
    btns.append([
        {"text": ("✅2022" if year == 2022 else "2022"), "callback_data": "eb:2022:1:0"},
        {"text": ("✅2021" if year == 2021 else "2021"), "callback_data": "eb:2021:1:0"},
        {"text": ("✅2020" if year == 2020 else "2020"), "callback_data": "eb:2020:1:0"},
    ])
    return btns

def _run_survivor_mode(year, page, prog=None):
    surv = _ensure_2026_list(prog=prog)
    if year in _CACHE:
        loaded, audit = _CACHE[year]
    else:
        loaded, audit = _fetch_year(year, prog=prog)

    by_f = {}
    for f, s_p, p26 in surv:
        by_f.setdefault(f, []).append((s_p, p26))

    winners = []
    tot_s = len(surv)
    done = 0
    for f_start in range(1, 201, BATCH_SIZE):
        f_end = min(200, f_start + BATCH_SIZE - 1)
        active_f = [f for f in range(f_start, f_end + 1) if f in by_f]
        if not active_f:
            continue
        if prog:
            prog(f"⚡ Testing {year} on 2026 ₹10k+\n{_bar(done * 100 // max(1, tot_s))} ({done}/{tot_s})")
        fast_emas = {nm: {f: _ema(loaded[nm][0], f) for f in active_f} for nm, _, _, _ in MARKETS}
        by_s = {}
        for f in active_f:
            for s_p, p26 in by_f[f]:
                by_s.setdefault(s_p, []).append((f, p26))
        for s_p, fp_list in by_s.items():
            es_map = {nm: _ema(loaded[nm][0], s_p) for nm, _, _, _ in MARKETS}
            for f, p26 in fp_list:
                done += 1
                tot_all = 0.0; rr_all = 0.0; tr_all = 0; dd_all = 0.0
                for nm, _, _, _ in MARKETS:
                    _, cand_idx, L_ex, L_r, L_p, S_ex, S_r, S_p = loaded[nm]
                    t, r, c, d = _eval_pair(fast_emas[nm][f], es_map[nm], cand_idx, L_ex, L_r, L_p, S_ex, S_r, S_p)
                    tot_all += t; rr_all += r; tr_all += c; dd_all += d
                if tot_all >= MIN_PROFIT and tr_all > 0:
                    winners.append((tot_all, rr_all, tr_all, f, s_p, dd_all, p26))

    winners.sort(key=lambda x: x[0], reverse=True)
    total_w = len(winners)
    total_pg = max(1, (total_w + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(total_pg - 1, page))
    s_idx = page * PAGE_SIZE
    e_idx = min(total_w, s_idx + PAGE_SIZE)
    chunk = winners[s_idx:e_idx]

    lines = [
        f"<b>{year} 3m ONLY-EMA | FROM 2026 ₹10k+ ({tot_s} pairs)</b>",
        "<b>Win: 09:20-10:30, 13:30-14:30 | SL(Under ₹1k | 0.05-0.16%) | 1.5R+Step | 1T/d</b>",
        f"<b>{year} ₹10k+: {s_idx + 1 if chunk else 0}-{e_idx} of {total_w}</b>",
        "",
    ]
    lines += audit
    lines.append("")
    if not chunk:
        lines.append(f"0 setups from 2026 ₹10k+ made ₹10,000+ in {year}.")
    else:
        for i_w, (tot, rr, tr, f, s_p, dd, p26) in enumerate(chunk, s_idx + 1):
            lines.append(f"{i_w}. EMA {f}/{s_p} | T:{tr} | {rr:+.1f}R | ₹{tot:+,.0f} | DD:₹{dd:,.0f} | 26:₹{p26:+,.0f}")

    btns = []
    if page + 1 < total_pg:
        rem = total_w - e_idx
        btns.append([{"text": f"➡️ Next ({rem} more in {year})", "callback_data": f"eb:{year}:{SURV_MODE}:{page + 1}"}])
    btns = _year_btns(year, btns)
    return "\n".join(lines), btns

def run_batch(year=2026, f_start=1, page=0, prog=None):
    year = int(year)
    f_raw = int(f_start)
    page = max(0, int(page))
    if f_raw >= SURV_MODE:
        return _run_survivor_mode(year, page, prog=prog)

    f_start = max(1, min(200, f_raw))
    if year in _CACHE:
        loaded, audit = _CACHE[year]
    else:
        loaded, audit = _fetch_year(year, prog=prog)

    orig_start = f_start
    skipped_batches = 0
    total_tested = 0
    winners = []
    f_end = f_start
    cur_start = f_start
    while cur_start <= 200 and skipped_batches < 10:
        if prog:
            prog(f"⚙️ Scanning {year} Fast {cur_start}-{min(200, cur_start + BATCH_SIZE - 1)} x 1-200...")
        f_end, tested, winners = _scan_one_batch(year, cur_start, loaded, prog=prog)
        total_tested += tested
        if winners or page > 0:
            f_start = cur_start
            break
        skipped_batches += 1
        cur_start = f_end + 1
        if cur_start > 200:
            f_start = 200
            break
    else:
        f_start = max(orig_start, f_end - BATCH_SIZE + 1)

    total_w = len(winners)
    total_pg = max(1, (total_w + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(total_pg - 1, page))
    s_idx = page * PAGE_SIZE
    e_idx = min(total_w, s_idx + PAGE_SIZE)
    chunk = winners[s_idx:e_idx]

    skip_note = f" | Skipped Empty: {skipped_batches}" if skipped_batches else ""
    lines = [
        f"<b>{year} 3m ONLY-EMA | FAST {f_start}-{f_end} x SLOW 1-200</b>",
        "<b>Win: 09:20-10:30, 13:30-14:30 | SL(Under ₹1k | 0.05-0.16%) | 1.5R+Step | 1T/d</b>",
        f"<b>Scanned: {orig_start}-{f_end} ({total_tested} pairs){skip_note}</b>",
        f"<b>₹10k+: {s_idx + 1 if chunk else 0}-{e_idx} of {total_w}</b>",
        "",
    ]
    lines += audit
    lines.append("")
    if not chunk:
        if f_end >= 200:
            lines.append("DONE! Reached Fast 200 - all ₹+10,000+ setups complete.")
        else:
            lines.append(f"0 setups at least ₹10,000 in Fast {orig_start}-{f_end}. Tap Next to continue.")
    else:
        for i_w, (tot, rr, tr, f, s_p, dd) in enumerate(chunk, s_idx + 1):
            lines.append(f"{i_w}. EMA {f}/{s_p} | T:{tr} | {rr:+.1f}R | ₹{tot:+,.0f} | DD:₹{dd:,.0f}")

    btns = []
    if page + 1 < total_pg:
        rem = total_w - e_idx
        btns.append([{"text": f"➡️ Next ({rem} more in {f_start}-{f_end})", "callback_data": f"eb:{year}:{f_start}:{page + 1}"}])
    elif f_end < 200:
        nf = f_end + 1
        btns.append([{"text": f"➡️ Next (from Fast {nf}+)", "callback_data": f"eb:{year}:{nf}:0"}])

    btns = _year_btns(year, btns)
    return "\n".join(lines), btns
