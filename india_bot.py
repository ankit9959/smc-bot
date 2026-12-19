import pa_opt_check
import pa_aw16_live
import os, time, requests, threading
from datetime import datetime, timezone, timedelta
import smc_bot, angel_api

IST = timezone(timedelta(hours=5, minutes=30))
HDR = {"User-Agent": "Mozilla/5.0"}

INDICES = [
    ("BANKNIFTY", "%5ENSEBANK", 30, 100, (180, 260)),
    ("FINNIFTY", "NIFTY_FIN_SERVICE.NS", 60, 50, (90, 140)),
    ("NIFTY 50", "%5ENSEI", 65, 50, (85, 125)),
    ("SENSEX", "%5EBSESN", 20, 100, (180, 260)),
]

_last_candle_ts = {}
_daily_date = None
_daily_count = 0
_active_india = {}
_done_today = set()
_cap = float(os.environ.get("INDIA_CAPITAL", "16000"))
_upd_off = None
_last_hb = 0.0
_last_err = "None"
_err_cd = {}

def send_india_telegram(msg):
    tok = os.environ.get("INDIA_TELEGRAM_TOKEN", "").strip() or ""
    cid = os.environ.get("TELEGRAM_CHAT_ID", "").strip() or getattr(smc_bot, "TELEGRAM_CHAT_ID", "")
    if not tok or not cid:
        return
    try:
        requests.post(f"https://api.telegram.org/bot{tok}/sendMessage", json={"chat_id": cid, "text": msg, "parse_mode": "HTML", "reply_markup": {"keyboard": [[{"text": "🟢 Auto ON"}, {"text": "🔴 Auto OFF"}, {"text": "📊 Status"}], [{"text": "🩺 Health Check"}, {"text": "🧪 Test Strikes"}, {"text": "📈 1Y Backtest"}], [{"text": "💰 Cap ₹15k"}, {"text": "💰 Cap ₹35k"}, {"text": "✏️ Custom Cap"}]], "resize_keyboard": True}}, timeout=10)
    except Exception as e:
        print("India TG err:", e)

def send_india_inline(msg, buttons):
    tok = os.environ.get("INDIA_TELEGRAM_TOKEN", "").strip() or ""
    cid = os.environ.get("TELEGRAM_CHAT_ID", "").strip() or getattr(smc_bot, "TELEGRAM_CHAT_ID", "")
    if not tok or not cid:
        return
    try:
        rr = requests.post(f"https://api.telegram.org/bot{tok}/sendMessage", json={"chat_id": cid, "text": msg, "parse_mode": "HTML", "reply_markup": {"inline_keyboard": buttons}}, timeout=15).json()
        if not rr.get("ok"):
            print("TG inline reject:", rr)
    except Exception as e:
        print("India inline err:", e)

def _run_pa_btn(mode, yr, pg):
    tok = os.environ.get("INDIA_TELEGRAM_TOKEN", "").strip() or ""
    cid = os.environ.get("TELEGRAM_CHAT_ID", "").strip() or getattr(smc_bot, "TELEGRAM_CHAT_ID", "")
    mid = None
    last_t = [0.0]
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{tok}/sendMessage",
            json={"chat_id": cid, "text": f"⏳ Starting {yr} PA/SMC {mode}..."},
            timeout=10,
        ).json()
        mid = r.get("result", {}).get("message_id")
    except Exception:
        pass

    def _prog(txt):
        if not mid:
            return
        now_t = time.time()
        if now_t - last_t[0] < 1.5:
            return
        last_t[0] = now_t
        try:
            requests.post(
                f"https://api.telegram.org/bot{tok}/editMessageText",
                json={"chat_id": cid, "message_id": mid, "text": txt},
                timeout=8,
            )
        except Exception:
            pass

    try:
        import pa_smc_bt
        txt, btns = pa_smc_bt.run_mode(mode, yr, pg, prog=_prog)
        if mid:
            try:
                requests.post(f"https://api.telegram.org/bot{tok}/deleteMessage", json={"chat_id": cid, "message_id": mid}, timeout=5)
            except Exception:
                pass
        send_india_inline(txt, btns)
    except Exception as ex:
        send_india_telegram(f"<b>PA BT ERR:</b> {str(ex)[:300]}")



