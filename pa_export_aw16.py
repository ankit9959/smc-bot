import csv, datetime, gc, io, time
import pa_aw16_live as aw
import pa_mtf_bt as pmb
import pa_r23_bt as r23
import pa_xtest1000 as xt

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
THETA = {"1D": 125.0, "1H": 20.0, "30m": 10.0, "15m": 5.0, "5m": 5.0/3.0, "3m": 1.0}

def run_export(send_tg):
    t0 = time.time()
    need_tfs = sorted({s["ltf"] for s in aw.AW16} | {s["htag"].split(":")[0] for s in aw.AW16 if s["htag"] != "NONE"})
    need_htfs = sorted({s["htag"].split(":")[0] for s in aw.AW16 if s["htag"] != "NONE"})
    by_lm = {}
    for s in aw.AW16:
        by_lm.setdefault((s["ltf"], s["mode"]), []).append(s)

    rows = []
    aud_log = []
    for yr in (2025, 2026):
        send_tg(f"⏳ AW16 Export {yr}: Loading {len(need_tfs)} TFs...")
        tf_data, tf_bias = {}, {}
        for tf in need_tfs:
            ld, aud = pmb._fetch_tf(yr, tf, prog=None)
            ok = "MISS:0" if all("MISS:0" in a for a in aud) else "MISS!"
            aud_log.append(f"{yr}-{tf}:{ok}")
            tf_data[tf] = ld
            if tf in need_htfs:
                tf_bias[tf] = pmb._compute_htf_bias(ld)
        for (ltf, mode), slist in by_lm.items():
            ld = tf_data[ltf]
            sig_dict = dict(pmb._build_signals(mode, ld)) if mode in r23.R1_MODES else dict(r23.build_new_signals(mode, ld))
            for s in slist:
                sm = sig_dict.get(s["bl"])
                if not sm:
                    continue
                htf, bt = s["htag"].split(":") if s["htag"] != "NONE" else (None, None)
                hb = tf_bias[htf] if htf else None
                for nm, _, _, lot, step, _, _ in aw.MARKETS:
                    raw = sm.get(nm)
                    if not raw:
                        continue
                    mkt = ld[nm]
                    mins_a, ds, de, ts_o, hs, ls, cs = mkt[6], mkt[7], mkt[8], mkt[12], mkt[3], mkt[4], mkt[5]
                    al = pmb._align_htf(ts_o, hb[nm][0], hb[nm][1][bt]) if htf else None
                    seen = set()
                    for entry_i, is_l, lv_p in raw:
                        mm = mins_a[entry_i]
                        if not ((560 <= mm <= 630) or (810 <= mm <= 870)):
                            continue
                        dk = ds[entry_i]
                        if dk in seen:
                            continue
                        if al is not None:
                            b = al[entry_i]
                            if (is_l and b != 1) or ((not is_l) and b != -1):
                                continue
                        sl_res = aw._compute_sl(mkt, is_l, entry_i, lv_p, s["slm"])
                        if not sl_res:
                            continue
                        seen.add(dk)
                        entry, sl_s, risk = sl_res
                        tgt = (entry + s["rr"] * risk) if is_l else (entry - s["rr"] * risk)
                        ex_i, ex_p, reason = de[entry_i], cs[de[entry_i]], "EOD"
                        for j in range(entry_i + 1, de[entry_i] + 1):
                            if is_l:
                                if ls[j] <= sl_s: ex_i, ex_p, reason = j, sl_s, "SL"; break
                                if hs[j] >= tgt:  ex_i, ex_p, reason = j, tgt, "TGT"; break
                            else:
                                if hs[j] >= sl_s: ex_i, ex_p, reason = j, sl_s, "SL"; break
                                if ls[j] <= tgt:  ex_i, ex_p, reason = j, tgt, "TGT"; break
                        r_m = ((ex_p - entry) if is_l else (entry - ex_p)) / risk
                        held = max(1, ex_i - entry_i)
                        fpnl = (r_m * risk * 0.35 * lot) - (held * 0.09 * THETA[ltf] * lot) - 55.0
                        d_str = datetime.datetime.fromtimestamp(ts_o[entry_i], IST).strftime("%Y-%m-%d")
                        t_in  = datetime.datetime.fromtimestamp(ts_o[entry_i], IST).strftime("%H:%M")
                        t_out = datetime.datetime.fromtimestamp(ts_o[ex_i], IST).strftime("%H:%M")
                        rows.append([
                            yr, d_str, t_in, t_out, nm, s["id"],
                            "CE" if is_l else "PE", round(entry, 2), round(sl_s, 2),
                            round(tgt, 2), round(ex_p, 2), round(risk, 2),
                            reason, round(r_m, 3), round(fpnl, 1), lot, step, held, ltf
                        ])
            del sig_dict; gc.collect()
        tf_data.clear(); tf_bias.clear(); gc.collect()

    rows.sort(key=lambda x: (x[1], x[2], x[4], x[5]))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["year","date","entry_time","exit_time","index","sid","opt_type","entry_spot","sl_spot","tgt_spot","exit_spot","risk_pts","reason","r_mult","formula_pnl","lot","step","bars_held","ltf"])
    w.writerows(rows)
    tot = sum(r[14] for r in rows)
    cap = f"AW16 2025-2026 Export: {len(rows)}T | Formula Rs {tot:+,.0f} | {time.time()-t0:.1f}s | Read-Only"
    xt._send_bytes_retry("aw16_trades_2526.csv", buf.getvalue().encode("utf-8"), cap)
    send_tg(f"✅ {cap}")
