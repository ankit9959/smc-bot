"""
pa_full10yr.py — OOM-Proof (512 MB Render Safe!) Independent Full 19-Mode Scan
Single Telegram command: /full10yr   (or /full10yr 2022 to resume from any year)

Already DONE & saved in Telegram: 2017, 2018, 2020, 2021, 2026 (full_19_modes_2026_10k.csv).
Default runs ONLY the 5 remaining years:
  2019 -> 2022 -> 2023 -> 2024 -> 2025

OOM Fix (prevents Render 512 MB restart seen at 245,731 dicts in 2022):
  - Keeps > ₹0 for 2019 (smaller year: ~95k rows)
  - Keeps >= ₹5,000 for 2022-2025 (drops tiny ₹10-₹4,999 noise; keeps EVERY ₹10k+ & Top 1000!)
  - Sends compact .zip (with 5 retries + 180s timeout) and frees RAM immediately after each year.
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

DEFAULT_YEARS = (2019, 2022, 2023, 2024, 2025)


def _min_pnl_for_year(yr):
    return 0.0 if yr <= 2019 else 5000.0


def _tg_creds():
    tok = None
    cid = None
    for k in ("INDIA_TG_TOKEN", "INDIA_TELEGRAM_TOKEN", "TELEGRAM_BOT_TOKEN", "TG_BOT_TOKEN", "TG_TOKEN", "BOT_TOKEN"):
        v = os.environ.get(k)
        if v:
            tok = v
            break
    for k in ("INDIA_TG_CHAT_ID", "INDIA_TELEGRAM_CHAT_ID", "TELEGRAM_CHAT_ID", "TG_CHAT_ID", "CHAT_ID"):
        v = os.environ.get(k)
        if v:
            cid = v
            break
    if not tok:
        tok = getattr(pmb, "TG_TOKEN", None) or getattr(pmb, "TELEGRAM_BOT_TOKEN", None)
    if not cid:
        cid = getattr(pmb, "TG_CHAT_ID", None) or getattr(pmb, "TELEGRAM_CHAT_ID", None)
    return tok, cid


def _build_csv_bytes(items, yr):
    yk = str(yr)[-2:]
    cols = ["rank", "total_pnl", "max_dd", "round", "setup", "check_htf", "sl_mode", "rr",
            f"p{yk}", f"r{yk}", f"t{yk}", f"wr{yk}", f"d{yk}"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    ranked = sorted(items, key=lambda x: x.get(f"p{yk}", 0.0), reverse=True)
    for idx, x in enumerate(ranked, 1):
        p = x.get(f"p{yk}", 0.0)
        d = x.get(f"d{yk}", 0.0)
        w.writerow([
            idx, f"{p:.2f}", f"{d:.2f}", x["round"], x["setup"], x["htag"], x["slm"], f"1:{x['rr']}",
            f"{p:.2f}", f"{x.get(f'r{yk}', 0.0):.2f}", x.get(f"t{yk}", 0),
            f"{x.get(f'wr{yk}', 0.0):.1f}%", f"{d:.2f}",
        ])
    return buf.getvalue().encode("utf-8")


def _send_zip_with_retry(csv_name, items, yr, caption):
    tok, cid = _tg_creds()
    if not (tok and cid):
        for attempt in range(1, 4):
            try:
                pwf._send_csv_for_stage(csv_name, items, [yr], caption)
                return True
            except Exception as e:
                pmb._log(f"Fallback retry {attempt}/3 err {csv_name}: {e}")
                time.sleep(5 * attempt)
        return False

    raw = _build_csv_bytes(items, yr)
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr(csv_name, raw)
    del raw
    zbytes = zbuf.getvalue()
    zbuf.close()
    zname = csv_name.replace(".csv", ".zip")
    zmb = len(zbytes) / (1024.0 * 1024.0)
    cap_full = f"{caption} | ZIP:{zmb:.1f}MB"
    url = f"https://api.telegram.org/bot{tok}/sendDocument"

    for attempt in range(1, 6):
        try:
            r = requests.post(
                url,
                data={"chat_id": str(cid), "caption": cap_full[:1000]},
                files={"document": (zname, zbytes, "application/zip")},
                timeout=(30, 180),
            )
            if r.status_code == 200 and r.json().get("ok"):
                pmb._log(f"ZIP SENT OK {zname} ({zmb:.2f}MB) attempt {attempt}")
                return True
            pmb._log(f"ZIP HTTP {r.status_code} attempt {attempt}: {r.text[:160]}")
        except Exception as e:
            pmb._log(f"ZIP err {zname} attempt {attempt}/5: {e}")
        time.sleep(6 * attempt)

    try:
        pwf._send_csv_for_stage(csv_name, items, [yr], caption)
    except Exception as e:
        pmb._log(f"ZIP final fallback err {csv_name}: {e}")
    return False


def _full_19mode_year_oomsafe(year, min_pnl=5000.0, prog=None):
    """Same exact 19-mode scan as a10._full_19mode_year, but filters < min_pnl on the fly to save 5x RAM."""
    t0 = time.time()
    pmb._TF_CACHE.clear()
    pmb._TF_ORDER_USED.clear()
    tf_data, tf_bias, audits = {}, {}, []
    for i, tf in enumerate(a10.TFS_DESC):
        if prog:
            prog(a10._ui_card(f"LOAD {year}", f"TF {tf} (MISS:0 check)", i + 1, len(a10.TFS_DESC), t0))
        ld, aud = pmb._fetch_tf(year, tf, prog=None)
        tf_data[tf] = ld
        tf_bias[tf] = pmb._compute_htf_bias(ld)
        ok = "MISS:0" if all("MISS:0" in a for a in aud) else "MISS!"
        nd = aud[0].split(":")[1].split("|")[0].strip() if aud else "?"
        audits.append(f"{tf}:{nd}({ok})")

    import pa_r23_bt as r23
    winners = []
    total_steps = len(a10.LTF_LIST) * len(r23.ALL_19_MODES)
    step = 0
    yr_key = str(year)[-2:]
    pcol = f"p{yr_key}"

    for ltf in a10.LTF_LIST:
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
                prog(a10._ui_card(f"19-MODE {year} (>=₹{int(min_pnl):,})", f"[{ltf}] {mode}", step, total_steps, t0, kept=len(winners)))
            if mode in r23.R1_MODES:
                rnd = "R1"
                sig_items = pmb._build_signals(mode, ld)
            else:
                rnd = "R2" if mode in r23.R2_MODES else "R3"
                sig_items = r23.build_new_signals(mode, ld)
            tmp = []
            for base_lbl, smap in sig_items:
                flbl = f"[{ltf}] {base_lbl}"
                for htag, al in aligned_list:
                    a10._eval_year0_full(smap, ld, htag, al, flbl, rnd, yr_key, tmp, min_trades=10)
            if min_pnl > 0.0:
                for x in tmp:
                    if x.get(pcol, 0.0) >= min_pnl:
                        winners.append(x)
            else:
                winners.extend(tmp)
            tmp.clear()
            for nm, _, _, _ in pmb.MARKETS:
                ld[nm][14].clear()
        del aligned_list
        gc.collect()

    tf_data.clear()
    tf_bias.clear()
    gc.collect()
    pmb._log(f"FULL10 OOMSAFE {year} DONE: {len(winners):,} (>=₹{int(min_pnl):,}) in {time.time()-t0:.1f}s")
    return winners, audits


def run_full_10yr_each(start_year=2019, prog=None):
    if int(start_year) == 2018:
        years = list(DEFAULT_YEARS)
    else:
        years = [y for y in DEFAULT_YEARS if y >= int(start_year)]
        if not years:
            years = list(DEFAULT_YEARS)

    t_all = time.time()
    summary = [f"FULL 19-MODE REMAINING 5 YEARS COMPLETE ({years[0]}..{years[-1]})", ""]

    for idx, yr in enumerate(years, 1):
        mp = _min_pnl_for_year(yr)
        def _sub_prog(txt, _yr=yr, _idx=idx):
            if prog:
                clean = (
                    txt.replace("<b>", "").replace("</b>", "")
                    .replace("<code>", "").replace("</code>", "")
                    .replace("AUTO 10-YR QUANT ENGINE", f"YEAR {_yr} ({_idx}/{len(years)})")
                )
                prog(clean)

        t_yr = time.time()
        items, aud = _full_19mode_year_oomsafe(yr, min_pnl=mp, prog=_sub_prog)
        dt_yr = time.time() - t_yr
        fname = f"full10_y{yr}_pos.csv"
        tag = f">₹0" if mp == 0 else f">=₹{int(mp):,}"
        cap = f"FULL10 {yr} ({idx}/{len(years)}): {len(items):,} ({tag}, T>=10) | {dt_yr/60:.1f}m | {' '.join(aud)}"
        ok = _send_zip_with_retry(fname, items, yr, cap)
        summary.append(f"{yr}: {len(items):,} winners ({tag}, {dt_yr/60:.1f} min) -> {'ZIP OK' if ok else 'SEND ERR'}")
        items.clear()
        gc.collect()

    total_min = (time.time() - t_all) / 60.0
    summary.append("")
    summary.append(f"Total time: {total_min:.1f} min | Already had: 2017, 2018, 2020, 2021, 2026 | All 10 yrs READY!")
    return "\n".join(summary), []