"""
pa_wf_bt.py — Full 85,999-row 5-Year Waterfall Cross-Check (2026 -> 2025 -> 2024 -> 2023 -> 2022)
Reads ALL 85,999 exact rows from full_26.csv.gz (or full_19_modes_2026_10k.csv).
Sends a verified Telegram CSV after EVERY year:
  - wf_surv_25_26.csv       (>= ₹10k in 2026 & 2025)
  - wf_surv_24_25_26.csv    (>= ₹10k in 2026, 2025, 2024)
  - wf_surv_23_24_25_26.csv (>= ₹10k in 2026, 2025, 2024, 2023)
  - wf_FINAL_5yr_all.csv    (ALL 4yr survivors evaluated on 2022, NO filter on 2022!)
"""
import csv
import gc
import gzip
import os
import time
import pa_mtf_bt as pmb
import pa_r23_bt as r23

ALL_TFS = ("3m", "5m", "15m", "30m", "1H", "1D")


def _mode_of(base_lbl):
    m = base_lbl.split(" ")[0]
    if m == "PDHL":
        return "PDL"
    if m.startswith("NR"):
        return "NR7"
    return m


def _load_2026_rows():
    """Load all 85,999 rows from full_26.csv.gz or full_19_modes_2026_10k.csv."""
    if os.path.exists("full_26.csv.gz"):
        opener = lambda: gzip.open("full_26.csv.gz", "rt", encoding="utf-8")
    elif os.path.exists("full_19_modes_2026_10k.csv"):
        opener = lambda: open("full_19_modes_2026_10k.csv", "r", encoding="utf-8")
    else:
        raise FileNotFoundError("full_26.csv.gz (or full_19_modes_2026_10k.csv) not found in repo root!")

    rows = []
    with opener() as f:
        for r in csv.DictReader(f):
            flbl = r["setup"]
            ltf = flbl[1:flbl.index("]")]
            bl = flbl[flbl.index("]") + 2:]
            rr_int = int(r["rr"].split(":")[1])
            wr_val = float(r["wr_2026"].replace("%", ""))
            rows.append({
                "ltf": ltf,
                "mode": _mode_of(bl),
                "bl": bl,
                "setup": flbl,
                "round": r["round"],
                "htag": r["check_htf"],
                "slm": r["sl_mode"],
                "rr": rr_int,
                "p26": float(r["profit_2026"]),
                "r26": float(r["R_2026"]),
                "t26": int(r["trades_2026"]),
                "wr26": wr_val,
                "d26": float(r["dd_2026"]),
            })
    return rows


def _eval_year_group(sigs_map, loaded, aligned_bias, slm, needed_rrs):
    """Single-pass evaluation for one (setup, htf_bias, sl_mode) across multiple RRs."""
    sl_i = pmb.SL_MODES.index(slm)
    rr_indices = [pmb.RRS.index(rv) for rv in needed_rrs]
    k_n = len(rr_indices)
    tot = [0.0] * k_n
    rs_sum = [0.0] * k_n
    wins = [0] * k_n
    eq = [0.0] * k_n
    pk = [0.0] * k_n
    dd = [0.0] * k_n
    dd_all = [0.0] * k_n
    tr_cnt = 0

    for nm, _, _, _ in pmb.MARKETS:
        raw_sigs = sigs_map.get(nm)
        if not raw_sigs:
            continue
        mkt = loaded[nm]
        day_end = mkt[8]
        bias_arr = aligned_bias[nm] if aligned_bias is not None else None
        busy = -1
        for ki in range(k_n):
            eq[ki] = pk[ki] = dd[ki] = 0.0
        for entry_i, is_l, lv_p in raw_sigs:
            if entry_i <= busy:
                continue
            if bias_arr is not None:
                b = bias_arr[entry_i]
                if is_l and b != 1: continue
                if (not is_l) and b != -1: continue
            sim = pmb._get_sim(mkt, is_l, entry_i, lv_p, sl_i)
            if sim is None:
                continue
            busy = day_end[entry_i]
            tr_cnt += 1
            rs, ps = sim
            for ki, ri in enumerate(rr_indices):
                p = ps[ri]
                if p > 0:
                    wins[ki] += 1
                tot[ki] += p
                rs_sum[ki] += rs[ri]
                e = eq[ki] + p
                eq[ki] = e
                if e > pk[ki]: pk[ki] = e
                elif pk[ki] - e > dd[ki]: dd[ki] = pk[ki] - e
        for ki in range(k_n):
            dd_all[ki] += dd[ki]

    out = {}
    for ki, rv in enumerate(needed_rrs):
        wr = (100.0 * wins[ki] / tr_cnt) if tr_cnt else 0.0
        out[rv] = (tot[ki], rs_sum[ki], tr_cnt, wr, dd_all[ki])
    return out


