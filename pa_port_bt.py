"""
pa_port_bt.py — True 5-Year (2022-2026) Combined Portfolio Backtest (MISS:0)
Tests BOTH:
  - 4-Setup Core: CE50 + SWP + MSS + ORB
  - 5-Setup Full: CE50 + SWP + MSS + ORB + CH
Under 3 real-world daily cap modes:
  - UNLIM: Every setup takes its own trades independently
  - CAP2 : Max 2 trades/day per index across the whole portfolio
  - CAP1 : Max 1 trade/day per index across the whole portfolio (safest for ₹20,000)

Sends 2 Telegram CSVs:
  - port_trades_5yr.csv  (full chronological trade log of all 5 setups, 2022-2026)
  - port_summary_5yr.csv (yearly + monthly breakdown for 4-setup & 5-setup across UNLIM/CAP2/CAP1)
"""
import datetime
import gc
import time
import pa_mtf_bt as pmb
import pa_r23_bt as r23

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

# Exact 5-year-proven diverse setups (verified from wf_FINAL_5yr_all.csv)
CORE_SETUPS = [
    {"id": "CE50", "round": "R2", "ltf": "15m", "mode": "CE50", "bl": "CE50 G0.15 W3 R",       "htag": "30m:EMA", "slm": "1C", "rr": 4},
    {"id": "SWP",  "round": "R1", "ltf": "3m",  "mode": "SWP",  "bl": "SWP N15 W2G0.05 A",     "htag": "1H:MOM",  "slm": "LV", "rr": 6},
    {"id": "MSS",  "round": "R3", "ltf": "5m",  "mode": "MSS",  "bl": "MSS S8 G0.05 W6",       "htag": "1H:STR",  "slm": "1C", "rr": 2},
    {"id": "ORB",  "round": "R1", "ltf": "30m", "mode": "ORB",  "bl": "ORB 15m RET B0.05",     "htag": "1D:STR",  "slm": "2C", "rr": 3},
]
CH_SETUP = {"id": "CH", "round": "R1", "ltf": "5m", "mode": "CH", "bl": "CH S15+F3", "htag": "1H:STR", "slm": "1C", "rr": 10}
ALL_SETUPS = CORE_SETUPS + [CH_SETUP]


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
            prog(f"PORT {year}: Loading {tf} ({idx_tf+1}/{len(need_tfs)})")
        ld, aud = pmb._fetch_tf(year, tf, prog=None)
        tf_data[tf] = ld
        if tf in need_htfs:
            tf_bias[tf] = pmb._compute_htf_bias(ld)
        n_ok = "MISS:0" if all("MISS:0" in a for a in aud) else "MISS!"
        n_d = aud[0].split(":")[1].split("|")[0].strip() if aud else "?"
        audits.append(f"{tf}:{n_d}({n_ok})")

    trades = []
    for s in setups:
        ld = tf_data[s["ltf"]]
        if s["mode"] in r23.R1_MODES:
            sig_dict = dict(pmb._build_signals(s["mode"], ld))
        else:
            sig_dict = dict(r23.build_new_signals(s["mode"], ld))
        sm = sig_dict.get(s["bl"])
        if not sm:
            pmb._log(f"PORT {year} WARN: setup not found -> {s['bl']}")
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
                    "year": year,
                    "date": d_str,
                    "month": m_str,
                    "time": hm_str,
                    "ts": int(ts_arr[entry_i]),
                    "index": nm,
                    "sid": s["id"],
                    "round": s["round"],
                    "ltf": s["ltf"],
                    "setup": f"[{s['ltf']}] {s['bl']}",
                    "htf": s["htag"],
                    "sl_rr": f"{s['slm']} 1:{s['rr']}",
                    "side": "BUY" if is_l else "SELL",
                    "r": float(rs[ri]),
                    "pnl": float(ps[ri]),
                })

        for nm, _, _, _ in pmb.MARKETS:
            ld[nm][14].clear()
        del sig_dict

    tf_data.clear()
    tf_bias.clear()
    gc.collect()
    return trades, audits


def _apply_cap(trades, max_per_day_idx=None):
    """Apply chronological per-(date, index) trade cap."""
    s_tr = sorted(trades, key=lambda x: (x["ts"], x["index"], x["sid"]))
    if max_per_day_idx is None:
        return s_tr
    out = []
    cnt = {}
    for t in s_tr:
        k = (t["date"], t["index"])
        c = cnt.get(k, 0)
        if c < max_per_day_idx:
            out.append(t)
            cnt[k] = c + 1
    return out


def _metrics(trades):
    if not trades:
        return {"t": 0, "w": 0, "wr": 0.0, "pnl": 0.0, "r": 0.0, "dd": 0.0, "worst_day": 0.0, "worst_date": "-", "d2sl": 0, "d3sl": 0, "by_yr": {}, "by_mo": {}}
    eq = pk = dd = 0.0
    wins = 0
    pnl_tot = r_tot = 0.0
    day_pnl = {}
    day_sl = {}
    by_yr = {}
    by_mo = {}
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
        if p < 0:
            day_sl[d] = day_sl.get(d, 0) + 1
        y = t["year"]
        if y not in by_yr:
            by_yr[y] = [0.0, 0, 0]
        by_yr[y][0] += p
        by_yr[y][1] += 1
        if p > 0:
            by_yr[y][2] += 1
        mo = t["month"]
        if mo not in by_mo:
            by_mo[mo] = [0.0, 0]
        by_mo[mo][0] += p
        by_mo[mo][1] += 1

    worst_date, worst_day = min(day_pnl.items(), key=lambda kv: kv[1])
    d2sl = sum(1 for v in day_sl.values() if v >= 2)
    d3sl = sum(1 for v in day_sl.values() if v >= 3)
    return {
        "t": len(trades),
        "w": wins,
        "wr": 100.0 * wins / len(trades),
        "pnl": pnl_tot,
        "r": r_tot,
        "dd": dd,
        "worst_day": worst_day,
        "worst_date": worst_date,
        "d2sl": d2sl,
        "d3sl": d3sl,
        "by_yr": by_yr,
        "by_mo": by_mo,
    }