def _run_mtf_btn(mode, ltf, htf, yr, pg):
    tok = os.environ.get("INDIA_TELEGRAM_TOKEN", "").strip() or ""
    cid = os.environ.get("TELEGRAM_CHAT_ID", "").strip() or getattr(smc_bot, "TELEGRAM_CHAT_ID", "")
    mid = None
    last_t = [0.0]
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{tok}/sendMessage",
            json={"chat_id": cid, "text": f"⏳ Starting {yr} MTF {mode} (E:{ltf} C:{htf})..."},
            timeout=10,
        ).json()
        mid = r.get("result", {}).get("message_id")
    except Exception:
        pass

    def _prog(txt):
        if not mid:
            return
        now_t = time.time()
        if now_t - last_t[0] < 1.5:
            return
        last_t[0] = now_t
        try:
            requests.post(
                f"https://api.telegram.org/bot{tok}/editMessageText",
                json={"chat_id": cid, "message_id": mid, "text": txt},
                timeout=8,
            )
        except Exception:
            pass

    try:
        import pa_mtf_bt
        txt, btns = pa_mtf_bt.run_mtf(mode, ltf, htf, yr, pg, prog=_prog)
        if mid:
            try:
                requests.post(f"https://api.telegram.org/bot{tok}/deleteMessage", json={"chat_id": cid, "message_id": mid}, timeout=5)
            except Exception:
                pass
        send_india_inline(txt, btns)
    except Exception as ex:
        send_india_telegram(f"<b>MTF BT ERR:</b> {str(ex)[:300]}")



def _run_eb_btn(yr, f_start, pg):
    tok = os.environ.get("INDIA_TELEGRAM_TOKEN", "").strip() or ""
    cid = os.environ.get("TELEGRAM_CHAT_ID", "").strip() or getattr(smc_bot, "TELEGRAM_CHAT_ID", "")
    mid = None
    last_t = [0.0]
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{tok}/sendMessage",
            json={"chat_id": cid, "text": f"⏳ Starting {yr} EMA {f_start}-{min(200, f_start+4)}..."},
            timeout=10,
        ).json()
        mid = r.get("result", {}).get("message_id")
    except Exception:
        pass

    def _prog(txt):
        if not mid:
            return
        now_t = time.time()
        if now_t - last_t[0] < 1.5:
            return
        last_t[0] = now_t
        try:
            requests.post(
                f"https://api.telegram.org/bot{tok}/editMessageText",
                json={"chat_id": cid, "message_id": mid, "text": txt},
                timeout=8,
            )
        except Exception:
            pass

    try:
        import ema_bt
        txt, btns = ema_bt.run_batch(yr, f_start, pg, prog=_prog)
        if mid:
            try:
                requests.post(f"https://api.telegram.org/bot{tok}/deleteMessage", json={"chat_id": cid, "message_id": mid}, timeout=5)
            except Exception:
                pass
        send_india_inline(txt, btns)
    except Exception as ex:
        send_india_telegram(f"<b>EMA BT ERR:</b> {str(ex)[:300]}")


def _run_sb_btn(yr, f_start, pg):
    tok = os.environ.get("INDIA_TELEGRAM_TOKEN", "").strip() or ""
    cid = os.environ.get("TELEGRAM_CHAT_ID", "").strip() or getattr(smc_bot, "TELEGRAM_CHAT_ID", "")
    mid = None
    last_t = [0.0]
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{tok}/sendMessage",
            json={"chat_id": cid, "text": f"⏳ Starting {yr} ST {f_start}-{min(200, f_start+4)}..."},
            timeout=10,
        ).json()
        mid = r.get("result", {}).get("message_id")
    except Exception:
        pass

    def _prog(txt):
        if not mid:
            return
        now_t = time.time()
        if now_t - last_t[0] < 1.5:
            return
        last_t[0] = now_t
        try:
            requests.post(
                f"https://api.telegram.org/bot{tok}/editMessageText",
                json={"chat_id": cid, "message_id": mid, "text": txt},
                timeout=8,
            )
        except Exception:
            pass

    try:
        import st_bt
        txt, btns = st_bt.run_batch(yr, f_start, pg, prog=_prog)
        if mid:
            try:
                requests.post(f"https://api.telegram.org/bot{tok}/deleteMessage", json={"chat_id": cid, "message_id": mid}, timeout=5)
            except Exception:
                pass
        send_india_inline(txt, btns)
    except Exception as ex:
        send_india_telegram(f"<b>ST BT ERR:</b> {str(ex)[:300]}")


