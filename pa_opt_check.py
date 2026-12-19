"""
pa_opt_check.py — Angel One Real Option Data Range + Recent AW16 Check (READ-ONLY)
Telegram command: /optcheck
1. Checks exact earliest/latest date & bar count available in Angel One for active
   NIFTY 50 (NFO) and SENSEX (BFO) ATM options (1D & 3m).
2. Replays recent AW16 signals on live spot data and compares Formula P&L vs
   REAL Option LTP P&L wherever Angel One has active option candles.
Zero orders placed. Never modifies aw16_state.json or aw16_journal.csv.
"""
import datetime
import time
import requests

import angel_api
import pa_aw16_live as aw
import pa_mtf_bt as pmb
import pa_r23_bt as r23

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
CHARGES = 55.0


def _fetch_opt_candles(exch, tok, interval, from_s, to_s):
    url, ak, hdr, px = aw._get_angel_creds()
    body = {
        "exchange": exch,
        "symboltoken": str(tok),
        "interval": interval,
        "fromdate": from_s,
        "todate": to_s,
    }
    for att in range(3):
        try:
            r = requests.post(url, headers=hdr, json=body, proxies=px, timeout=18).json()
            data = r.get("data") or []
            if data:
                return data
            msg = str(r.get("message") or r.get("errorcode") or "")
            if "Invalid" in msg or "Token" in msg:
                rl2 = angel_api.ensure_login(force=True)
                jwt2 = rl2[0] if isinstance(rl2, (tuple, list)) else (rl2 if isinstance(rl2, str) else getattr(angel_api, "_jwt", ""))
                hdr = angel_api._hdr(ak, str(jwt2))
        except Exception:
            pass
        time.sleep(0.5 + att * 0.4)
    return []


def _find_opt_bar_price(candles_3m, target_ep):
    if not candles_3m:
        return None
    best = None
    best_d = 999999
    for r in candles_3m:
        try:
            ep = aw._parse_iso_epoch(r[0])
            d = abs(ep - target_ep)
            if d < best_d:
                best_d = d
                best = float(r[4])
        except Exception:
            continue
    return best if best_d <= 900 else None