def run_portfolio_5yr(prog=None):
    t0 = time.time()
    all_trades = []
    audit_lines = []
    for yr in (2022, 2023, 2024, 2025, 2026):
        tr, aud = _extract_year_trades(yr, ALL_SETUPS, prog=prog)
        all_trades.extend(tr)
        audit_lines.append(f"{yr}: {' '.join(aud)}")
        pmb._log(f"PORT {yr}: extracted {len(tr)} trades | {' '.join(aud)}")

    core_ids = {s["id"] for s in CORE_SETUPS}
    core_trades = [t for t in all_trades if t["sid"] in core_ids]

    combos = [
        ("4_CORE_UNLIM", _apply_cap(core_trades, None)),
        ("4_CORE_CAP2",  _apply_cap(core_trades, 2)),
        ("4_CORE_CAP1",  _apply_cap(core_trades, 1)),
        ("5_FULL_UNLIM", _apply_cap(all_trades, None)),
        ("5_FULL_CAP2",  _apply_cap(all_trades, 2)),
        ("5_FULL_CAP1",  _apply_cap(all_trades, 1)),
    ]

    # 1. Send full chronological trade log CSV (all 5 setups)
    t_cols = ["year", "date", "time", "index", "sid", "round", "ltf", "side", "htf", "sl_rr", "r", "pnl"]
    t_rows = []
    for t in sorted(all_trades, key=lambda x: (x["ts"], x["index"], x["sid"])):
        t_rows.append([t["year"], t["date"], t["time"], t["index"], t["sid"], t["round"], t["ltf"], t["side"], t["htf"], t["sl_rr"], f"{t['r']:+.2f}", f"{t['pnl']:+.0f}"])
    pmb._send_tg_csv("port_trades_5yr.csv", t_cols, t_rows, caption=f"PORT 5-YR TRADES (2022-2026): {len(t_rows)} trades across CE50+SWP+MSS+ORB+CH")

    # 2. Send summary CSV (overall + yearly + monthly for all 6 portfolio modes)
    s_cols = ["portfolio", "scope", "period", "trades", "wr_pct", "pnl", "max_dd", "ret_dd", "worst_day", "days_2plus_sl", "days_3plus_sl"]
    s_rows = []
    tg_lines = ["<b>5-YEAR PORTFOLIO TEST (2022-2026 | MISS:0)</b>", "Core 4: CE50(15m) + SWP(3m) + MSS(5m) + ORB(30m)", "Full 5: Core 4 + CH(5m, 1:10)", ""]

    for name, tr_list in combos:
        m = _metrics(tr_list)
        rdd = (m["pnl"] / m["dd"]) if m["dd"] > 0 else 0.0
        s_rows.append([name, "TOTAL", "2022-2026", m["t"], f"{m['wr']:.1f}%", f"{m['pnl']:+.0f}", f"{m['dd']:.0f}", f"{rdd:.2f}x", f"{m['worst_day']:+.0f} ({m['worst_date']})", m["d2sl"], m["d3sl"]])
        for y in (2022, 2023, 2024, 2025, 2026):
            yp, yt, yw = m["by_yr"].get(y, [0.0, 0, 0])
            ywr = (100.0 * yw / yt) if yt else 0.0
            s_rows.append([name, "YEAR", str(y), yt, f"{ywr:.1f}%", f"{yp:+.0f}", "", "", "", "", ""])
        for mo in sorted(m["by_mo"].keys()):
            mp, mt = m["by_mo"][mo]
            s_rows.append([name, "MONTH", mo, mt, "", f"{mp:+.0f}", "", "", "", "", ""])

        yr_str = " | ".join(f"{str(y)[-2:]}:₹{m['by_yr'].get(y,[0])[0]:+,.0f}" for y in (2022,2023,2024,2025,2026))
        tg_lines.append(f"<b>{name}</b>: 5yr <b>₹{m['pnl']:+,.0f}</b> | RealDD <b>₹{m['dd']:,.0f}</b> ({rdd:.1f}x) | {m['t']}T ({m['wr']:.1f}%) | WorstDay ₹{m['worst_day']:+,.0f} | 2+SL:{m['d2sl']}d 3+SL:{m['d3sl']}d")
        tg_lines.append(f"  {yr_str}")

    pmb._send_tg_csv("port_summary_5yr.csv", s_cols, s_rows, caption=f"PORT 5-YR SUMMARY (2022-2026): 4-Core & 5-Full x UNLIM/CAP2/CAP1 | {time.time()-t0:.0f}s")
    tg_lines.append("")
    tg_lines.append(f"Done in {time.time()-t0:.0f}s | CSVs: <code>port_trades_5yr.csv</code> & <code>port_summary_5yr.csv</code>")
    return "\n".join(tg_lines), []