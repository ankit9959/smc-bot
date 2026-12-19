"""
pa_port_final.py — FINAL 3-Portfolio x 7-Cap (Cap 1..6 + Cap 0=UNLIM) Backtest
Evaluates AW16 (All-Weather 16), MOD20 (Modern 5-yr 20), and OLD10 (prior 10)
across BOTH 10-Yr (2017-2026) AND Modern 5-Yr (2022-2026), MISS:0!
Sends port_FINAL_summary.csv to Telegram.
"""
import csv
import gc
import io
import time
import pa_auto10yr as a10
import pa_port10_bt as p10
import pa_xtest1000 as xt

ALL_YEARS = list(range(2017, 2027))
CAPS = [1, 2, 3, 4, 5, 6, 0]  # 0 = Unlimited (no daily cap)

AW16 = [
  {
    "id": "AW_01",
    "round": "R1",
    "ltf": "5m",
    "mode": "CH",
    "bl": "CH S15+F5",
    "htag": "1D:STR",
    "slm": "2C",
    "rr": 10
  },
  {
    "id": "AW_02",
    "round": "R3",
    "ltf": "3m",
    "mode": "GAP",
    "bl": "GAP FILL G0.75 T",
    "htag": "1H:STR",
    "slm": "LV",
    "rr": 2
  },
  {
    "id": "AW_03",
    "round": "R3",
    "ltf": "5m",
    "mode": "MSS",
    "bl": "MSS S12 G0.08 W6",
    "htag": "1H:STR",
    "slm": "1C",
    "rr": 4
  },
  {
    "id": "AW_04",
    "round": "R1",
    "ltf": "3m",
    "mode": "SWP",
    "bl": "SWP N5 W5G0.05 W4",
    "htag": "5m:EMA",
    "slm": "1C",
    "rr": 8
  },
  {
    "id": "AW_05",
    "round": "R3",
    "ltf": "15m",
    "mode": "GAP",
    "bl": "GAP GO G0.75 C",
    "htag": "1H:EMA",
    "slm": "2C",
    "rr": 3
  },
  {
    "id": "AW_06",
    "round": "R2",
    "ltf": "3m",
    "mode": "BRK",
    "bl": "BRK S4 I0.15 W20",
    "htag": "15m:MOM",
    "slm": "LV",
    "rr": 9
  },
  {
    "id": "AW_07",
    "round": "R1",
    "ltf": "3m",
    "mode": "SWP",
    "bl": "SWP N5 W5G0.05 W5",
    "htag": "30m:EMA",
    "slm": "1C",
    "rr": 5
  },
  {
    "id": "AW_08",
    "round": "R1",
    "ltf": "5m",
    "mode": "CH",
    "bl": "CH S15+F3",
    "htag": "1H:STR",
    "slm": "2C",
    "rr": 6
  },
  {
    "id": "AW_09",
    "round": "R1",
    "ltf": "30m",
    "mode": "ORB",
    "bl": "ORB 15m RET B0.05",
    "htag": "1D:EMA",
    "slm": "2C",
    "rr": 7
  },
  {
    "id": "AW_10",
    "round": "R3",
    "ltf": "3m",
    "mode": "NR7",
    "bl": "NR7 ID",
    "htag": "1H:EMA",
    "slm": "LV",
    "rr": 2
  },
  {
    "id": "AW_11",
    "round": "R2",
    "ltf": "3m",
    "mode": "BRK",
    "bl": "BRK S4 I0.10 W5",
    "htag": "1H:MOM",
    "slm": "2C",
    "rr": 9
  },
  {
    "id": "AW_12",
    "round": "R1",
    "ltf": "3m",
    "mode": "FVG",
    "bl": "FVG CONT G0.15",
    "htag": "15m:MOM",
    "slm": "1C",
    "rr": 2
  },
  {
    "id": "AW_13",
    "round": "R1",
    "ltf": "3m",
    "mode": "PDHL",
    "bl": "PDHL REJ B0.08",
    "htag": "30m:MOM",
    "slm": "2C",
    "rr": 3
  },
  {
    "id": "AW_14",
    "round": "R1",
    "ltf": "3m",
    "mode": "ORB",
    "bl": "ORB 45m RET B0.05",
    "htag": "1D:MOM",
    "slm": "2C",
    "rr": 6
  },
  {
    "id": "AW_15",
    "round": "R3",
    "ltf": "3m",
    "mode": "CPR",
    "bl": "CPR R1S1 REJ B0.02",
    "htag": "15m:EMA",
    "slm": "2C",
    "rr": 6
  },
  {
    "id": "AW_16",
    "round": "R3",
    "ltf": "1H",
    "mode": "EQHL",
    "bl": "EQHL N20 T0.06 C",
    "htag": "1D:EMA",
    "slm": "LV",
    "rr": 10
  }
]