def run_opt_check(send_tg):
    t0 = time.time()
    now_dt = datetime.datetime.now(IST)
    today_str = now_dt.strftime("%Y-%m-%d")
    from_90d = (now_dt - datetime.timedelta(days=90)).strftime("%Y-%m-%d 09:15")
    from_30d = (now_dt - datetime.timedelta(days=30)).strftime("%Y-%m-%d 09:15")
    to_s = now_dt.strftime("%Y-%m-%d 15:30")

    lines = ["<b>ANGEL ONE OPTION DATA RANGE CHECK</b>"]
    opt_info = {}  # nm -> (opt_exch, opt_sym, opt_tok, lot, candles_3m)

    for nm, _, _, lot, step, pr, opt_exch in aw.MARKETS:
        try:
            # Fetch 1D spot just to get current ATM level
            ld1 = aw._fetch_live_tf("1D", force=False)
            if not ld1 or nm not in ld1:
                lines.append(f"ERR {nm}: Spot unavailable")
                continue
            spot = ld1[nm][5][-1]
            atm = round(spot / step) * step
            opt_sym, opt_tok, real_lot, opt_ltp = angel_api.find_option_by_price(nm, atm, step, "CE", pr[0], pr[1])
            if not (opt_sym and opt_tok):
                lines.append(f"ERR {nm}: No active ATM CE found (spot {spot:.0f})")
                continue

            d1 = _fetch_opt_candles(opt_exch, opt_tok, "ONE_DAY", from_90d, to_s)
            m3 = _fetch_opt_candles(opt_exch, opt_tok, "THREE_MINUTE", from_30d, to_s)
            if d1:
                d_info = f"{d1[0][0][:10]} → {d1[-1][0][:10]} ({len(d1)}d)"
            else:
                d_info = "EMPTY"
            if m3:
                m_info = f"{m3[0][0][:10]} → {m3[-1][0][:10]} ({len(m3)}b)"
            else:
                m_info = "EMPTY"

            lines.append(
                f"<b>{nm}</b>: <code>{opt_sym}</code> (LTP ₹{float(opt_ltp or 0):.1f})\n"
                f"  • 1D: {d_info}\n"
                f"  • 3m: {m_info}"
            )
            opt_info[nm] = (opt_exch, opt_sym, opt_tok, real_lot or lot, m3)
            time.sleep(0.3)
        except Exception as e:
            lines.append(f"ERR {nm}: {str(e)[:80]}")

    # Part 2: Recent AW16 signal check on live spot (last 7 trading days)
    lines.append("\n<b>RECENT AW16 SIGNALS (LAST 7 TRADING DAYS)</b>")
    tf_data = {}
    for tf in ("1D", "1H", "30m", "15m", "5m", "3m"):
        ld = aw._fetch_live_tf(tf, force=False)
        if not ld:
            lines.append(f"ERR TF {tf}: fetch empty")
            send_tg("\n".join(lines))
            return
        tf_data[tf] = ld

    # Determine cutoff epoch (~10 calendar days back -> ~7 trading days)
    cut_dt = now_dt - datetime.timedelta(days=10)
    cut_ep = int(cut_dt.timestamp())

    need_htfs = {s["htag"].split(":")[0] for s in aw.AW16 if s["htag"] != "NONE"}
    tf_bias = {htf: pmb._compute_htf_bias(tf_data[htf]) for htf in need_htfs}

    by_lm = {}
    for s in aw.AW16:
        by_lm.setdefault((s["ltf"], s["mode"]), []).append(s)

    trades = []
    for (ltf, mode), slist in by_lm.items():
        ld = tf_data[ltf]
        sig_dict = dict(pmb._build_signals(mode, ld)) if mode in r23.R1_MODES else dict(r23.build_new_signals(mode, ld))
        for s in slist:
            sm = sig_dict.get(s["bl"])
            if not sm:
                continue
            htf, bt = s["htag"].split(":") if s["htag"] != "NONE" else (None, None)
            hb = tf_bias[htf] if htf else None
            for nm, _, _, lot, step, pr, opt_exch in aw.MARKETS:
                raw = sm.get(nm)
                if not raw:
                    continue
                mkt = ld[nm]
                mins_a, ds, de, ts_o, hs, ls, cs = mkt[6], mkt[7], mkt[8], mkt[12], mkt[3], mkt[4], mkt[5]
                al = pmb._align_htf(ts_o, hb[nm][0], hb[nm][1][bt]) if htf else None
                seen_days = set()
                for entry_i, is_l, lv_p in raw:
                    if ts_o[entry_i] < cut_ep:
                        continue
                    mm = mins_a[entry_i]
                    if not ((560 <= mm <= 630) or (810 <= mm <= 870)):
                        continue
                    day_k = ds[entry_i]
                    if day_k in seen_days:
                        continue
                    if al is not None:
                        b = al[entry_i]
                        if (is_l and b != 1) or ((not is_l) and b != -1):
                            continue
                    sl_res = aw._compute_sl(mkt, is_l, entry_i, lv_p, s["slm"])
                    if not sl_res:
                        continue
                    seen_days.add(day_k)
                    entry, sl_s, risk = sl_res
                    tgt = (entry + s["rr"] * risk) if is_l else (entry - s["rr"] * risk)

                    # Simulate exit bar-by-bar to EOD (de[entry_i])
                    ex_i = de[entry_i]
                    ex_p = cs[ex_i]
                    reason = "EOD"
                    for j in range(entry_i + 1, de[entry_i] + 1):
                        if is_l:
                            if ls[j] <= sl_s:
                                ex_i, ex_p, reason = j, sl_s, "SL"
                                break
                            if hs[j] >= tgt:
                                ex_i, ex_p, reason = j, tgt, "TGT"
                                break
                        else:
                            if hs[j] >= sl_s:
                                ex_i, ex_p, reason = j, sl_s, "SL"
                                break
                            if ls[j] <= tgt:
                                ex_i, ex_p, reason = j, tgt, "TGT"
                                break

                    r_m = ((ex_p - entry) if is_l else (entry - ex_p)) / risk
                    held = max(1, ex_i - entry_i)
                    fpnl = aw._calc_formula_pnl(r_m, risk, held, mkt[1], lot)
                    dt_s = datetime.datetime.fromtimestamp(ts_o[entry_i], IST).strftime("%d-%b %H:%M")

                    # Try matching real option 3m candle P&L only for active CE sample
                    rpnl_s = ""
                    if nm in opt_info and is_l:
                        _, _, _, o_lot, m3 = opt_info[nm]
                        p_in = _find_opt_bar_price(m3, ts_o[entry_i])
                        p_out = _find_opt_bar_price(m3, ts_o[ex_i])
                        if p_in and p_out:
                            rp = (p_out - p_in) * o_lot - CHARGES
                            rpnl_s = f" | CE₹{rp:+,.0f}"

                    spot_pts = (ex_p - entry) if is_l else (entry - ex_p)
                    rp_val = rp if (nm in opt_info and is_l and p_in and p_out) else None
                    trades.append((ts_o[entry_i], f"• {dt_s} {s['id']} {nm[:5]} {'B' if is_l else 'S'} {reason} | Spot:{spot_pts:+.1f}p ({r_m:+.1f}R) | F₹{fpnl:+,.0f}{rpnl_s}", fpnl, r_m, spot_pts, nm, rp_val))

    trades.sort(key=lambda x: x[0])
    if not trades:
        lines.append("• No AW16 signals in last ~7 trading days.")
    else:
        tot_f = sum(x[2] for x in trades)
        tot_r = sum(x[3] for x in trades)
        wins = sum(1 for x in trades if x[3] > 0)
        nif_pts = sum(x[4] for x in trades if x[5] == "NIFTY 50")
        sen_pts = sum(x[4] for x in trades if x[5] == "SENSEX")
        ce_pairs = [(x[2], x[6]) for x in trades if x[6] is not None]
        lines.append(
            f"Total: <b>{len(trades)}T</b> ({wins}W/{len(trades)-wins}L) | Spot R: <b>{tot_r:+.1f}R</b>\n"
            f"Spot Pts: NIFTY <b>{nif_pts:+.1f}</b> | SENSEX <b>{sen_pts:+.1f}</b>\n"
            f"Formula Total: <b>₹{tot_f:+,.0f}</b>"
        )
        if ce_pairs:
            f_sub = sum(a for a, _ in ce_pairs)
            c_sub = sum(b for _, b in ce_pairs)
            lines.append(f"CE Match ({len(ce_pairs)}T): F<b>₹{f_sub:+,.0f}</b> vs Real CE<b>₹{c_sub:+,.0f}</b>")
        for row_t in trades[-18:]:
            lines.append(row_t[1])
        if len(trades) > 18:
            lines.append(f"<i>(Showing last 18 of {len(trades)} signals)</i>")

    lines.append(f"\n<i>Done in {time.time()-t0:.1f}s (Read-Only, NO orders)</i>")
    send_tg("\n".join(lines))