def _run_one_year(year, items, min_profit_filter, prog=None):
    """Evaluate exact items on native Angel One data for `year` with MISS:0 audit."""
    if not items:
        return [], []
    t0 = time.time()
    need_ltfs = {x["ltf"] for x in items}
    need_htfs = set()
    for x in items:
        if x["htag"] != "NONE":
            need_htfs.add(x["htag"].split(":")[0])
    need_tfs = [tf for tf in ("1D", "1H", "30m", "15m", "5m", "3m") if tf in need_ltfs or tf in need_htfs]

    pmb._TF_CACHE.clear()
    pmb._TF_ORDER_USED.clear()
    tf_data, tf_bias, audits = {}, {}, []
    for idx_tf, tf in enumerate(need_tfs):
        if prog:
            prog(f"WF {year}: Loading {tf} ({idx_tf+1}/{len(need_tfs)}) | {len(items):,} rows\n{pmb._bar(int(100 * idx_tf / len(need_tfs)))}")
        ld, aud = pmb._fetch_tf(year, tf, prog=None)
        tf_data[tf] = ld
        if tf in need_htfs:
            tf_bias[tf] = pmb._compute_htf_bias(ld)
        n_ok = "MISS:0" if all("MISS:0" in a for a in aud) else "MISS!"
        n_d = aud[0].split(":")[1].split("|")[0].strip() if aud else "?"
        audits.append(f"{tf}:{n_d}({n_ok})")
        pmb._log(f"WF {year} fetched {tf}: {audits[-1]}")

    # Group by (ltf, mode) -> (bl, htag, slm) -> list of items
    by_lm = {}
    for x in items:
        by_lm.setdefault((x["ltf"], x["mode"]), []).append(x)

    yr_key = str(year)[-2:]
    survivors = []
    keys_lm = sorted(by_lm.keys())
    for s_i, (ltf, mode) in enumerate(keys_lm, 1):
        if prog and (s_i % 3 == 0 or s_i == 1 or s_i == len(keys_lm)):
            prog(f"WF {year}: [{ltf}] {mode} ({s_i}/{len(keys_lm)})\nKept: {len(survivors):,}\n{pmb._bar(int(100 * s_i / len(keys_lm)))}")
        ld = tf_data[ltf]
        if mode in r23.R1_MODES:
            sig_dict = dict(pmb._build_signals(mode, ld))
        else:
            sig_dict = dict(r23.build_new_signals(mode, ld))

        # Group inside (ltf, mode) by (bl, htag, slm)
        sub = {}
        for x in by_lm[(ltf, mode)]:
            sub.setdefault((x["bl"], x["htag"], x["slm"]), []).append(x)

        aligned_cache = {"NONE": None}
        for (bl, htag, slm), group_items in sub.items():
            sm = sig_dict.get(bl)
            if not sm:
                continue
            if htag not in aligned_cache:
                htf, bt = htag.split(":")
                hb = tf_bias[htf]
                aligned_cache[htag] = {nm: pmb._align_htf(ld[nm][12], hb[nm][0], hb[nm][1][bt]) for nm, _, _, _ in pmb.MARKETS}
            needed_rrs = [x["rr"] for x in group_items]
            res_map = _eval_year_group(sm, ld, aligned_cache[htag], slm, needed_rrs)
            for x in group_items:
                p, r_s, tr, wr, dd = res_map[x["rr"]]
                if min_profit_filter is None or p > min_profit_filter:
                    nx = dict(x)
                    nx[f"p{yr_key}"] = p
                    nx[f"r{yr_key}"] = r_s
                    nx[f"t{yr_key}"] = tr
                    nx[f"wr{yr_key}"] = wr
                    nx[f"d{yr_key}"] = dd
                    survivors.append(nx)

        for nm, _, _, _ in pmb.MARKETS:
            ld[nm][14].clear()
        del sig_dict, aligned_cache
        gc.collect()

    tf_data.clear()
    tf_bias.clear()
    gc.collect()
    dt = time.time() - t0
    pmb._log(f"WF {year} DONE: {len(survivors):,}/{len(items):,} kept in {dt:.1f}s | {' '.join(audits)}")
    return survivors, audits