MOD20 = [
  {
    "id": "MD_01",
    "round": "R2",
    "ltf": "15m",
    "mode": "CE50",
    "bl": "CE50 G0.15 W3 R",
    "htag": "30m:EMA",
    "slm": "1C",
    "rr": 4
  },
  {
    "id": "MD_02",
    "round": "R2",
    "ltf": "15m",
    "mode": "BRK",
    "bl": "BRK S6 I0.05 W5",
    "htag": "30m:MOM",
    "slm": "2C",
    "rr": 7
  },
  {
    "id": "MD_03",
    "round": "R2",
    "ltf": "15m",
    "mode": "CE50",
    "bl": "CE50 G0.10 W3 R",
    "htag": "30m:EMA",
    "slm": "1C",
    "rr": 6
  },
  {
    "id": "MD_04",
    "round": "R2",
    "ltf": "15m",
    "mode": "BRK",
    "bl": "BRK S4 I0.05 W10",
    "htag": "30m:MOM",
    "slm": "2C",
    "rr": 7
  },
  {
    "id": "MD_05",
    "round": "R1",
    "ltf": "3m",
    "mode": "SWP",
    "bl": "SWP N5 W3G0.05 W5",
    "htag": "30m:EMA",
    "slm": "LV",
    "rr": 7
  },
  {
    "id": "MD_06",
    "round": "R1",
    "ltf": "3m",
    "mode": "SWP",
    "bl": "SWP N5 W5G0.05 W5",
    "htag": "5m:EMA",
    "slm": "1C",
    "rr": 7
  },
  {
    "id": "MD_07",
    "round": "R3",
    "ltf": "5m",
    "mode": "MSS",
    "bl": "MSS S12 G0.08 W6",
    "htag": "1D:MOM",
    "slm": "1C",
    "rr": 5
  },
  {
    "id": "MD_08",
    "round": "R1",
    "ltf": "5m",
    "mode": "CH",
    "bl": "CH S15+F3",
    "htag": "1D:EMA",
    "slm": "2C",
    "rr": 7
  },
  {
    "id": "MD_09",
    "round": "R1",
    "ltf": "5m",
    "mode": "CH",
    "bl": "CH S15+F5",
    "htag": "1D:EMA",
    "slm": "2C",
    "rr": 7
  },
  {
    "id": "MD_10",
    "round": "R1",
    "ltf": "30m",
    "mode": "ORB",
    "bl": "ORB 30m RET B0.05",
    "htag": "1D:EMA",
    "slm": "2C",
    "rr": 8
  },
  {
    "id": "MD_11",
    "round": "R1",
    "ltf": "3m",
    "mode": "FVG",
    "bl": "FVG CONT G0.15",
    "htag": "15m:MOM",
    "slm": "1C",
    "rr": 2
  },
  {
    "id": "MD_12",
    "round": "R3",
    "ltf": "5m",
    "mode": "MSS",
    "bl": "MSS S12 G0.02 W6",
    "htag": "1D:MOM",
    "slm": "1C",
    "rr": 9
  },
  {
    "id": "MD_13",
    "round": "R3",
    "ltf": "3m",
    "mode": "GAP",
    "bl": "GAP FILL G0.50 C",
    "htag": "30m:EMA",
    "slm": "LV",
    "rr": 7
  },
  {
    "id": "MD_14",
    "round": "R3",
    "ltf": "1H",
    "mode": "EQHL",
    "bl": "EQHL N20 T0.06 C",
    "htag": "1D:EMA",
    "slm": "LV",
    "rr": 10
  },
  {
    "id": "MD_15",
    "round": "R1",
    "ltf": "5m",
    "mode": "OB",
    "bl": "OB RET I0.15 W5",
    "htag": "1D:MOM",
    "slm": "1C",
    "rr": 7
  },
  {
    "id": "MD_16",
    "round": "R3",
    "ltf": "5m",
    "mode": "NR4",
    "bl": "NR4 ID",
    "htag": "1H:STR",
    "slm": "LV",
    "rr": 2
  },
  {
    "id": "MD_17",
    "round": "R1",
    "ltf": "3m",
    "mode": "ORB",
    "bl": "ORB 45m RET B0.05",
    "htag": "1D:MOM",
    "slm": "2C",
    "rr": 6
  },
  {
    "id": "MD_18",
    "round": "R3",
    "ltf": "3m",
    "mode": "NR4",
    "bl": "NR4 ID",
    "htag": "1H:STR",
    "slm": "LV",
    "rr": 2
  },
  {
    "id": "MD_19",
    "round": "R3",
    "ltf": "3m",
    "mode": "GAP",
    "bl": "GAP FILL G0.50 T",
    "htag": "5m:EMA",
    "slm": "LV",
    "rr": 7
  },
  {
    "id": "MD_20",
    "round": "R3",
    "ltf": "3m",
    "mode": "CPR",
    "bl": "CPR R1S1 REJ B0.00",
    "htag": "5m:EMA",
    "slm": "2C",
    "rr": 10
  }
]