def _ema(vals, n):
    out = [vals[0]] * len(vals); k = 2 / (n + 1)
    for i in range(1, len(vals)): out[i] = vals[i] * k + out[i-1] * (1 - k)
    return out

def _poll_tg_cmds():
    global _cap, _upd_off
    tok = os.environ.get("INDIA_TELEGRAM_TOKEN", "").strip() or ""
    cid = str(os.environ.get("TELEGRAM_CHAT_ID", "").strip() or getattr(smc_bot, "TELEGRAM_CHAT_ID", ""))
    if not tok or not cid: return
    try:
        prm = {"timeout": 1} if _upd_off is None else {"offset": _upd_off, "timeout": 1}
        res = requests.get(f"https://api.telegram.org/bot{tok}/getUpdates", params=prm, timeout=5).json().get("result", [])
        if _upd_off is None:
            _upd_off = (res[-1]["update_id"] + 1) if res else 0; return
        for u in res:
            _upd_off = u["update_id"] + 1
            cq = u.get("callback_query")
            if cq:
                if str(cq.get("message", {}).get("chat", {}).get("id", "")) == cid:
                    try:
                        requests.post(f"https://api.telegram.org/bot{tok}/answerCallbackQuery", json={"callback_query_id": cq["id"]}, timeout=5)
                    except Exception:
                        pass
                    data = cq.get("data", "")
                    if data.startswith("sb:"):
                        pts = data.split(":")
                        if len(pts) == 4:
                            yr, ps, pg = int(pts[1]), int(pts[2]), int(pts[3])
                            send_india_telegram(f"Running {yr} ST P{ps}-{min(200, ps+4)} x M0.1-20.0 (Pg {pg+1})...")
                            threading.Thread(target=_run_sb_btn, args=(yr, ps, pg), daemon=True).start()
                            continue
                    if data.startswith("pa:"):
                        parts = data.split(":")
                        if len(parts) == 4:
                            threading.Thread(target=_run_pa_btn, args=(parts[1], int(parts[2]), int(parts[3])), daemon=True).start()
                        return
                    if data.startswith("mtf:"):
                        parts = data.split(":")
                        if len(parts) == 6:
                            threading.Thread(target=_run_mtf_btn, args=(parts[1], parts[2], parts[3], int(parts[4]), int(parts[5])), daemon=True).start()
                        return
                    if data.startswith("eb:"):
                        pts = data.split(":")
                        if len(pts) == 4:
                            yr, fs, pg = int(pts[1]), int(pts[2]), int(pts[3])
                            send_india_telegram(f"Running {yr} EMA {fs}-{min(200, fs+4)} x 1-200 (Pg {pg+1})...")
                            threading.Thread(target=_run_eb_btn, args=(yr, fs, pg), daemon=True).start()
                continue
            m = u.get("message", {})
            if str(m.get("chat", {}).get("id", "")) != cid: continue
            if (m.get("text") or "").strip().lower().startswith("/full10yr"):
                _ps = (m.get("text") or "").strip().split()
                _sy = int(_ps[1]) if len(_ps) > 1 and _ps[1].isdigit() else 2018
                threading.Thread(target=_run_mtf_btn, args=("FULL10YR", "3m", "NONE", _sy, 0), daemon=True).start()
                continue
            if (m.get("text") or "").strip().lower().startswith("/portfinal"):
                threading.Thread(target=_run_mtf_btn, args=("PORTFINAL", "3m", "NONE", 2026, 0), daemon=True).start()
                continue
            if (m.get("text") or "").strip().lower().startswith("/xtest1000"):
                threading.Thread(target=_run_mtf_btn, args=("XTEST1000", "3m", "NONE", 2026, 0), daemon=True).start()
                continue
            if (m.get("text") or "").strip().lower().startswith("/auto10yr"):
                threading.Thread(target=_run_mtf_btn, args=("AUTO10YR", "3m", "NONE", 2026, 0), daemon=True).start()
                continue
            if (m.get("text") or "").strip().lower().startswith("/port10"):
                threading.Thread(target=_run_mtf_btn, args=("PORT10", "3m", "NONE", 2025, 0), daemon=True).start()
                continue
            if (m.get("text") or "").strip().lower().startswith("/port5yr"):
                threading.Thread(target=_run_mtf_btn, args=("PORT5YR", "3m", "NONE", 2025, 0), daemon=True).start()
                continue
            if (m.get("text") or "").strip().lower().startswith("/wf5yr"):
                threading.Thread(target=_run_mtf_btn, args=("WF5YR", "3m", "NONE", 2025, 0), daemon=True).start()
                continue
            if (m.get("text") or "").strip().lower().startswith("/full26"):
                threading.Thread(target=_run_mtf_btn, args=("FULL26", "3m", "NONE", 2026, 0), daemon=True).start()
                continue
            if (m.get("text") or "").strip().lower().startswith("/mtf22"):
                threading.Thread(target=_run_mtf_btn, args=("XC22", "3m", "NONE", 2022, 0), daemon=True).start()
                continue
            if (m.get("text") or "").strip().lower().startswith("/mtf23"):
                threading.Thread(target=_run_mtf_btn, args=("XC23", "3m", "NONE", 2023, 0), daemon=True).start()
                continue
            if (m.get("text") or "").strip().lower().startswith("/mtf24"):
                threading.Thread(target=_run_mtf_btn, args=("XC24", "3m", "NONE", 2024, 0), daemon=True).start()
                continue
            if (m.get("text") or "").strip().lower().startswith("/mtf25"):
                threading.Thread(target=_run_mtf_btn, args=("XC", "3m", "NONE", 2025, 0), daemon=True).start()
                continue
            if (m.get("text") or "").strip().lower().startswith("/mtf"):
                threading.Thread(target=_run_mtf_btn, args=("ALL", "3m", "NONE", 2026, 0), daemon=True).start()
                continue
            if (m.get("text") or "").strip().lower().startswith("/pa"):
                threading.Thread(target=_run_pa_btn, args=("SWP", 2026, 0), daemon=True).start()
                continue
            if str(m.get("text", "")).strip().lower() in ("/st", "st"):
                send_india_telegram("Running 2026 ST P1-5 x M0.1-20.0 (Pg 1)...")
                threading.Thread(target=_run_sb_btn, args=(2026, 1, 0), daemon=True).start()
                continue
            txt = m.get("text", "").strip().lower()
            if txt in ("/on", "on", "🟢 auto on"):
                angel_api._auto_trade = True
                send_india_telegram("<b>AUTO-TRADE: ON 🟢</b>\nReal Angel One Orders Active!")
            elif txt in ("/off", "off", "🔴 auto off"):
                angel_api._auto_trade = False
                send_india_telegram("<b>AUTO-TRADE: OFF 🔴</b>\nPaper Mode Active")
            elif txt in ("/ema", "ema"):
                send_india_telegram("Starting 2026 3m Full EMA (Fast 1-5 x Slow 1-200)...")
                threading.Thread(target=_run_eb_btn, args=(2026, 1, 0), daemon=True).start()
            elif txt in ("/btlive", "btlive"):
                send_india_telegram("Running 1-Year Live-Rule Backtest (~20s)...")
                threading.Thread(target=lambda: send_india_telegram(angel_api.run_1y_live()), daemon=True).start()
            elif txt in ("/btmon", "btmon"):
                send_india_telegram("Checking 1-Year Mondays (~15s)...")
                threading.Thread(target=lambda: send_india_telegram(angel_api.run_1y_monday()), daemon=True).start()
            elif txt in ("/bt1y", "bt1y", "📈 1y backtest"):
                send_india_telegram("Running 1-Year Angel Backtest (~20s)...")
                threading.Thread(target=lambda: send_india_telegram(angel_api.run_1y_backtest()), daemon=True).start()
            elif txt in ("/test", "test", "🧪 test strikes"):
                out = ["<b>ANGEL CONTRACT TEST:</b>"]
                for nm, sym, lot, step, pr in INDICES:
                    try:
                        cd_t, src_t = _get_candles(nm, sym)
                        spot = cd_t[-1]["c"]
                        atm = round(spot / step) * step
                        osym, otok, rlot, ltp = angel_api.find_option_by_price(nm, atm, step, "CE", pr[0], pr[1])
                        out.append(f"{nm} ({src_t}): {osym} | Lot {rlot} | LTP ₹{ltp}")
                    except Exception as ex:
                        out.append(f"{nm}: ERR {ex}")
                send_india_telegram("\n".join(out))
            elif txt in ("/health", "health", "🩺 health check"):
                send_india_telegram(_health_report())
            elif txt in ("/aw16", "aw16"):
                send_india_telegram(pa_aw16_live.status_text())
            elif txt.startswith("/awcap"):
                parts = txt.split()
                n = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
                send_india_telegram(pa_aw16_live.set_cap(n))
            elif txt in ("/awexport", "awexport"):
                send_india_telegram("⏳ Exporting AW16 2025-2026 trades CSV (Read-Only)...")
                import pa_export_aw16
                threading.Thread(target=lambda: pa_export_aw16.run_export(send_india_telegram), daemon=True).start()
            elif txt in ("/optcheck", "optcheck"):
                send_india_telegram("⏳ Checking Angel One option range & last 7d AW16 signals...")
                threading.Thread(target=lambda: pa_opt_check.run_opt_check(send_india_telegram), daemon=True).start()
            elif txt in ("/awjournal", "awjournal"):
                threading.Thread(target=lambda: pa_aw16_live.journal_summary_and_send(send_india_telegram), daemon=True).start()
            elif txt in ("/awtest", "awtest"):
                send_india_telegram("⏳ AW16 dry-run test starting (no orders)...")
                threading.Thread(target=lambda: send_india_telegram(pa_aw16_live.dry_run_test()), daemon=True).start()
            elif txt in ("/status", "status", "📊 status"):
                b = angel_api.get_balance()
                m = "ON 🟢" if angel_api._auto_trade else "OFF 🔴 (Paper)"
                send_india_telegram(f"<b>STATUS:</b> {m}\nBalance: ₹{b:,.2f}" if b is not None else f"<b>STATUS:</b> {m}")
            elif txt == "✏️ custom cap":
                send_india_telegram("તમારું નવું Capital લખીને મોકલો (દા.ત. <code>22000</code> અથવા <code>45000</code>):")
            elif txt.replace(".", "", 1).isdigit():
                _cap = float(txt)
                send_india_telegram(f"<b>Cap Set: ₹{_cap:,.0f}</b>")
            elif txt in ("💰 cap ₹15k", "💰 cap ₹35k", "/start", "/menu"):
                if "15k" in txt: _cap = 15000.0
                elif "35k" in txt: _cap = 35000.0
                elif "1l" in txt: _cap = 100000.0
                send_india_telegram(f"<b>Cap Set: ₹{_cap:,.0f}</b>")
            elif txt.startswith("/bal") or txt.startswith("bal"):
                parts = txt.replace("/bal", "").replace("bal", "").strip().split()
                if parts and parts[0].replace(".", "", 1).isdigit(): _cap = float(parts[0])
                real_b = angel_api.get_balance()
                b = real_b if real_b is not None else _cap
                send_india_telegram(f"<b>Wallet Balance: ₹{b:,.2f}</b>")
    except Exception: pass