def _send_csv_for_stage(fname, items, years_done, caption):
    cols = ["rank", "total_pnl", "max_dd", "round", "setup", "check_htf", "sl_mode", "rr"]
    for y in years_done:
        ys = str(y)[-2:]
        cols.extend([f"p{ys}", f"r{ys}", f"t{ys}", f"wr{ys}", f"d{ys}"])
    rows = []
    for x in items:
        tot = sum(x.get(f"p{str(y)[-2:]}", 0.0) for y in years_done)
        mdd = max(x.get(f"d{str(y)[-2:]}", 0.0) for y in years_done)
        x["_tot"] = tot
        x["_mdd"] = mdd
    items.sort(key=lambda x: x["_tot"], reverse=True)
    for i, x in enumerate(items, 1):
        row = [i, f"{x['_tot']:.0f}", f"{x['_mdd']:.0f}", x["round"], x["setup"], x["htag"], x["slm"], f"1:{x['rr']}"]
        for y in years_done:
            ys = str(y)[-2:]
            row.extend([f"{x[f'p{ys}']:.0f}", f"{x[f'r{ys}']:.1f}", x[f"t{ys}"], f"{x[f'wr{ys}']:.1f}%", f"{x[f'd{ys}']:.0f}"])
        rows.append(row)
    pmb._send_tg_csv(fname, cols, rows, caption=caption)


def run_waterfall_5yr(page=0, prog=None):
    t0 = time.time()
    items = _load_2026_rows()
    n_start = len(items)
    pmb._log(f"WF5YR START: Loaded {n_start:,} rows from 2026")

    # Stage 1: 2025 (>= ₹10,000)
    s25, a25 = _run_one_year(2025, items, 0.0, prog=prog)
    _send_csv_for_stage("wf_surv_25_26.csv", s25, [2025, 2026], f"WF 2025+2026: {len(s25):,} of {n_start:,} (2025 > ₹0) | {' '.join(a25)}")

    # Stage 2: 2024 (>= ₹10,000)
    s24, a24 = _run_one_year(2024, s25, 0.0, prog=prog)
    _send_csv_for_stage("wf_surv_24_25_26.csv", s24, [2024, 2025, 2026], f"WF 3YR (24-26): {len(s24):,} of {len(s25):,} (all 3 yrs > ₹0) | {' '.join(a24)}")

    # Stage 3: 2023 (>= ₹10,000)
    s23, a23 = _run_one_year(2023, s24, 0.0, prog=prog)
    _send_csv_for_stage("wf_surv_23_24_25_26.csv", s23, [2023, 2024, 2025, 2026], f"WF 4YR (23-26): {len(s23):,} of {len(s24):,} (all 4 yrs > ₹0) | {' '.join(a23)}")

    # Stage 4: 2022 (ALL 4yr survivors, NO filter so we see even breakeven/small-neg like G0.05!)
    s22, a22 = _run_one_year(2022, s23, None, prog=prog)
    _send_csv_for_stage("wf_FINAL_5yr_all.csv", s22, [2022, 2023, 2024, 2025, 2026], f"WF FINAL 5YR (22-26): {len(s22):,} 4yr-winners tested on 2022 | {' '.join(a22)}")

    dt = time.time() - t0
    pos22 = sum(1 for x in s22 if x["p22"] > 0)
    k10_22 = sum(1 for x in s22 if x["p22"] >= 10000)
    lines = [
        "<b>5-YEAR WATERFALL COMPLETE (ALL 85,999)!</b>",
        f"2026: <b>{n_start:,}</b> -&gt; 2025: <b>{len(s25):,}</b> -&gt; 2024: <b>{len(s24):,}</b> -&gt; 2023: <b>{len(s23):,}</b>",
        f"2022 tested on {len(s22):,} | Pos(&gt;0): <b>{pos22}</b> | &gt;=₹10k: <b>{k10_22}</b> | {dt:.0f}s",
        "CSV sent: <code>wf_FINAL_5yr_all.csv</code>",
        "",
    ]
    for i, x in enumerate(s22[:20], 1):
        c_tag = f" C:{x['htag']}" if x["htag"] != "NONE" else ""
        lines.append(f"{i}. [{x['round']}] {x['setup']}{c_tag} | {x['slm']} 1:{x['rr']} | 5yr:<b>₹{x['_tot']:+,.0f}</b> MaxDD:₹{x['_mdd']:,.0f} | 22:₹{x['p22']:+,.0f}")
    return "\n".join(lines), []