OLD10 = p10.ALL_10


def _spec_key(s):
    return (s["ltf"], s["mode"], s["bl"], s["htag"], s["slm"], int(s["rr"]))


def _score_trades(trades, allowed_keys, cap, min_year=None):
    # Filter by portfolio & year
    filt = [t for t in trades if t["_key"] in allowed_keys and (min_year is None or t["_yr"] >= min_year)]
    # Sort chronologically: date, entry_hm, market, setup_id
    filt.sort(key=lambda t: (t["ts"], t["index"], t["sid"]))
    if cap > 0:
        kept = []
        used = {}
        for t in filt:
            dk = (t["date"], t["index"])
            c = used.get(dk, 0)
            if c >= cap:
                continue
            used[dk] = c + 1
            kept.append(t)
    else:
        kept = filt

    if not kept:
        return {
            "trades": 0, "wr": 0.0, "net": 0.0, "max_dd": 0.0, "ret_dd": 0.0,
            "worst_day": 0.0, "worst_mo": 0.0, "green_mo": "0/0", "green_yr": "0/0",
            "nifty": 0.0, "sensex": 0.0, "yr_map": {},
        }

    eq = peak = max_dd = 0.0
    wins = 0
    by_day, by_mo, by_yr = {}, {}, {}
    n_pnl = s_pnl = 0.0
    for t in kept:
        p = float(t["pnl"])
        eq += p
        if eq > peak:
            peak = eq
        dd = peak - eq
        if dd > max_dd:
            max_dd = dd
        if p > 0:
            wins += 1
        by_day[t["date"]] = by_day.get(t["date"], 0.0) + p
        by_mo[t["month"]] = by_mo.get(t["month"], 0.0) + p
        by_yr[t["_yr"]] = by_yr.get(t["_yr"], 0.0) + p
        if "NIFTY" in t["index"]:
            n_pnl += p
        else:
            s_pnl += p

    g_mo = sum(1 for v in by_mo.values() if v > 0)
    g_yr = sum(1 for v in by_yr.values() if v > 0)
    return {
        "trades": len(kept),
        "wr": 100.0 * wins / len(kept),
        "net": eq,
        "max_dd": max_dd,
        "ret_dd": (eq / max_dd) if max_dd > 0 else 0.0,
        "worst_day": min(by_day.values()),
        "worst_mo": min(by_mo.values()),
        "green_mo": f"{g_mo}/{len(by_mo)}",
        "green_yr": f"{g_yr}/{len(by_yr)}",
        "nifty": n_pnl,
        "sensex": s_pnl,
        "yr_map": by_yr,
    }