def _close_trade(name, tr, live_price, title):
    global _cap
    qty = tr["lots"] * tr["lot"]
    ord_note = ""
    if tr.get("opt_sym") and tr.get("opt_tok"):
        ok, res = angel_api.place_order(tr["opt_sym"], tr["opt_tok"], qty, "SELL")
        if not ok and angel_api._auto_trade: _alert_err(f"SELL_{name}", res)
    ord_note = f"\nOrder SELL: {'ID ' + str(res) if ok else res}"
    res_r = ((live_price - tr["entry"]) if tr["type"] == "CE" else (tr["entry"] - live_price)) / tr["risk"]
    mins_held = max(5.0, (time.time() - tr["entry_ts"]) / 60.0)
    net = (res_r * tr["risk"] * 0.35 * qty) - ((mins_held / 5.0) * 0.15 * qty) - (55.0 + 10.0 * (tr["lots"] - 1))
    real_b = angel_api.get_balance()
    if real_b is not None and tr.get("bal_before") is not None:
        _cap = max(0.0, _cap + (real_b - tr["bal_before"]))
    else:
        _cap += net
    bal_str = f"₹{real_b:,.2f}" if real_b is not None else f"₹{_cap:,.0f}"
    send_india_telegram(f"<b>{title}: {name} {tr['type']} ({tr['lots']}L)</b>\nSpot: {live_price:.2f} | Wallet: {bal_str}{ord_note}")
    _active_india.pop(name, None)

