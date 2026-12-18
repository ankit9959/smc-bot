"""
pa_auto10yr.py — Hands-Free Automatic Multi-Year (Up to 10-Year: 2017-2026) Pipeline
Single Telegram command: /auto10yr

Automatically runs ALL steps with zero manual button presses:
  1. Audits Angel One data (2017-2021, NIFTY 50 + SENSEX, 1D-3m) -> sends audit_2017_2021.csv
  2. Picks the earliest year with complete MISS:0 data (+ verified 2022-2026)
  3. Runs FULL 19-mode (~1.24M combos) scan on the earliest valid year (keeps profit > ₹0 & trades >= 10)
  4. Waterfalls ALL survivors forward year-by-year -> 2026 (> ₹0 on intermediate years, NO filter on 2026)
  5. Sends a verified Telegram CSV after EVERY single year + auto10_FINAL_ALL_YEARS.csv!
"""
import gc
import time
import pa_mtf_bt as pmb
import pa_r23_bt as r23
import pa_wf_bt as pwf

AUDIT_YEARS = (2017, 2018, 2019, 2020, 2021)
VERIFIED_YEARS = (2022, 2023, 2024, 2025, 2026)
TFS_DESC = ("1D", "1H", "30m", "15m", "5m", "3m")
LTF_LIST = ("3m", "5m", "15m", "30m", "1H")



_SPIN = ("🟢", "🔵", "🟣", "🟠")
_FRAME = 0

