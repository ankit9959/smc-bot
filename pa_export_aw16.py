import csv, datetime, gc, time
import pa_aw16_live as aw
import pa_mtf_bt as pmb
import pa_r23_bt as r23

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
THETA = {"1D": 125.0, "1H": 20.0, "30m": 10.0, "15m": 5.0, "5m": 5.0/3.0, "3m": 1.0}
CSV_PATH = "/tmp/aw16_trades_2526.csv"

def run_export(send_tg):
    t0 = time.time()
    need_tfs = sorted({s["ltf"] for s in aw.AW16} | {s["htag"].split(":")[0] for s in aw.AW16 if s["htag"] != "NONE"})
    need_htfs = sorted({s["htag"].split(":")[0] for s in aw.AW16 if s["htag"] != "NONE"})
    by_lm = {}
    for s in aw.AW16:
        by_lm.setdefault((s["ltf"], s["mode"]), []).append(s)

    rows = []
    sim_cnt = 0
    sim_pnl = 0.0
    for yr in (2025, 2026):
        send_tg(f"⏳ AW16 Export {yr}: Loading {len(need_tfs)} TFs...")
        tf_data, tf_bias = {}, {}
        for tf in need_tfs:
            ld, _ = pmb._fetch_tf(yr, tf, prog=None)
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
                sl_i = pmb.SL_MODES.index(s["slm"])
                ri = pmb.RRS.index(s["rr"])
                htf, bt = s["htag"].split(":") if s["htag"] != "NONE" else (None, None)
                hb = tf_bias[htf] if htf else None
                for nm, _, _, lot, step, _, _ in aw.MARKETS:
                    raw = sm.get(nm)
                    if not raw:
                        continue
                    mkt = ld[nm]
                    mins_a, ds, de, ts_o, hs, ls, cs = mkt[6], mkt[7], mkt[8], mkt[12], mkt[3], mkt[4], mkt[5]
                    al = pmb._align_htf(ts_o, hb[nm][0], hb[nm][1][bt]) if htf else None
                    busy = -1
                    for entry_i, is_l, lv_p in raw:
                        if entry_i <= busy:
                            continue
                        if al is not None:
                            b = al[entry_i]
                            if (is_l and b != 1) or ((not is_l) and b != -1):
                                continue
                        sim = pmb._get_sim(mkt, is_l, entry_i, lv_p, sl_i)
                        if sim is None:
                            continue
                        busy = de[entry_i]
                        rs, ps = sim
                        sim_cnt += 1
                        sim_pnl += float(ps[ri])
                        sl_res = aw._compute_sl(mkt, is_l, entry_i, lv_p, s["slm"])
                        if sl_res:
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
                            held = max(1, ex_i - entry_i)
                            t_out = datetime.datetime.fromtimestamp(ts_o[ex_i], IST).strftime("%H:%M")
                        else:
                            entry = cs[entry_i]
                            sl_s = 0.0; tgt = 0.0; ex_p = entry; risk = 0.0
                            reason = "SIM"; held = 0; t_out = "15:20"
                        d_str = datetime.datetime.fromtimestamp(ts_o[entry_i], IST).strftime("%Y-%m-%d")
                        t_in  = datetime.datetime.fromtimestamp(ts_o[entry_i], IST).strftime("%H:%M")
                        rows.append([
                            yr, d_str, t_in, t_out, nm, s["id"],
                            "CE" if is_l else "PE", round(entry, 2), round(sl_s, 2),
                            round(tgt, 2), round(ex_p, 2), round(risk, 2),
                            reason, round(float(rs[ri]), 3), round(float(ps[ri]), 1), lot, step, held, ltf
                        ])
            del sig_dict; gc.collect()
        tf_data.clear(); tf_bias.clear(); gc.collect()

    rows.sort(key=lambda x: (x[1], x[2], x[4], x[5]))
    with open(CSV_PATH, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["year","date","entry_time","exit_time","index","sid","opt_type","entry_spot","sl_spot","tgt_spot","exit_spot","risk_pts","reason","r_mult","formula_pnl","lot","step","bars_held","ltf"])
        w.writerows(rows)
    cap = f"AW16 2025-2026: {sim_cnt}T | PORT_FINAL Formula Rs {sim_pnl:+,.0f} | {time.time()-t0:.1f}s"
    import os, requests, smc_bot
    _tok = os.environ.get("INDIA_TELEGRAM_TOKEN", "").strip()
    _cid = str(os.environ.get("TELEGRAM_CHAT_ID", "").strip() or getattr(smc_bot, "TELEGRAM_CHAT_ID", ""))
    ok = False
    if _tok and _cid:
        with open(CSV_PATH, "rb") as _f:
            _r = requests.post(f"https://api.telegram.org/bot{_tok}/sendDocument", data={"chat_id": _cid, "caption": cap[:1000]}, files={"document": ("aw16_trades_2526.csv", _f.read(), "text/csv")}, timeout=60)
            ok = (_r.status_code == 200 and _r.json().get("ok"))
    send_tg(f"{'✅ SENT' if ok else '❌ SEND_FAIL'} | {cap}")
