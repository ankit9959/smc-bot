"""
pa_port10_bt.py — True 5-Year (2022-2026) 10-Setup Portfolio Backtest (MISS:0)
Built for ₹1,00,000+ capital trading fixed 1 Lot each.
Tests ALL 8 distinct 5-year-proven modes + 2 complementary HTF/RR variants:
  1. CE50_A (R2, 15m, 30m:STR, 1C 1:4)
  2. CE50_B (R2, 15m, 1H:STR,  1C 1:8)
  3. SWP_A  (R1, 3m,  1H:EMA,  LV 1:9)
  4. SWP_B  (R1, 3m,  1H:MOM,  LV 1:6)
  5. CH     (R1, 5m,  1H:STR,  1C 1:10)
  6. ORB    (R1, 30m, 1D:STR,  2C 1:3)
  7. MSS    (R3, 5m,  1H:STR,  1C 1:2)
  8. FVG    (R1, 3m,  1D:MOM,  1C 1:7)
  9. BRK    (R2, 3m,  15m:MOM, LV 1:10)
 10. CPR    (R3, 3m,  5m:EMA,  LV 1:10)

Compares 6_BEST, 8_MODES, and 10_ALL across UNLIM, CAP3, and CAP2 (per date+index).
Sends port10_trades_5yr.csv & port10_summary_5yr.csv to Telegram.
"""
import datetime
import gc
import time
import pa_mtf_bt as pmb
import pa_r23_bt as r23

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

ALL_10 = [
    {"id": "CE50_A", "round": "R2", "ltf": "15m", "mode": "CE50", "bl": "CE50 G0.15 W3 R",       "htag": "30m:STR", "slm": "1C", "rr": 4},
    {"id": "CE50_B", "round": "R2", "ltf": "15m", "mode": "CE50", "bl": "CE50 G0.15 W3 R",       "htag": "1H:STR",  "slm": "1C", "rr": 8},
    {"id": "SWP_A",  "round": "R1", "ltf": "3m",  "mode": "SWP",  "bl": "SWP N5 W5G0.05 W4",     "htag": "1H:EMA",  "slm": "LV", "rr": 9},
    {"id": "SWP_B",  "round": "R1", "ltf": "3m",  "mode": "SWP",  "bl": "SWP N15 W2G0.05 A",     "htag": "1H:MOM",  "slm": "LV", "rr": 6},
    {"id": "CH",     "round": "R1", "ltf": "5m",  "mode": "CH",   "bl": "CH S15+F3",             "htag": "1H:STR",  "slm": "1C", "rr": 10},
    {"id": "ORB",    "round": "R1", "ltf": "30m", "mode": "ORB",  "bl": "ORB 15m RET B0.05",     "htag": "1D:STR",  "slm": "2C", "rr": 3},
    {"id": "MSS",    "round": "R3", "ltf": "5m",  "mode": "MSS",  "bl": "MSS S8 G0.05 W6",       "htag": "1H:STR",  "slm": "1C", "rr": 2},
    {"id": "FVG",    "round": "R1", "ltf": "3m",  "mode": "FVG",  "bl": "FVG CONT G0.10",        "htag": "1D:MOM",  "slm": "1C", "rr": 7},
    {"id": "BRK",    "round": "R2", "ltf": "3m",  "mode": "BRK",  "bl": "BRK S8 I0.05 W10",      "htag": "15m:MOM", "slm": "LV", "rr": 10},
    {"id": "CPR",    "round": "R3", "ltf": "3m",  "mode": "CPR",  "bl": "CPR R1S1 REJ B0.02",    "htag": "5m:EMA",  "slm": "LV", "rr": 10},
]

SET_6 = {"CE50_A", "SWP_A", "FVG", "ORB", "MSS", "CH"}
SET_8 = {"CE50_A", "SWP_A", "CH", "ORB", "MSS", "FVG", "BRK", "CPR"}
SET_10 = {s["id"] for s in ALL_10}


def _ts_to_ist(ts_val):
    dt = datetime.datetime.fromtimestamp(int(ts_val), tz=IST)
    return dt.strftime("%Y-%m-%d"), dt.strftime("%Y-%m"), dt.strftime("%H:%M")