def _alert_err(key, msg):
    global _last_err
    _last_err = f"{key}: {msg}"
    now_ts = time.time()
    if now_ts - _err_cd.get(key, 0) >= 300:
        _err_cd[key] = now_ts
        send_india_telegram(f"⚠️ <b>BOT ERROR ({key}):</b>\n{msg}")

def _health_report():
    lines = ["🩺 <b>A-TO-Z HEALTH CHECK:</b>"]
    _, err = angel_api.ensure_login()
    lines.append(f"1. Angel Login & IP: {'OK ✅' if not err else 'ERR ❌ ' + str(err)}")
    b = angel_api.get_balance()
    lines.append(f"2. Broker Balance: {f'₹{b:,.2f} ✅' if b is not None else 'ERR ❌'}")
    c_ok, s_ok = [], []
    for nm, sym, lot, step, pr in INDICES:
        try:
            cd, src = _get_candles(nm, sym)
            sp = cd[-1]["c"]
            c_ok.append(f"{nm[:2]}:{src}({len(cd)})")
            atm = round(sp / step) * step
            osym, _, _, ltp = angel_api.find_option_by_price(nm, atm, step, "CE", pr[0], pr[1])
            s_ok.append(f"{nm[:2]}:₹{ltp}" if osym and ltp else f"{nm[:2]}:❌")
        except Exception:
            c_ok.append(f"{nm[:2]}:❌"); s_ok.append(f"{nm[:2]}:❌")
    lines.append("3. Candles: " + " | ".join(c_ok))
    lines.append("4. Strikes: " + " | ".join(s_ok))
    m = "ON 🟢" if angel_api._auto_trade else "OFF 🔴"
    lines.append(f"5. Auto: {m} | Cap: ₹{_cap:,.0f} | Today: {_daily_count}/4")
    act = ", ".join(f"{k}(SL:{v['sl']:.1f})" for k, v in _active_india.items()) or "None"
    lines.append(f"6. Active Trades: {act}")
    lines.append(f"7. Last Error: {_last_err}")
    return "\n".join(lines)

