"""
pa_full10yr.py — Independent Full 19-Mode (~1.24M Combos) Scan (ZIP + 5 Retries!)
Single Telegram command: /full10yr   (or /full10yr 2022 to resume from any year)

Already DONE & saved in Telegram: 2017, 2018, 2020.
Default runs remaining 7 years:
  2019 -> 2021 -> 2022 -> 2023 -> 2024 -> 2025 -> 2026
Compresses each yearly CSV to .zip (~7x smaller!) and uploads with 5 retries + 180s write timeout.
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

DEFAULT_YEARS = (2019, 2021, 2022, 2023, 2024, 2025, 2026)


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
        pmb._log(f"ZIP fallback to _send_csv_for_stage for {csv_name}")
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
    zbytes = zbuf.getvalue()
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

    # Final fallback: try raw CSV helper once
    try:
        pwf._send_csv_for_stage(csv_name, items, [yr], caption)
    except Exception as e:
        pmb._log(f"ZIP final fallback err {csv_name}: {e}")
    return False


def run_full_10yr_each(start_year=2019, prog=None):
    # Support default missing-only list when started with /full10yr (or /full10yr 2018 to include 2018)
    if int(start_year) == 2018:
        years = list(DEFAULT_YEARS)
    else:
        years = [y for y in DEFAULT_YEARS if y >= int(start_year)]
        if not years:
            years = list(DEFAULT_YEARS)

    t_all = time.time()
    summary = [f"FULL 19-MODE REMAINING YEARS COMPLETE ({years[0]}..{years[-1]})", ""]

    for idx, yr in enumerate(years, 1):
        def _sub_prog(txt, _yr=yr, _idx=idx):
            if prog:
                clean = (
                    txt.replace("<b>", "").replace("</b>", "")
                    .replace("<code>", "").replace("</code>", "")
                    .replace("STEP 2 • ", "")
                    .replace("AUTO 10-YR QUANT ENGINE", f"YEAR {_yr} ({_idx}/{len(years)})")
                )
                prog(clean)

        t_yr = time.time()
        items, aud = a10._full_19mode_year(yr, prog=_sub_prog)
        dt_yr = time.time() - t_yr
        fname = f"full10_y{yr}_pos.csv"
        cap = f"FULL10 {yr} ({idx}/{len(years)}): {len(items):,} (>₹0, T>=10) | {dt_yr/60:.1f}m | {' '.join(aud)}"
        ok = _send_zip_with_retry(fname, items, yr, cap)
        summary.append(f"{yr}: {len(items):,} winners ({dt_yr/60:.1f} min) -> {'ZIP OK' if ok else 'SEND ERR'}")
        items.clear()
        gc.collect()

    total_min = (time.time() - t_all) / 60.0
    summary.append("")
    summary.append(f"Total time: {total_min:.1f} min | Already had: 2017, 2018, 2020 | Now all 10 yrs (2017-2026) ready!")
    return "\n".join(summary), []