def run_port_final(prog=None):
    t0 = time.time()
    # Build deduplicated union of setups across AW16, MOD20, OLD10
    union_map = {}
    for s in AW16 + MOD20 + OLD10:
        k = _spec_key(s)
        if k not in union_map:
            ns = dict(s)
            ns["id"] = f"U{len(union_map)+1:02d}"
            union_map[k] = ns
    union_list = list(union_map.values())
    id_to_key = {s["id"]: _spec_key(s) for s in union_list}

    portfolios = [
        ("AW16", {_spec_key(s) for s in AW16}),
        ("MOD20", {_spec_key(s) for s in MOD20}),
        ("OLD10", {_spec_key(s) for s in OLD10}),
    ]

    all_trades = []
    aud_summary = []
    for idx, yr in enumerate(ALL_YEARS, 1):
        if prog:
            prog(f"PORT FINAL: Year {yr} ({idx}/{len(ALL_YEARS)}) | {len(union_list)} unique setups")
        y_trades, ay = p10._extract_year_trades(yr, union_list, prog=None)
        ok = "OK" if all("MISS:0" in a for a in ay) else "MISS!"
        aud_summary.append(f"{yr}:{ok}")
        for tr in y_trades:
            tr["_key"] = id_to_key[tr["sid"]]
            tr["_yr"] = yr
        all_trades.extend(y_trades)
        gc.collect()

    # Build summary CSV across 3 portfolios x 7 caps x 2 windows (5yr & 10yr)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([
        "portfolio", "cap", "window", "trades", "wr_pct", "net_pnl", "max_dd", "ret_dd",
        "worst_day", "worst_month", "green_mo", "green_yr", "nifty_pnl", "sensex_pnl"
    ])
    res_5 = []
    res_10 = []
    for pname, pkeys in portfolios:
        for cap in CAPS:
            lbl = "UNLIM(0)" if cap == 0 else f"CAP{cap}"
            m5 = _score_trades(all_trades, pkeys, cap, min_year=2022)
            m10 = _score_trades(all_trades, pkeys, cap, min_year=2017)
            for win, m in [("2022-2026_5yr", m5), ("2017-2026_10yr", m10)]:
                w.writerow([
                    pname, lbl, win, m["trades"], f"{m['wr']:.1f}",
                    round(m["net"], 1), round(m["max_dd"], 1), round(m["ret_dd"], 2),
                    round(m["worst_day"], 1), round(m["worst_mo"], 1),
                    m["green_mo"], m["green_yr"], round(m["nifty"], 1), round(m["sensex"], 1)
                ])
            res_5.append((pname, lbl, m5))
            res_10.append((pname, lbl, m10))

    raw_bytes = buf.getvalue().encode("utf-8")
    cap_txt = f"PORT FINAL (AW16 vs MOD20 vs OLD10 x Cap 1..6+0) | {(time.time()-t0)/60:.1f}m | {' '.join(aud_summary)}"
    xt._send_bytes_retry("port_FINAL_summary.csv", raw_bytes, cap_txt)

    lines = [
        f"PORT FINAL COMPLETE ({(time.time()-t0)/60:.1f} min)!",
        "--- MODERN 5-YR (2022-2026) ---",
    ]
    for pname, lbl, m in sorted(res_5, key=lambda t: t[2]["ret_dd"], reverse=True)[:10]:
        lines.append(f"{pname:5s} {lbl:8s} | ₹{m['net']:+,.0f} | DD ₹{m['max_dd']:,.0f} ({m['ret_dd']:.2f}x) | {m['green_yr']}yr | {m['trades']}T")
    lines.append("")
    lines.append("--- FULL 10-YR (2017-2026) ---")
    for pname, lbl, m in sorted(res_10, key=lambda t: t[2]["ret_dd"], reverse=True)[:10]:
        lines.append(f"{pname:5s} {lbl:8s} | ₹{m['net']:+,.0f} | DD ₹{m['max_dd']:,.0f} ({m['ret_dd']:.2f}x) | {m['green_yr']}yr | {m['trades']}T")
    return "\n".join(lines), []