def _get_candles(name, sym):
    cd = angel_api.get_5m_candles(name)
    if cd and len(cd) >= 210: return cd, "Angel"
    return None, "AngelErr"

def _adx(cd):
    atr = psm = nsm = adx = 0.0
    for k in range(1, len(cd)):
        h, l = cd[k]["h"], cd[k]["l"]
        ph, pl, pc = cd[k-1]["h"], cd[k-1]["l"], cd[k-1]["c"]
        tr = max(h - l, abs(h - pc), abs(l - pc))
        up, dn = h - ph, pl - l
        pdm = up if (up > dn and up > 0) else 0.0
        ndm = dn if (dn > up and dn > 0) else 0.0
        atr = atr * (13/14) + tr / 14
        psm = psm * (13/14) + pdm / 14
        nsm = nsm * (13/14) + ndm / 14
        pdi = (100 * psm / atr) if atr > 0 else 0.0
        ndi = (100 * nsm / atr) if atr > 0 else 0.0
        dx = (100 * abs(pdi - ndi) / (pdi + ndi)) if (pdi + ndi) > 0 else 0.0
        adx = adx * (13/14) + dx / 14
    return adx

def _check_active_trades(name, live_price, now):
    tr = _active_india.get(name)
    if not tr: return
    mins = now.hour * 60 + now.minute
    if mins >= 15*60 + 20:
        _close_trade(name, tr, live_price, "EOD EXIT (03:20 PM)"); return
    hit_sl = (live_price <= tr["sl"]) if tr["type"] == "CE" else (live_price >= tr["sl"])
    if hit_sl:
        st = tr["step"]
        msg = "SL Hit" if st == 0 else ("1:1 Cost-to-Cost BE Exit" if st == 1 else f"Trailing SL Hit (Locked 1:{st-1} Profit!)")
        _close_trade(name, tr, live_price, msg); return
    r_now = ((live_price - tr["entry"]) if tr["type"] == "CE" else (tr["entry"] - live_price)) / tr["risk"]
    if 1.5 <= r_now < 2.0 and not tr.get("l15"):
        tr["l15"] = True
        sl15 = tr["entry"] + 0.5 * tr["risk"] if tr["type"] == "CE" else tr["entry"] - 0.5 * tr["risk"]
        if (tr["type"] == "CE" and sl15 > tr["sl"]) or (tr["type"] == "PE" and sl15 < tr["sl"]):
            tr["sl"] = sl15
            send_india_telegram(f"<b>1:1.5 REACHED (Lock +0.5R): {name} {tr['type']}</b>\nSpot: {live_price:.2f} | New SL: {tr['sl']:.2f}")
    if r_now >= 1.0 and int(r_now) > tr["step"]:
        ns = int(r_now); tr["step"] = ns
        tr["sl"] = tr["entry"] + (ns - 1) * tr["risk"] if tr["type"] == "CE" else tr["entry"] - (ns - 1) * tr["risk"]
        lbl = "Move SL to Cost" if ns == 1 else f"Trail SL to 1:{ns-1}"
        send_india_telegram(f"<b>1:{ns} REACHED ({lbl}): {name} {tr['type']}</b>\nSpot: {live_price:.2f} | New SL: {tr['sl']:.2f}")

