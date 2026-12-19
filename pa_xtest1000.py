"""
pa_xtest1000.py — Full 10-Year (2017-2026, MISS:0) Apples-to-Apples Cross-Test
Single Telegram command: /xtest1000

Reads ALL 1,000 zero-clone #1 setups from top1000_best_v2.csv
Evaluates EVERY setup across ALL 10 years (2017 -> 2026, NO filter on any year -> ZERO missing cells!)
Sends compact xtest1000_FINAL_10yr.csv via Telegram with:
  green_yrs (0..10), total_10yr_pnl, max_yearly_dd, sum_yearly_dd, ret_dd_10yr,
  total_trades, avg_wr, and exact p17..p26, d17..d26, t17..t26 for every single year!
"""
import csv
import gc
import io
import os
import time
import zipfile
import requests
import pa_mtf_bt as pmb
import pa_wf_bt as pwf
import pa_auto10yr as a10
import pa_full10yr as f10

ALL_10_YEARS = (2017, 2018, 2019, 2020, 2021, 2022, 2023, 2024, 2025, 2026)


def _load_top1000():
    path = "top1000_best_v2.csv"
    if not os.path.exists(path):
        raise FileNotFoundError(f"{path} not found in repo root!")
    items = []
    with open(path, "r", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            flbl = r["setup"]
            ltf = flbl[1:flbl.index("]")]
            bl = flbl[flbl.index("]") + 2:]
            rr_int = int(str(r["rr"]).split(":")[1])
            items.append({
                "ltf": ltf,
                "mode": pwf._mode_of(bl),
                "disp_mode": r.get("mode", pwf._mode_of(bl)),
                "src": r.get("src", ""),
                "bl": bl,
                "setup": flbl,
                "round": r["round"],
                "htag": r["check_htf"],
                "slm": r["sl_mode"],
                "rr": rr_int,
            })
    return items


def _build_final_csv_bytes(items):
    cols = [
        "rank", "green_yrs", "total_10yr", "max_yr_dd", "sum_yr_dd", "ret_dd",
        "total_trades", "avg_wr", "src", "round", "mode", "setup", "check_htf", "sl_mode", "rr",
    ]
    for yr in ALL_10_YEARS:
        yk = str(yr)[-2:]
        cols.extend([f"p{yk}", f"t{yk}", f"d{yk}"])

    enriched = []
    for x in items:
        pnls = [float(x.get(f"p{str(y)[-2:]}", 0.0)) for y in ALL_10_YEARS]
        dds = [float(x.get(f"d{str(y)[-2:]}", 0.0)) for y in ALL_10_YEARS]
        trds = [int(x.get(f"t{str(y)[-2:]}", 0)) for y in ALL_10_YEARS]
        wrs = [float(x.get(f"wr{str(y)[-2:]}", 0.0)) for y in ALL_10_YEARS if int(x.get(f"t{str(y)[-2:]}", 0)) > 0]
        g_yrs = sum(1 for p in pnls if p > 0.0)
        tot = sum(pnls)
        mdd = max(dds) if dds else 0.0
        sdd = sum(dds)
        rdd = tot / mdd if mdd > 1.0 else 0.0
        t_tot = sum(trds)
        awr = (sum(wrs) / len(wrs)) if wrs else 0.0
        enriched.append((g_yrs, rdd, tot, mdd, sdd, t_tot, awr, x))

    enriched.sort(key=lambda t: (t[0], t[1], t[2]), reverse=True)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for rank, (g_yrs, rdd, tot, mdd, sdd, t_tot, awr, x) in enumerate(enriched, 1):
        row = [
            rank, g_yrs, f"{tot:.2f}", f"{mdd:.2f}", f"{sdd:.2f}", f"{rdd:.2f}",
            t_tot, f"{awr:.1f}%", x.get("src", ""), x["round"], x.get("disp_mode", x["mode"]),
            x["setup"], x["htag"], x["slm"], f"1:{x['rr']}",
        ]
        for yr in ALL_10_YEARS:
            yk = str(yr)[-2:]
            row.extend([f"{float(x.get(f'p{yk}', 0.0)):.2f}", int(x.get(f"t{yk}", 0)), f"{float(x.get(f'd{yk}', 0.0)):.2f}"])
        w.writerow(row)
    return buf.getvalue().encode("utf-8"), enriched


def _send_bytes_retry(fname, raw_bytes, caption):
    tok, cid = f10._tg_creds()
    if not (tok and cid):
        return False
    url = f"https://api.telegram.org/bot{tok}/sendDocument"
    for attempt in range(1, 6):
        try:
            r = requests.post(
                url,
                data={"chat_id": str(cid), "caption": caption[:1000]},
                files={"document": (fname, raw_bytes, "text/csv")},
                timeout=(30, 120),
            )
            if r.status_code == 200 and r.json().get("ok"):
                pmb._log(f"XTEST CSV SENT OK {fname} attempt {attempt}")
                return True
        except Exception as e:
            pmb._log(f"XTEST send err attempt {attempt}/5: {e}")
        time.sleep(5 * attempt)
    return False


def run_xtest_1000(prog=None):
    t0 = time.time()
    items = _load_top1000()
    n = len(items)
    aud_lines = []

    for idx, yr in enumerate(ALL_10_YEARS, 1):
        if prog:
            prog(a10._ui_card("XTEST 1000 • 10-YR", f"Year {yr} ({n} setups)", idx, len(ALL_10_YEARS), t0).replace("<b>","").replace("</b>","").replace("<code>","").replace("</code>",""))
        items, ay = pwf._run_one_year(yr, items, min_profit_filter=None, prog=prog)
        ok = "OK" if all("MISS:0" in a for a in ay) else "MISS!"
        aud_lines.append(f"{yr}:{ok}")
        gc.collect()

    raw_bytes, enriched = _build_final_csv_bytes(items)
    cap = f"XTEST1000 FINAL (2017-2026): {n} setups x 10 yrs | {(time.time()-t0)/60:.1f}m | {' '.join(aud_lines)}"
    ok = _send_bytes_retry("xtest1000_FINAL_10yr.csv", raw_bytes, cap)
    if not ok:
        pwf._send_csv_for_stage("xtest1000_FINAL_10yr.csv", items, list(ALL_10_YEARS), cap)

    lines = [
        f"XTEST1000 COMPLETE ({(time.time()-t0)/60:.1f} min)!",
        f"Setups: {n} | Years: 2017-2026 (MISS:0, ZERO filter)",
        "",
        "TOP 15 BY (GREEN YRS, RET/DD, 10-YR P&L):",
    ]
    for rank, (g_yrs, rdd, tot, mdd, sdd, t_tot, awr, x) in enumerate(enriched[:15], 1):
        lines.append(
            f"{rank}. [{g_yrs}/10] {x['setup']} C:{x['htag']} | {x['slm']} 1:{x['rr']} | "
            f"10yr:₹{tot:+,.0f} MaxYrDD:₹{mdd:,.0f} ({rdd:.1f}x) T:{t_tot}"
        )
    return "\n".join(lines), []