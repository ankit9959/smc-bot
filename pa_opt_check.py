"""
pa_opt_check.py (v2) — Full 20d NIFTY / 11d SENSEX Real Dynamic ATM CE & PE Check
Telegram command: /optcheck
1. Fetches 35d Spot candles (1D..3m) directly from Angel One (covers full active option window).
2. Loads Angel One OpenAPIScripMaster.json to resolve EXACT nearest-expiry ATM CE & ATM PE
   strike at the exact moment of each trade's entry_spot (atm = round(entry_spot / step) * step).
3. Fetches that exact strike's real 3m option candles and computes REAL Option Entry/Exit LTP,
   Capital Used (entry_ltp * lot), and Real Net P&L ((exit_ltp - entry_ltp) * lot - Rs. 55)
   side-by-side with Formula P&L and Spot R.
100% READ-ONLY: zero orders placed, never modifies aw16_state.json or aw16_journal.csv.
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
SCRIP_URL = "https://margincalculator.angelone.in/OpenAPI_File/files/OpenAPIScripMaster.json"

# Dedicated deeper lookback for full 20d NIFTY / 11d SENSEX replay (does not touch live cache)
REPLAY_TF = {
    "1D":  ("ONE_DAY",        120, 125.0),
    "1H":  ("ONE_HOUR",        60,  20.0),
    "30m": ("THIRTY_MINUTE",   45,  10.0),
    "15m": ("FIFTEEN_MINUTE",  40,   5.0),
    "5m":  ("FIVE_MINUTE",     35,   5.0 / 3.0),
    "3m":  ("THREE_MINUTE",    35,   1.0),
}

# Exact active option lookback cutoffs (calendar start dates matching verified Angel One ranges)
OPT_RANGE_DAYS = {
    "NIFTY 50": 20,  # ~20 trading days
    "SENSEX":   11,  # ~11 trading days
}


def _fetch_candles(exch, tok, interval, from_s, to_s):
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
            r = requests.post(url, headers=hdr, json=body, proxies=px, timeout=22).json()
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


def _fetch_spot_tf(tf, now_dt):
    interval, lookback_days, theta_mult = REPLAY_TF[tf]
    today_str = now_dt.strftime("%Y-%m-%d")
    start_dt = now_dt - datetime.timedelta(days=lookback_days)
    from_s = start_dt.strftime("%Y-%m-%d 09:15")
    to_s = now_dt.strftime("%Y-%m-%d 15:30")
    loaded = {}
    for nm, exch, tok, lot, _, _, _ in aw.MARKETS:
        rows = _fetch_candles(exch, tok, interval, from_s, to_s)
        if not rows:
            return None
        tup = aw._build_mkt_tuple(rows, lot, theta_mult, tf, today_str, drop_forming=True)
        if tup is None:
            return None
        loaded[nm] = tup
        time.sleep(0.25)
    return loaded


def _load_option_chain_map(now_dt):
    """Build lookup: (nm, opt_type, strike_int) -> (opt_exch, symbol, token, lot, expiry_str) for nearest active expiry."""
    today = now_dt.date()
    try:
        resp = requests.get(SCRIP_URL, timeout=25)
        items = resp.json()
    except Exception:
        return {}, {}

    # Separate by market
    targets = {
        "NIFTY 50": ("NFO", "NIFTY",  "OPTIDX"),
        "SENSEX":   ("BFO", "SENSEX", "OPTIDX"),
    }
    by_mkt_exp = {"NIFTY 50": {}, "SENSEX": {}}
    for x in items:
        exch = x.get("exch_seg")
        name = x.get("name")
        itype = x.get("instrumenttype")
        for nm, (te, tn, ti) in targets.items():
            if exch == te and name == tn and itype == ti:
                exp_s = x.get("expiry", "")
                try:
                    exp_d = datetime.datetime.strptime(exp_s, "%d%b%Y").date()
                except Exception:
                    continue
                if exp_d < today:
                    continue
                by_mkt_exp[nm].setdefault(exp_d, []).append(x)

    lookup = {}
    chosen_exp = {}
    for nm, exp_map in by_mkt_exp.items():
        if not exp_map:
            continue
        nearest_exp = min(exp_map.keys())
        chosen_exp[nm] = nearest_exp.strftime("%d-%b-%Y")
        for x in exp_map[nearest_exp]:
            sym = x.get("symbol", "")
            tok = str(x.get("token", ""))
            lot = int(float(x.get("lotsize") or (65 if nm == "NIFTY 50" else 20)))
            try:
                # Angel One scrip master stores strike * 100
                strike = int(round(float(x.get("strike", 0)) / 100.0))
            except Exception:
                continue
            ot = "CE" if sym.endswith("CE") else ("PE" if sym.endswith("PE") else "")
            if ot and strike > 0 and tok:
                lookup[(nm, ot, strike)] = (targets[nm][0], sym, tok, lot, chosen_exp[nm])
    return lookup, chosen_exp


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


def _send_chunked(send_tg, lines, max_len=3600):
    buf = []
    cur = 0
    for ln in lines:
        add = len(ln) + 1
        if buf and cur + add > max_len:
            send_tg("\n".join(buf))
            buf = [ln]
            cur = add
        else:
            buf.append(ln)
            cur += add
    if buf:
        send_tg("\n".join(buf))


def run_opt_check(send_tg):
    t0 = time.time()
    now_dt = datetime.datetime.now(IST)
    from_35d = (now_dt - datetime.timedelta(days=35)).strftime("%Y-%m-%d 09:15")
    to_s = now_dt.strftime("%Y-%m-%d 15:30")

    lines = ["<b>AW16 FULL ACTIVE-EXPIRY REPLAY (20d NIFTY / 11d SENSEX)</b>"]

    # 1) Load nearest-expiry option chain map (all CE + PE strikes)
    opt_map, chosen_exp = _load_option_chain_map(now_dt)
    if not opt_map:
        lines.append("ERR: Could not load Angel One OpenAPIScripMaster.json")
        send_tg("\n".join(lines))
        return
    for nm in ("NIFTY 50", "SENSEX"):
        lines.append(f"• {nm} Nearest Expiry: <b>{chosen_exp.get(nm, 'N/A')}</b>")

    # 2) Fetch deeper spot TFs for full replay coverage
    tf_data = {}
    for tf in ("1D", "1H", "30m", "15m", "5m", "3m"):
        ld = _fetch_spot_tf(tf, now_dt)
        if not ld:
            lines.append(f"ERR Spot TF {tf}: fetch empty")
            send_tg("\n".join(lines))
            return
        tf_data[tf] = ld

    # Build exact date cutoffs: last 20 trading days for NIFTY, last 11 trading days for SENSEX
    def _trading_day_cutoff(mkt_tup, n_days):
        ts_o = mkt_tup[12]
        dates = sorted({datetime.datetime.fromtimestamp(ep, IST).strftime("%Y-%m-%d") for ep in ts_o})
        return dates[-n_days] if len(dates) >= n_days else (dates[0] if dates else "2026-01-01")

    cut_date = {
        nm: _trading_day_cutoff(tf_data["3m"][nm], OPT_RANGE_DAYS[nm])
        for nm in ("NIFTY 50", "SENSEX")
    }
    lines.append(f"• Window: NIFTY from <b>{cut_date['NIFTY 50']}</b> (20d) | SENSEX from <b>{cut_date['SENSEX']}</b> (11d)")

    # 3) Generate AW16 signals (exact backtest parity)
    need_htfs = {s["htag"].split(":")[0] for s in aw.AW16 if s["htag"] != "NONE"}
    tf_bias = {htf: pmb._compute_htf_bias(tf_data[htf]) for htf in need_htfs}

    by_lm = {}
    for s in aw.AW16:
        by_lm.setdefault((s["ltf"], s["mode"]), []).append(s)

    opt_cache = {}  # (exch, tok) -> candles_3m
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
            for nm, _, _, lot, step, _, _ in aw.MARKETS:
                raw = sm.get(nm)
                if not raw:
                    continue
                mkt = ld[nm]
                mins_a, ds, de, ts_o, hs, ls, cs = mkt[6], mkt[7], mkt[8], mkt[12], mkt[3], mkt[4], mkt[5]
                al = pmb._align_htf(ts_o, hb[nm][0], hb[nm][1][bt]) if htf else None
                seen_days = set()
                for entry_i, is_l, lv_p in raw:
                    d_str = datetime.datetime.fromtimestamp(ts_o[entry_i], IST).strftime("%Y-%m-%d")
                    if d_str < cut_date[nm]:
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
                    spot_pts = (ex_p - entry) if is_l else (entry - ex_p)
                    fpnl = aw._calc_formula_pnl(r_m, risk, held, mkt[1], lot)

                    # Dynamic EXACT ATM CE / PE strike at entry_spot!
                    ot = "CE" if is_l else "PE"
                    atm_strike = int(round(entry / step) * step)
                    opt_row = opt_map.get((nm, ot, atm_strike))
                    real_pnl = None
                    cap_used = 0.0
                    opt_lbl = f"{atm_strike}{ot}"
                    if opt_row:
                        o_exch, o_sym, o_tok, o_lot, _ = opt_row
                        ck = (o_exch, o_tok)
                        if ck not in opt_cache:
                            opt_cache[ck] = _fetch_candles(o_exch, o_tok, "THREE_MINUTE", from_35d, to_s)
                            time.sleep(0.18)
                        m3 = opt_cache[ck]
                        p_in = _find_opt_bar_price(m3, ts_o[entry_i])
                        p_out = _find_opt_bar_price(m3, ts_o[ex_i])
                        if p_in and p_out:
                            cap_used = p_in * o_lot
                            real_pnl = (p_out - p_in) * o_lot - CHARGES
                            opt_lbl = f"{atm_strike}{ot}({p_in:.0f}→{p_out:.0f})"

                    dt_s = datetime.datetime.fromtimestamp(ts_o[entry_i], IST).strftime("%d-%b %H:%M")
                    rp_s = f" | R₹<b>{real_pnl:+,.0f}</b>" if real_pnl is not None else " | R:N/A"
                    row_txt = f"• {dt_s} {s['id']} {nm[:5]} {ot} {reason} ({r_m:+.1f}R) {opt_lbl} F₹{fpnl:+,.0f}{rp_s}"
                    trades.append((ts_o[entry_i], row_txt, fpnl, real_pnl, r_m, spot_pts, nm, cap_used))

    trades.sort(key=lambda x: x[0])
    if not trades:
        lines.append("\nNo AW16 trades found in range.")
        _send_chunked(send_tg, lines)
        return

    n = len(trades)
    tot_f = sum(x[2] for x in trades)
    tot_r = sum(x[4] for x in trades)
    wins = sum(1 for x in trades if x[4] > 0)
    real_rows = [x for x in trades if x[3] is not None]
    n_real = len(real_rows)
    tot_real = sum(x[3] for x in real_rows)
    tot_f_matched = sum(x[2] for x in real_rows)
    nif_pts = sum(x[5] for x in trades if x[6] == "NIFTY 50")
    sen_pts = sum(x[5] for x in trades if x[6] == "SENSEX")
    caps = [x[7] for x in real_rows if x[7] > 0]
    avg_cap = sum(caps) / len(caps) if caps else 0.0

    # Real DD on matched trades
    eq = peak = dd_real = 0.0
    for x in real_rows:
        eq += x[3]
        if eq > peak:
            peak = eq
        if peak - eq > dd_real:
            dd_real = peak - eq

    lines.append(
        f"\n<b>SUMMARY ({n}T | {wins}W/{n-wins}L | Spot R: {tot_r:+.1f}R)</b>\n"
        f"Spot Pts: NIFTY <b>{nif_pts:+.1f}</b> | SENSEX <b>{sen_pts:+.1f}</b>\n"
        f"Formula Total ({n}T): <b>₹{tot_f:+,.0f}</b>\n"
        f"<b>REAL ATM CE/PE MATCH ({n_real}/{n}T):</b>\n"
        f"  • Real Net P&amp;L (-₹55): <b>₹{tot_real:+,.0f}</b> (MaxDD ₹{dd_real:,.0f})\n"
        f"  • Formula (same {n_real}T): ₹{tot_f_matched:+,.0f}\n"
        f"  • Avg Capital/Trade: ₹{avg_cap:,.0f}\n"
        f"  • Strikes Fetched: {len(opt_cache)}\n"
    )

    lines.append("<b>ALL TRADES:</b>")
    for x in trades:
        lines.append(x[1])
    lines.append(f"\n<i>Done in {time.time()-t0:.1f}s (Read-Only, NO orders)</i>")
    _send_chunked(send_tg, lines)