def scan_india_5m_ema():
    global _daily_date, _daily_count
    now = datetime.now(IST)
    if now.weekday() not in (0, 1, 2, 3, 4): return
    today = now.date()
    if _daily_date != today:
        _daily_date = today; _daily_count = 0; _active_india.clear(); _done_today.clear()
    mins = now.hour * 60 + now.minute
    if mins < 9*60 + 20 or mins > 15*60 + 25: return
    global _last_hb
    if time.time() - _last_hb >= 900:
        _last_hb = time.time()
        act = ", ".join(f"{k}(SL:{v['sl']:.1f})" for k, v in _active_india.items()) or "Scanning"
        send_india_telegram(f"📡 <b>15m LIVE SCAN OK ({now.strftime('%H:%M')} IST)</b>\nTrades: {_daily_count}/4 | Status: {act} | Err: {_last_err}")
    for name, sym, lot, step, pr in INDICES:
        try:
            cd, _ = _get_candles(name, sym)
            if not cd or len(cd) < 210: continue
            _check_active_trades(name, cd[-1]["c"], now)
            in_win = (9*60+20 <= mins < 10*60+30) or (13*60+30 <= mins < 14*60+30)
            if name in _active_india or name in _done_today or _daily_count >= 4 or not in_win: continue
            cd = cd[:-1]; cl = [x["c"] for x in cd]
            e9, e21, e200 = _ema(cl, 10), _ema(cl, 50), _ema(cl, 200)
            i = len(cd) - 1
            if _last_candle_ts.get(name) == cd[i]["t"]: continue
            if _adx(cd) < 14.0: continue
            opt_type = None
            if e9[i] > e21[i] and e9[i-1] <= e21[i-1] and cl[i] > e200[i]:
                opt_type = "CE"; sl = min(x["l"] for x in cd[i-5:i+1])
            elif e9[i] < e21[i] and e9[i-1] >= e21[i-1] and cl[i] < e200[i]:
                opt_type = "PE"; sl = max(x["h"] for x in cd[i-5:i+1])
            if opt_type:
                _last_candle_ts[name] = cd[i]["t"]
                entry = cl[i]; risk = abs(entry - sl)
                if risk <= 0 or risk / entry < 0.0005: continue
                if risk > entry * 0.0025:
                    risk = entry * 0.0025
                    sl = (entry - risk) if opt_type == "CE" else (entry + risk)
                real_b = angel_api.get_balance()
                bal = min(real_b, _cap) if (angel_api._auto_trade and real_b is not None) else _cap
                atm = round(entry / step) * step
                opt_sym, opt_tok, real_lot, opt_ltp = angel_api.find_option_by_price(name, atm, step, opt_type, pr[0], pr[1])
                if not opt_sym:
                    send_india_telegram(f"⏭️ <b>SKIPPED {name}:</b> No strike in ₹{pr[0]}-{pr[1]} with 50k+ Vol")
                    continue
                lot_use = real_lot or lot
                cost1 = (opt_ltp * lot_use) if opt_ltp else (pr[1] * lot_use)
                lots = min(max(1, int(bal // 20000)), int(bal // cost1)) if bal >= cost1 else 0
                if lots <= 0:
                    send_india_telegram(f"<b>SKIPPED {name}:</b> Bal ₹{bal:,.0f} under 1 Lot ₹{cost1:,.0f}")
                    continue
                qty = lots * lot_use
                ord_msg = "No Contract"
                if not opt_sym: _alert_err(f"STRIKE_{name}", f"No contract found near {atm}")
                if opt_sym and opt_tok:
                    ok, res = angel_api.place_order(opt_sym, opt_tok, qty, "BUY")
                    if not ok and angel_api._auto_trade: _alert_err(f"BUY_{name}", res); _done_today.add(name); continue
                    ord_msg = f"BUY ID {res}" if ok else res
                _daily_count += 1; _done_today.add(name)
                be = entry + risk if opt_type == "CE" else entry - risk
                _active_india[name] = {"type": opt_type, "entry": entry, "risk": risk, "sl": sl, "step": 0, "lots": lots, "lot": lot_use, "entry_ts": time.time(), "opt_sym": opt_sym, "opt_tok": opt_tok, "bal_before": real_b}
                ltp_s = f"₹{opt_ltp:.2f}" if opt_ltp else "N/A"
                send_india_telegram(f"<b>INDIA 5M EMA ({_daily_count}/4): {name} {opt_type}</b>\nContract: {opt_sym or atm} | LTP: {ltp_s}\nLots: {lots} ({qty} Qty) | Bal: ₹{bal:,.0f}\nSpot: {entry:.2f} | SL: {sl:.2f} | BE: {be:.2f}\nOrder: {ord_msg}")
        except Exception as e:
            print(f"India scan err {name}:", e); _alert_err(f"SCAN_{name}", str(e))

def run_india_loop():
    _poll_tg_cmds()
    ang_msg = angel_api.test_angel_login()
    send_india_telegram(f"<b>AW16 LIVE BOT ONLINE (CAP 0 | PAPER FIRST)</b>\n{ang_msg}\nDays: Mon-Fri | 09:20-10:30 & 13:30-14:30 | 16 Setups | 11 Modes | Cap 0 (UNLIM) | 09:20-10:30 & 13:30-14:30")
    while True:
        try:
            _poll_tg_cmds()
            pa_aw16_live.scan_aw16_live(send_india_telegram)
        except Exception as e: print("India loop err:", e); _alert_err("LOOP", str(e))
        time.sleep(30)
