"""
pa_full10yr.py — Independent Full 19-Mode (~1.24M Combos) Scan for EVERY Year (2017-2026)
Single Telegram command: /full10yr   (or /full10yr 2019 to resume from any year)

Default skips 2017 (already saved as auto10_y2017_pos.csv) and runs:
  2018 -> 2019 -> 2020 -> 2021 -> 2022 -> 2023 -> 2024 -> 2025 -> 2026
Sends a separate RAM-safe Telegram CSV (full10_y{YEAR}_pos.csv, all > ₹0 & T >= 10)
after EVERY single year, then frees memory before the next year.
"""
import gc
import time
import pa_mtf_bt as pmb
import pa_wf_bt as pwf
import pa_auto10yr as a10

DEFAULT_YEARS = (2018, 2019, 2020, 2021, 2022, 2023, 2024, 2025, 2026)


def _clean_ui(yr, idx, total, t_all, msg):
    el = time.time() - t_all
    return (
        f"╔══════════════════╗\n"
        f"  🔥 FULL 19-MODE {yr} ({idx}/{total})\n"
        f"╚══════════════════╝\n"
        f"{msg}\n"
        f"⏱ Total Elapsed: {a10._fmt_t(el)}"
    )


def run_full_10yr_each(start_year=2018, prog=None):
    years = [y for y in DEFAULT_YEARS if y >= int(start_year)]
    if not years:
        years = list(DEFAULT_YEARS)

    t_all = time.time()
    summary = [f"FULL 19-MODE EACH YEAR COMPLETE ({years[0]}-{years[-1]})", ""]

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
        pwf._send_csv_for_stage(fname, items, [yr], cap)
        summary.append(f"{yr}: {len(items):,} winners ({dt_yr/60:.1f} min) -> {fname}")
        items.clear()
        gc.collect()

    total_min = (time.time() - t_all) / 60.0
    summary.append("")
    summary.append(f"Total time: {total_min:.1f} min | Ab 2017-2026 ni badhi CSV merge kari ne 10/10, 9/10, 8/10 winners kadhi shakay!")
    return "\n".join(summary), []