def _fmt_t(sec):
    sec = max(0, int(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h {m:02d}m {s:02d}s" if h else f"{m:02d}m {s:02d}s"

def _ui_card(stage, detail, done, total, t_start, kept=None, extra=""):
    global _FRAME
    _FRAME += 1
    pct = 0.0 if total <= 0 else min(100.0, 100.0 * done / total)
    # 3D bevel bar (12 blocks)
    n_blk = 12
    fill = int(round(n_blk * pct / 100.0))
    bar_3d = "▰" * fill + "▱" * (n_blk - fill)
    # Colorful gem bar (10 blocks)
    g_fill = int(pct // 10)
    gems = ["🟩" if i < 4 else ("🟨" if i < 8 else "🟪") for i in range(10)]
    g_bar = "".join(gems[i] if i < g_fill else "⬛" for i in range(10))
    # Elapsed & ETA
    el = time.time() - t_start
    eta = (el * (total - done) / done) if done > 0 and done < total else 0.0
    sp = _SPIN[_FRAME % len(_SPIN)]
    lines = [
        "╔══════════════════╗",
        f"  {sp} <b>AUTO 10-YR QUANT ENGINE</b>",
        "╚══════════════════╝",
        f"⚡ <b>Stage:</b> {stage}",
        f"🧩 <b>Task :</b> {detail} ({done}/{total})",
        "",
        f"<code>{bar_3d}</code> <b>{pct:5.1f}%</b>",
        f"{g_bar}",
        "",
    ]
    if kept is not None:
        lines.append(f"💎 <b>Kept :</b> <code>{kept:,}</code> (&gt;₹0)")
    if extra:
        lines.append(f"📌 <b>Info :</b> {extra}")
    lines.append(f"⏱ <b>Time :</b> <code>{_fmt_t(el)}</code> | <b>ETA:</b> <code>{_fmt_t(eta)}</code>")
    return "\n".join(lines)


def _audit_older_years(prog=None):
    cols = ["year", "tf", "status", "nifty_audit", "sensex_audit", "seconds"]
    rows = []
    valid_years = []
    lines = ["<b>STEP 1: ANGEL ONE DATA AUDIT (2017-2021)</b>"]
    t_aud = time.time()
    total = len(AUDIT_YEARS) * len(TFS_DESC)
    step = 0
    for yr in AUDIT_YEARS:
        yr_ok = True
        tags = []
        for tf in TFS_DESC:
            step += 1
            if prog:
                prog(_ui_card("STEP 1 • DATA AUDIT", f"{yr} • {tf}", step, total, t_aud))
            t0 = time.time()
            try:
                pmb._TF_CACHE.clear()
                pmb._TF_ORDER_USED.clear()
                ld, aud = pmb._fetch_tf(yr, tf, prog=None)
                dt = time.time() - t0
                n_a = aud[0] if len(aud) > 0 else "EMPTY"
                s_a = aud[1] if len(aud) > 1 else "EMPTY"
                ok = bool(aud) and all("MISS:0" in a for a in aud)
                if not ok:
                    yr_ok = False
                st = "MISS:0" if ok else "PARTIAL/MISS"
                nd = n_a.split(":")[1].split("|")[0].strip() if ":" in n_a else "?"
                tags.append(f"{tf}:{nd}({'OK' if ok else 'X'})")
                rows.append([yr, tf, st, n_a, s_a, f"{dt:.1f}"])
                ld.clear()
            except Exception as e:
                dt = time.time() - t0
                yr_ok = False
                tags.append(f"{tf}:ERR")
                rows.append([yr, tf, "ERROR", str(e)[:120], "", f"{dt:.1f}"])
            pmb._TF_CACHE.clear()
            gc.collect()
        if yr_ok:
            valid_years.append(yr)
        lines.append(f"<b>{yr}</b> ({'PASS' if yr_ok else 'SKIP'}): " + " | ".join(tags))
    pmb._send_tg_csv("audit_2017_2021.csv", cols, rows, caption=f"AUTO10YR Step 1 Audit | Valid older years: {valid_years}")
    return valid_years, lines


def _eval_year0_full(sigs_map, loaded, htag, aligned_bias, flbl, rnd, yr_key, out_list, min_trades=10):
    """RAM-safe full scan evaluator: appends only profit > ₹0 & trades >= min_trades."""
    ltf = flbl[1:flbl.index("]")]
    bl = flbl[flbl.index("]") + 2:]
    mode = pwf._mode_of(bl)
    n_rr = len(pmb.RRS)
    tot = [0.0] * n_rr
    rs_sum = [0.0] * n_rr
    wins = [0] * n_rr
    eq = [0.0] * n_rr
    pk = [0.0] * n_rr
    dd = [0.0] * n_rr
    dd_all = [0.0] * n_rr

    for sl_i, slm in enumerate(pmb.SL_MODES):
        for ri in range(n_rr):
            tot[ri] = rs_sum[ri] = dd_all[ri] = 0.0
            wins[ri] = 0
        tr_cnt = 0
        for nm, _, _, _ in pmb.MARKETS:
            raw_sigs = sigs_map.get(nm)
            if not raw_sigs:
                continue
            mkt = loaded[nm]
            day_end = mkt[8]
            b_arr = aligned_bias[nm] if aligned_bias is not None else None
            busy = -1
            for ri in range(n_rr):
                eq[ri] = pk[ri] = dd[ri] = 0.0
            for entry_i, is_l, lv_p in raw_sigs:
                if entry_i <= busy:
                    continue
                if b_arr is not None:
                    b = b_arr[entry_i]
                    if is_l and b != 1: continue
                    if (not is_l) and b != -1: continue
                sim = pmb._get_sim(mkt, is_l, entry_i, lv_p, sl_i)
                if sim is None:
                    continue
                busy = day_end[entry_i]
                tr_cnt += 1
                rs, ps = sim
                for ri in range(n_rr):
                    p = ps[ri]
                    if p > 0:
                        wins[ri] += 1
                    tot[ri] += p
                    rs_sum[ri] += rs[ri]
                    e = eq[ri] + p
                    eq[ri] = e
                    if e > pk[ri]: pk[ri] = e
                    elif pk[ri] - e > dd[ri]: dd[ri] = pk[ri] - e
            for ri in range(n_rr):
                dd_all[ri] += dd[ri]

        if tr_cnt < min_trades:
            continue
        for ri in range(n_rr):
            p = tot[ri]
            if p > 0.0:
                wr = 100.0 * wins[ri] / tr_cnt
                out_list.append({
                    "ltf": ltf, "mode": mode, "bl": bl, "setup": flbl,
                    "round": rnd, "htag": htag, "slm": slm, "rr": pmb.RRS[ri],
                    f"p{yr_key}": p, f"r{yr_key}": rs_sum[ri],
                    f"t{yr_key}": tr_cnt, f"wr{yr_key}": wr, f"d{yr_key}": dd_all[ri],
                })


def _full_19mode_year(year, prog=None):
    t0 = time.time()
    pmb._TF_CACHE.clear()
    pmb._TF_ORDER_USED.clear()
    tf_data, tf_bias, audits = {}, {}, []
    for i, tf in enumerate(TFS_DESC):
        if prog:
            prog(_ui_card(f"STEP 2 • LOAD {year}", f"TF {tf} (MISS:0 check)", i + 1, len(TFS_DESC), t0))
        ld, aud = pmb._fetch_tf(year, tf, prog=None)
        tf_data[tf] = ld
        tf_bias[tf] = pmb._compute_htf_bias(ld)
        ok = "MISS:0" if all("MISS:0" in a for a in aud) else "MISS!"
        nd = aud[0].split(":")[1].split("|")[0].strip() if aud else "?"
        audits.append(f"{tf}:{nd}({ok})")

    winners = []
    total_steps = len(LTF_LIST) * len(r23.ALL_19_MODES)
    step = 0
    yr_key = str(year)[-2:]
    for ltf in LTF_LIST:
        ld = tf_data[ltf]
        htf_list = list(r23.ALL_TFS[r23.ALL_TFS.index(ltf) + 1:])
        aligned_list = [("NONE", None)]
        for htf in htf_list:
            hb = tf_bias[htf]
            for bt in r23.BIAS_KINDS:
                al = {nm: pmb._align_htf(ld[nm][12], hb[nm][0], hb[nm][1][bt]) for nm, _, _, _ in pmb.MARKETS}
                aligned_list.append((f"{htf}:{bt}", al))
        for mode in r23.ALL_19_MODES:
            step += 1
            if prog and (step % 2 == 0 or step == 1 or step == total_steps):
                prog(_ui_card(f"STEP 2 • 19-MODE {year}", f"[{ltf}] {mode}", step, total_steps, t0, kept=len(winners)))
            if mode in r23.R1_MODES:
                rnd = "R1"
                sig_items = pmb._build_signals(mode, ld)
            else:
                rnd = "R2" if mode in r23.R2_MODES else "R3"
                sig_items = r23.build_new_signals(mode, ld)
            for base_lbl, smap in sig_items:
                flbl = f"[{ltf}] {base_lbl}"
                for htag, al in aligned_list:
                    _eval_year0_full(smap, ld, htag, al, flbl, rnd, yr_key, winners, min_trades=10)
            for nm, _, _, _ in pmb.MARKETS:
                ld[nm][14].clear()
        del aligned_list
        gc.collect()

    tf_data.clear()
    tf_bias.clear()
    gc.collect()
    pmb._log(f"AUTO10YR FULL {year} DONE: {len(winners):,} kept in {time.time()-t0:.1f}s")
    return winners, audits


def run_auto_10yr(prog=None):
    t0 = time.time()
    older_valid, aud_lines = _audit_older_years(prog=prog)
    all_years = sorted(set(older_valid) | set(VERIFIED_YEARS))
    y0 = all_years[0]
    pmb._log(f"AUTO10YR START: running {len(all_years)} years -> {all_years}")

    # Step 2: Full 19-mode scan on earliest valid MISS:0 year
    items, a0 = _full_19mode_year(y0, prog=prog)
    done_years = [y0]
    pwf._send_csv_for_stage(
        f"auto10_y{y0}_pos.csv",
        items,
        done_years,
        f"AUTO10YR BASE {y0}: {len(items):,} (>₹0, T>=10) | {' '.join(a0)}",
    )

    # Step 3: Automatic forward waterfall through every remaining year -> 2026
    for yr in all_years[1:]:
        is_last = (yr == all_years[-1])
        filt = None if is_last else 0.0
        if prog:
            prog(_ui_card(f"STEP 3 • WATERFALL {yr}", f"{len(done_years)}/{len(all_years)} yrs done", len(done_years), len(all_years), t0, kept=len(items)))
        items, ay = pwf._run_one_year(yr, items, filt, prog=prog)
        done_years.append(yr)
        fname = f"auto10_FINAL_{len(all_years)}yr_{all_years[0]}_{all_years[-1]}.csv" if is_last else f"auto10_thru_{yr}.csv"
        cap = (
            f"AUTO10YR FINAL ({all_years[0]}-{all_years[-1]}): {len(items):,} setups | {' '.join(ay)}"
            if is_last
            else f"AUTO10YR THRU {yr} ({len(done_years)}/{len(all_years)} yrs >₹0): {len(items):,} | {' '.join(ay)}"
        )
        pwf._send_csv_for_stage(fname, items, done_years, cap)
        if not items:
            break

    dt = time.time() - t0
    lines = [
        f"<b>AUTO {len(all_years)}-YEAR PIPELINE COMPLETE!</b>",
        f"Years: <b>{all_years[0]} → {all_years[-1]}</b> | Time: {dt/60:.1f} min",
        f"Final survivors: <b>{len(items):,}</b>",
        "",
    ] + aud_lines + [""]
    for i, x in enumerate(items[:20], 1):
        lines.append(f"{i}. [{x['round']}] {x['setup']} C:{x['htag']} | {x['slm']} 1:{x['rr']} | {len(all_years)}yr:<b>₹{x.get('_tot',0):+,.0f}</b> MaxDD:₹{x.get('_mdd',0):,.0f}")
    return "\n".join(lines), []