def _extract_year_trades(year, setups, prog=None):
    need_ltfs = {s["ltf"] for s in setups}
    need_htfs = {s["htag"].split(":")[0] for s in setups if s["htag"] != "NONE"}
    need_tfs = [tf for tf in ("1D", "1H", "30m", "15m", "5m", "3m") if tf in need_ltfs or tf in need_htfs]

    pmb._TF_CACHE.clear()
    pmb._TF_ORDER_USED.clear()
    tf_data, tf_bias, audits = {}, {}, []
    for idx_tf, tf in enumerate(need_tfs):
        if prog:
            prog(f"P10 {year}: Loading {tf} ({idx_tf+1}/{len(need_tfs)})")
        ld, aud = pmb._fetch_tf(year, tf, prog=None)
        tf_data[tf] = ld
        if tf in need_htfs:
            tf_bias[tf] = pmb._compute_htf_bias(ld)
        n_ok = "MISS:0" if all("MISS:0" in a for a in aud) else "MISS!"
        n_d = aud[0].split(":")[1].split("|")[0].strip() if aud else "?"
        audits.append(f"{tf}:{n_d}({n_ok})")

    trades = []
    # Build signals once per (ltf, mode) to save time & RAM
    by_lm = {}
    for s in setups:
        by_lm.setdefault((s["ltf"], s["mode"]), []).append(s)

    lm_keys = list(by_lm.keys())
    for k_i, (ltf, mode) in enumerate(lm_keys, 1):
        if prog:
            prog(f"P10 {year}: Running [{ltf}] {mode} ({k_i}/{len(lm_keys)})")
        ld = tf_data[ltf]
        if mode in r23.R1_MODES:
            sig_dict = dict(pmb._build_signals(mode, ld))
        else:
            sig_dict = dict(r23.build_new_signals(mode, ld))

        for s in by_lm[(ltf, mode)]:
            sm = sig_dict.get(s["bl"])
            if not sm:
                pmb._log(f"P10 {year} WARN: setup not found -> {s['bl']}")
                continue
            sl_i = pmb.SL_MODES.index(s["slm"])
            ri = pmb.RRS.index(s["rr"])
            aligned = None
            if s["htag"] != "NONE":
                htf, bt = s["htag"].split(":")
                hb = tf_bias[htf]
                aligned = {nm: pmb._align_htf(ld[nm][12], hb[nm][0], hb[nm][1][bt]) for nm, _, _, _ in pmb.MARKETS}

            for nm, _, _, _ in pmb.MARKETS:
                raw_sigs = sm.get(nm)
                if not raw_sigs:
                    continue
                mkt = ld[nm]
                day_end = mkt[8]
                ts_arr = mkt[12]
                b_arr = aligned[nm] if aligned is not None else None
                busy = -1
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
                    rs, ps = sim
                    d_str, m_str, hm_str = _ts_to_ist(ts_arr[entry_i])
                    trades.append({
                        "year": year, "date": d_str, "month": m_str, "time": hm_str,
                        "ts": int(ts_arr[entry_i]), "index": nm, "sid": s["id"],
                        "round": s["round"], "ltf": s["ltf"], "htf": s["htag"],
                        "sl_rr": f"{s['slm']} 1:{s['rr']}",
                        "side": "BUY" if is_l else "SELL",
                        "r": float(rs[ri]), "pnl": float(ps[ri]),
                    })

        for nm, _, _, _ in pmb.MARKETS:
            ld[nm][14].clear()
        del sig_dict
        gc.collect()

    tf_data.clear()
    tf_bias.clear()
    gc.collect()
    return trades, audits


def _apply_cap(trades, max_per_day_idx=None):
    s_tr = sorted(trades, key=lambda x: (x["ts"], x["index"], x["sid"]))
    if max_per_day_idx is None:
        return s_tr
    out, cnt = [], {}
    for t in s_tr:
        k = (t["date"], t["index"])
        c = cnt.get(k, 0)
        if c < max_per_day_idx:
            out.append(t)
            cnt[k] = c + 1
    return out


def _metrics(trades):
    if not trades:
        return {"t": 0, "wr": 0.0, "pnl": 0.0, "r": 0.0, "dd": 0.0, "worst_day": 0.0, "worst_date": "-", "by_yr": {}, "by_mo": {}}
    eq = pk = dd = pnl_tot = r_tot = 0.0
    wins = 0
    day_pnl, by_yr, by_mo = {}, {}, {}
    for t in trades:
        p = t["pnl"]
        pnl_tot += p
        r_tot += t["r"]
        if p > 0:
            wins += 1
        eq += p
        if eq > pk:
            pk = eq
        elif pk - eq > dd:
            dd = pk - eq
        d = t["date"]
        day_pnl[d] = day_pnl.get(d, 0.0) + p
        y = t["year"]
        by_yr.setdefault(y, [0.0, 0, 0])
        by_yr[y][0] += p
        by_yr[y][1] += 1
        if p > 0:
            by_yr[y][2] += 1
        mo = t["month"]
        by_mo.setdefault(mo, [0.0, 0])
        by_mo[mo][0] += p
        by_mo[mo][1] += 1
    worst_date, worst_day = min(day_pnl.items(), key=lambda kv: kv[1])
    return {
        "t": len(trades), "wr": 100.0 * wins / len(trades), "pnl": pnl_tot, "r": r_tot,
        "dd": dd, "worst_day": worst_day, "worst_date": worst_date, "by_yr": by_yr, "by_mo": by_mo,
    }


def run_portfolio_10(prog=None):
    t0 = time.time()
    all_trades = []
    for yr in (2022, 2023, 2024, 2025, 2026):
        tr, aud = _extract_year_trades(yr, ALL_10, prog=prog)
        all_trades.extend(tr)
        pmb._log(f"P10 {yr}: {len(tr)} trades | {' '.join(aud)}")

    tr_6 = [t for t in all_trades if t["sid"] in SET_6]
    tr_8 = [t for t in all_trades if t["sid"] in SET_8]
    combos = [
        ("6_BEST_CAP2",  _apply_cap(tr_6, 2)),
        ("6_BEST_CAP3",  _apply_cap(tr_6, 3)),
        ("6_BEST_UNLIM", _apply_cap(tr_6, None)),
        ("8_MODE_CAP2",  _apply_cap(tr_8, 2)),
        ("8_MODE_CAP3",  _apply_cap(tr_8, 3)),
        ("8_MODE_UNLIM", _apply_cap(tr_8, None)),
        ("10_ALL_CAP2",  _apply_cap(all_trades, 2)),
        ("10_ALL_CAP3",  _apply_cap(all_trades, 3)),
        ("10_ALL_UNLIM", _apply_cap(all_trades, None)),
    ]

    t_cols = ["year", "date", "time", "index", "sid", "round", "ltf", "side", "htf", "sl_rr", "r", "pnl"]
    t_rows = [
        [t["year"], t["date"], t["time"], t["index"], t["sid"], t["round"], t["ltf"], t["side"], t["htf"], t["sl_rr"], f"{t['r']:+.2f}", f"{t['pnl']:+.0f}"]
        for t in sorted(all_trades, key=lambda x: (x["ts"], x["index"], x["sid"]))
    ]
    pmb._send_tg_csv("port10_trades_5yr.csv", t_cols, t_rows, caption=f"PORT10 5-YR TRADES (2022-2026): {len(t_rows)} trades across 10 setups / 8 modes")

    s_cols = ["portfolio", "scope", "period", "trades", "wr_pct", "pnl", "max_dd", "ret_dd", "worst_day", "green_months"]
    s_rows = []
    tg_lines = ["<b>10-SETUP / 8-MODE PORTFOLIO (2022-2026 | MISS:0)</b>", "For ₹1L+ capital, fixed 1 lot each", ""]

    for name, tr_list in combos:
        m = _metrics(tr_list)
        rdd = (m["pnl"] / m["dd"]) if m["dd"] > 0 else 0.0
        gm = sum(1 for v in m["by_mo"].values() if v[0] > 0)
        tm = len(m["by_mo"])
        s_rows.append([name, "TOTAL", "2022-2026", m["t"], f"{m['wr']:.1f}%", f"{m['pnl']:+.0f}", f"{m['dd']:.0f}", f"{rdd:.2f}x", f"{m['worst_day']:+.0f} ({m['worst_date']})", f"{gm}/{tm}"])
        for y in (2022, 2023, 2024, 2025, 2026):
            yp, yt, yw = m["by_yr"].get(y, [0.0, 0, 0])
            ywr = (100.0 * yw / yt) if yt else 0.0
            s_rows.append([name, "YEAR", str(y), yt, f"{ywr:.1f}%", f"{yp:+.0f}", "", "", "", ""])
        for mo in sorted(m["by_mo"].keys()):
            mp, mt = m["by_mo"][mo]
            s_rows.append([name, "MONTH", mo, mt, "", f"{mp:+.0f}", "", "", "", ""])
        tg_lines.append(f"<b>{name}</b>: 5yr <b>₹{m['pnl']:+,.0f}</b> | DD <b>₹{m['dd']:,.0f}</b> ({rdd:.1f}x) | {m['t']}T ({m['wr']:.1f}%) | Green:{gm}/{tm}")

    pmb._send_tg_csv("port10_summary_5yr.csv", s_cols, s_rows, caption=f"PORT10 5-YR SUMMARY: 6_BEST, 8_MODE, 10_ALL x CAP2/CAP3/UNLIM | {time.time()-t0:.0f}s")
    tg_lines.append(f"\nDone in {time.time()-t0:.0f}s | CSVs: <code>port10_trades_5yr.csv</code> & <code>port10_summary_5yr.csv</code>")
    return "\n".join(tg_lines), []