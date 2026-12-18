"""
pa_r23_bt.py — Round 2 (5 modes) + Extra (7 modes) = 12 NEW PA/SMC/Structure modes
Combined with Round 1 (7 modes from pa_mtf_bt) = 19 TOTAL MODES in /full26!
Saves ALL >= ₹10,000 winners (with P&L, R, T, WR%, DD) into full_19_modes_2026_10k.csv on Telegram.
"""
import time
import gc
from collections import deque
import pa_mtf_bt as pmb

R1_MODES = ("SWP", "FVG", "OB", "BOS", "CH", "ORB", "PDL")
R2_MODES = ("IFVG", "CE50", "BRK", "FIB", "CDL")
R3_MODES = ("GAP", "CPR", "EQHL", "NR7", "IB", "MSS", "TWAP")
ALL_19_MODES = R1_MODES + R2_MODES + R3_MODES
ALL_TFS = ("3m", "5m", "15m", "30m", "1H", "1D")
BIAS_KINDS = ("STR", "EMA", "MOM")



def _swings_bool(hs, ls, sp):
    n = len(hs)
    sh = [False] * n
    sl = [False] * n
    if n < 2 * sp + 1:
        return sh, sl
    for i in range(sp, n - sp):
        hi = hs[i]; lo = ls[i]
        ok_h = ok_l = True
        for k in range(i - sp, i + sp + 1):
            if k == i: continue
            if hs[k] >= hi: ok_h = False
            if ls[k] <= lo: ok_l = False
            if not ok_h and not ok_l: break
        if ok_h: sh[i] = True
        if ok_l: sl[i] = True
    return sh, sl

def _day_starts_ends(de):
    """Return list of (day_start, day_end) pairs using day_end array."""
    n = len(de)
    days = []
    i = 0
    while i < n:
        end_i = min(int(de[i]), n - 1)
        if end_i < i: end_i = i
        days.append((i, end_i))
        i = end_i + 1
    return days


def _mins_ist(ts_sec):
    return ((int(ts_sec) + 19800) % 86400) // 60


def build_new_signals(mode, loaded):
    """Build (label, sigs_map) for all 12 new modes using exact mkt layout."""
    items = []
    mkts = [nm for nm, _, _, _ in pmb.MARKETS]

    # ── 1. IFVG: Inverse Fair Value Gap (4 G x 5 W x 2 mode = 40) ──
    if mode == "IFVG":
        gs = (0.0002, 0.0005, 0.0008, 0.0012)
        ws = (3, 5, 8, 12, 20)
        modes = ("C", "T")  # Close confirm vs Touch
        raw = {}
        for nm in mkts:
            m = loaded[nm]
            os_, hs, ls, cs = m[2], m[3], m[4], m[5]
            n = len(cs)
            # Detect FVG zones then track flip (break through)
            fvgs = []
            for i in range(2, n):
                if cs[i] <= 0:
                    continue
                if ls[i] > hs[i - 2]:
                    gap = (ls[i] - hs[i - 2]) / cs[i]
                    fvgs.append((i, 1, hs[i - 2], ls[i], gap))  # Bull FVG -> flips Bear when closed below hs[i-2]
                elif hs[i] < ls[i - 2]:
                    gap = (ls[i - 2] - hs[i]) / cs[i]
                    fvgs.append((i, -1, hs[i], ls[i - 2], gap))  # Bear FVG -> flips Bull when closed above ls[i-2]
            raw[nm] = (fvgs, os_, hs, ls, cs, n)
        for g in gs:
            flips = {}
            for nm in mkts:
                fvgs, os_, hs, ls, cs, n = raw[nm]
                ev = []
                for fi, fdir, lo, hi, gap in fvgs:
                    if gap < g:
                        continue
                    end_s = min(n, fi + 25)
                    for k in range(fi + 1, end_s):
                        if fdir == 1 and cs[k] < lo:
                            ev.append((k, -1, lo, hi))  # Inverted to Bearish
                            break
                        if fdir == -1 and cs[k] > hi:
                            ev.append((k, 1, lo, hi))   # Inverted to Bullish
                            break
                flips[nm] = ev
            for w in ws:
                for md in modes:
                    smap = {}
                    for nm in mkts:
                        _, os_, hs, ls, cs, n = raw[nm]
                        sigs = []
                        for k, idir, lo, hi in flips[nm]:
                            end_r = min(n, k + 1 + w)
                            for j in range(k + 1, end_r):
                                if idir == 1:
                                    if ls[j] <= hi and hs[j] >= lo:
                                        if md == "T" or cs[j] > os_[j]:
                                            sigs.append((j, True, lo))
                                            break
                                else:
                                    if hs[j] >= lo and ls[j] <= hi:
                                        if md == "T" or cs[j] < os_[j]:
                                            sigs.append((j, False, hi))
                                            break
                        sigs.sort()
                        smap[nm] = sigs
                    items.append((f"IFVG G{g*100:.2f} W{w} {md}", smap))

    # ── 2. CE50: FVG 50% Consequent Encroachment (5 G x 5 W x 2 rej = 50) ──
    elif mode == "CE50":
        gs = (0.0002, 0.0004, 0.0006, 0.0010, 0.0015)
        ws = (3, 5, 8, 12, 20)
        rejs = ("R", "A")  # Rejection candle vs Any touch
        raw = {}
        for nm in mkts:
            m = loaded[nm]
            os_, hs, ls, cs = m[2], m[3], m[4], m[5]
            n = len(cs)
            fvgs = []
            for i in range(2, n):
                if cs[i] <= 0:
                    continue
                if ls[i] > hs[i - 2]:
                    gap = (ls[i] - hs[i - 2]) / cs[i]
                    mid = 0.5 * (hs[i - 2] + ls[i])
                    fvgs.append((i, 1, hs[i - 2], mid, gap))
                elif hs[i] < ls[i - 2]:
                    gap = (ls[i - 2] - hs[i]) / cs[i]
                    mid = 0.5 * (hs[i] + ls[i - 2])
                    fvgs.append((i, -1, ls[i - 2], mid, gap))
            raw[nm] = (fvgs, os_, hs, ls, cs, n)
        for g in gs:
            for w in ws:
                for rj in rejs:
                    smap = {}
                    for nm in mkts:
                        fvgs, os_, hs, ls, cs, n = raw[nm]
                        sigs = []
                        for fi, fdir, lv, mid, gap in fvgs:
                            if gap < g:
                                continue
                            end_r = min(n, fi + 1 + w)
                            for j in range(fi + 1, end_r):
                                if fdir == 1:
                                    if ls[j] <= mid and cs[j] >= lv:
                                        if rj == "A" or cs[j] > os_[j]:
                                            sigs.append((j, True, lv))
                                            break
                                else:
                                    if hs[j] >= mid and cs[j] <= lv:
                                        if rj == "A" or cs[j] < os_[j]:
                                            sigs.append((j, False, lv))
                                            break
                        sigs.sort()
                        smap[nm] = sigs
                    items.append((f"CE50 G{g*100:.2f} W{w} {rj}", smap))

    # ── 3. BRK: Breaker / Mitigation Block (4 S x 3 I x 3 W = 36) ──
    elif mode == "BRK":
        spans = (4, 6, 8, 12)
        imps = (0.0005, 0.0010, 0.0015)
        ws = (5, 10, 20)
        for sp in spans:
            base = {}
            for nm in mkts:
                m = loaded[nm]
                os_, hs, ls, cs = m[2], m[3], m[4], m[5]
                n = len(cs)
                sh, sl = _swings_bool(hs, ls, sp)
                brks = []
                last_sh = None
                last_sl = None
                for i in range(sp, n):
                    ci = i - sp
                    if sh[ci]:
                        last_sh = (ci, hs[ci])
                    if sl[ci]:
                        last_sl = (ci, ls[ci])
                    if cs[i] <= 0:
                        continue
                    # Bearish Breaker: price sweeps above last_sh then breaks below last_sl with displacement
                    if last_sl is not None and cs[i] < last_sl[1]:
                        imp = (last_sl[1] - cs[i]) / cs[i]
                        if imp > 0:
                            brks.append((i, -1, last_sl[1], hs[i], imp))
                            last_sl = None
                    # Bullish Breaker: price breaks above last_sh with displacement
                    elif last_sh is not None and cs[i] > last_sh[1]:
                        imp = (cs[i] - last_sh[1]) / cs[i]
                        if imp > 0:
                            brks.append((i, 1, last_sh[1], ls[i], imp))
                            last_sh = None
                base[nm] = (brks, os_, hs, ls, cs, n)
            for im in imps:
                for w in ws:
                    smap = {}
                    for nm in mkts:
                        brks, os_, hs, ls, cs, n = base[nm]
                        sigs = []
                        for bi, bdir, lv, opp, imp in brks:
                            if imp < im:
                                continue
                            end_r = min(n, bi + 1 + w)
                            for j in range(bi + 1, end_r):
                                if bdir == 1:
                                    if ls[j] <= lv and cs[j] > lv and cs[j] > os_[j]:
                                        sigs.append((j, True, min(ls[j], lv)))
                                        break
                                else:
                                    if hs[j] >= lv and cs[j] < lv and cs[j] < os_[j]:
                                        sigs.append((j, False, max(hs[j], lv)))
                                        break
                        sigs.sort()
                        smap[nm] = sigs
                    items.append((f"BRK S{sp} I{im*100:.2f} W{w}", smap))

    # ── 4. FIB: Fibonacci Retracement / OTE (4 S x 3 M x 3 zone = 36) ──
    elif mode == "FIB":
        spans = (5, 8, 12, 20)
        mins = (0.0015, 0.0025, 0.0040)
        zones = (("50", 0.45, 0.55), ("618", 0.58, 0.66), ("OTE", 0.618, 0.786))
        for sp in spans:
            legs = {}
            for nm in mkts:
                m = loaded[nm]
                os_, hs, ls, cs = m[2], m[3], m[4], m[5]
                n = len(cs)
                sh, sl = _swings_bool(hs, ls, sp)
                leg_ev = []
                last_sh = None
                last_sl = None
                for i in range(sp, n):
                    ci = i - sp
                    if sh[ci]:
                        if last_sl is not None and hs[ci] > last_sl[1]:
                            mv = (hs[ci] - last_sl[1]) / last_sl[1]
                            leg_ev.append((i, 1, last_sl[1], hs[ci], mv))
                        last_sh = (ci, hs[ci])
                    if sl[ci]:
                        if last_sh is not None and ls[ci] < last_sh[1]:
                            mv = (last_sh[1] - ls[ci]) / last_sh[1]
                            leg_ev.append((i, -1, last_sh[1], ls[ci], mv))
                        last_sl = (ci, ls[ci])
                legs[nm] = (leg_ev, os_, hs, ls, cs, n)
            for mv_min in mins:
                for zname, rlo, rhi in zones:
                    smap = {}
                    for nm in mkts:
                        leg_ev, os_, hs, ls, cs, n = legs[nm]
                        sigs = []
                        for li, ldir, p0, p1, mv in leg_ev:
                            if mv < mv_min:
                                continue
                            rng = abs(p1 - p0)
                            if ldir == 1:
                                z_hi = p1 - rlo * rng
                                z_lo = p1 - rhi * rng
                            else:
                                z_lo = p1 + rlo * rng
                                z_hi = p1 + rhi * rng
                            end_r = min(n, li + 20)
                            for j in range(li + 1, end_r):
                                if ldir == 1:
                                    if ls[j] <= z_hi and ls[j] >= z_lo and cs[j] > os_[j]:
                                        sigs.append((j, True, z_lo))
                                        break
                                else:
                                    if hs[j] >= z_lo and hs[j] <= z_hi and cs[j] < os_[j]:
                                        sigs.append((j, False, z_hi))
                                        break
                        sigs.sort()
                        smap[nm] = sigs
                    items.append((f"FIB S{sp} M{mv_min*100:.2f} {zname}", smap))

    # ── 5. CDL: Engulfing / Pinbar / Inside Bar (16 x 2 context = 32) ──
    elif mode == "CDL":
        sw_cache = {}
        for nm in mkts:
            m = loaded[nm]
            os_, hs, ls, cs = m[2], m[3], m[4], m[5]
            n = len(cs)
            # Rolling 10-bar hi/lo for swing-context filter
            at_hi = [False] * n
            at_lo = [False] * n
            dq_h, dq_l = deque(), deque()
            for i in range(n):
                while dq_h and dq_h[0] < i - 10: dq_h.popleft()
                while dq_l and dq_l[0] < i - 10: dq_l.popleft()
                if i >= 10:
                    if hs[i] >= hs[dq_h[0]]: at_hi[i] = True
                    if ls[i] <= ls[dq_l[0]]: at_lo[i] = True
                while dq_h and hs[dq_h[-1]] <= hs[i]: dq_h.pop()
                dq_h.append(i)
                while dq_l and ls[dq_l[-1]] >= ls[i]: dq_l.pop()
                dq_l.append(i)
            sw_cache[nm] = (os_, hs, ls, cs, n, at_hi, at_lo)

        for ctx in ("A", "SW"):
            # Engulfing (3 body ratios x 2 contexts)
            for br in (0.4, 0.55, 0.7):
                smap = {}
                for nm in mkts:
                    os_, hs, ls, cs, n, at_hi, at_lo = sw_cache[nm]
                    sigs = []
                    for i in range(1, n):
                        rng = hs[i] - ls[i]
                        if rng <= 0: continue
                        b = abs(cs[i] - os_[i])
                        if b / rng < br: continue
                        if cs[i] > os_[i] and cs[i - 1] < os_[i - 1] and cs[i] >= os_[i - 1] and os_[i] <= cs[i - 1]:
                            if ctx == "A" or at_lo[i] or at_lo[i - 1]:
                                sigs.append((i, True, min(ls[i], ls[i - 1])))
                        elif cs[i] < os_[i] and cs[i - 1] > os_[i - 1] and cs[i] <= os_[i - 1] and os_[i] >= cs[i - 1]:
                            if ctx == "A" or at_hi[i] or at_hi[i - 1]:
                                sigs.append((i, False, max(hs[i], hs[i - 1])))
                    smap[nm] = sigs
                items.append((f"CDL ENG B{br:.2f} {ctx}", smap))
            # Pinbar (3 wick ratios)
            for wr in (0.50, 0.60, 0.70):
                smap = {}
                for nm in mkts:
                    os_, hs, ls, cs, n, at_hi, at_lo = sw_cache[nm]
                    sigs = []
                    for i in range(n):
                        rng = hs[i] - ls[i]
                        if rng <= 0: continue
                        lw = (min(os_[i], cs[i]) - ls[i]) / rng
                        uw = (hs[i] - max(os_[i], cs[i])) / rng
                        if lw >= wr and uw <= 0.25:
                            if ctx == "A" or at_lo[i]:
                                sigs.append((i, True, ls[i]))
                        elif uw >= wr and lw <= 0.25:
                            if ctx == "A" or at_hi[i]:
                                sigs.append((i, False, hs[i]))
                    smap[nm] = sigs
                items.append((f"CDL PIN W{wr:.2f} {ctx}", smap))
            # Inside Bar Breakout (2 modes)
            for im in ("BRK", "MOM"):
                smap = {}
                for nm in mkts:
                    os_, hs, ls, cs, n, at_hi, at_lo = sw_cache[nm]
                    sigs = []
                    for i in range(2, n):
                        if hs[i - 1] < hs[i - 2] and ls[i - 1] > ls[i - 2]:
                            if im == "BRK":
                                if cs[i] > hs[i - 2]: sigs.append((i, True, ls[i - 1]))
                                elif cs[i] < ls[i - 2]: sigs.append((i, False, hs[i - 1]))
                            else:
                                if cs[i] > hs[i - 1] and cs[i] > os_[i]: sigs.append((i, True, ls[i - 1]))
                                elif cs[i] < ls[i - 1] and cs[i] < os_[i]: sigs.append((i, False, hs[i - 1]))
                    smap[nm] = sigs
                items.append((f"CDL INS {im} {ctx}", smap))

    # ── 6. GAP: Opening Gap Fill & Gap-and-Go (4 G x 2 mode x 2 conf = 16) ──
    elif mode == "GAP":
        gs = (0.0015, 0.0030, 0.0050, 0.0075)
        for g in gs:
            for gm in ("FILL", "GO"):
                for cf in ("C", "T"):
                    smap = {}
                    for nm in mkts:
                        m = loaded[nm]
                        os_, hs, ls, cs, de = m[2], m[3], m[4], m[5], m[8]
                        days = _day_starts_ends(de)
                        sigs = []
                        for di in range(1, len(days)):
                            ds, d_e = days[di]
                            _, p_end = days[di - 1]
                            pclose = cs[p_end]
                            if pclose <= 0: continue
                            gp = (os_[ds] - pclose) / pclose
                            if abs(gp) < g: continue
                            for j in range(ds + 1, min(d_e + 1, ds + 18)):
                                if gm == "FILL":
                                    if gp > 0 and (cf == "T" or cs[j] < os_[j]):
                                        sigs.append((j, False, hs[ds]))
                                        break
                                    if gp < 0 and (cf == "T" or cs[j] > os_[j]):
                                        sigs.append((j, True, ls[ds]))
                                        break
                                else:
                                    if gp > 0 and cs[j] > hs[ds] and (cf == "T" or cs[j] > os_[j]):
                                        sigs.append((j, True, ls[ds]))
                                        break
                                    if gp < 0 and cs[j] < ls[ds] and (cf == "T" or cs[j] < os_[j]):
                                        sigs.append((j, False, hs[ds]))
                                        break
                        smap[nm] = sigs
                    items.append((f"GAP {gm} G{g*100:.2f} {cf}", smap))

    # ── 7. CPR: Central Pivot Range & R1/S1 (2 lvl x 2 mode x 3 buf = 12) ──
    elif mode == "CPR":
        for lv_m in ("TCBC", "R1S1"):
            for md in ("BRK", "REJ"):
                for bf in (0.0, 0.0002, 0.0005):
                    smap = {}
                    for nm in mkts:
                        m = loaded[nm]
                        os_, hs, ls, cs, de = m[2], m[3], m[4], m[5], m[8]
                        days = _day_starts_ends(de)
                        sigs = []
                        for di in range(1, len(days)):
                            ds, d_e = days[di]
                            ps, pe = days[di - 1]
                            ph = max(hs[ps:pe + 1])
                            pl = min(ls[ps:pe + 1])
                            pc = cs[pe]
                            piv = (ph + pl + pc) / 3.0
                            bc = (ph + pl) / 2.0
                            tc = 2.0 * piv - bc
                            if tc < bc:
                                tc, bc = bc, tc
                            if lv_m == "TCBC":
                                up, dn = tc * (1.0 + bf), bc * (1.0 - bf)
                            else:
                                r1 = 2.0 * piv - pl
                                s1 = 2.0 * piv - ph
                                up, dn = r1 * (1.0 + bf), s1 * (1.0 - bf)
                            for j in range(ds + 1, d_e + 1):
                                if md == "BRK":
                                    if cs[j - 1] <= up and cs[j] > up:
                                        sigs.append((j, True, ls[j]))
                                    elif cs[j - 1] >= dn and cs[j] < dn:
                                        sigs.append((j, False, hs[j]))
                                else:
                                    if ls[j] <= dn and cs[j] > dn and cs[j] > os_[j]:
                                        sigs.append((j, True, ls[j]))
                                    elif hs[j] >= up and cs[j] < up and cs[j] < os_[j]:
                                        sigs.append((j, False, hs[j]))
                        smap[nm] = sigs
                    items.append((f"CPR {lv_m} {md} B{bf*100:.2f}", smap))

    # ── 8. EQHL: Equal Highs / Equal Lows Sweep (3 N x 3 tol x 2 rej = 18) ──
    elif mode == "EQHL":
        for lb in (10, 20, 35):
            for tol in (0.0003, 0.0006, 0.0010):
                for rj in ("A", "C"):
                    smap = {}
                    for nm in mkts:
                        m = loaded[nm]
                        os_, hs, ls, cs = m[2], m[3], m[4], m[5]
                        n = len(cs)
                        sigs = []
                        for i in range(lb + 2, n):
                            wh = hs[i - lb:i - 1]
                            wl = ls[i - lb:i - 1]
                            mh = max(wh)
                            ml = min(wl)
                            if mh > 0:
                                cnt_h = sum(1 for x in wh if abs(x - mh) / mh <= tol)
                                if cnt_h >= 2 and hs[i] > mh and cs[i] < mh:
                                    if rj == "A" or cs[i] < os_[i]:
                                        sigs.append((i, False, hs[i]))
                            if ml > 0:
                                cnt_l = sum(1 for x in wl if abs(x - ml) / ml <= tol)
                                if cnt_l >= 2 and ls[i] < ml and cs[i] > ml:
                                    if rj == "A" or cs[i] > os_[i]:
                                        sigs.append((i, True, ls[i]))
                        smap[nm] = sigs
                    items.append((f"EQHL N{lb} T{tol*100:.2f} {rj}", smap))

    # ── 9. NR7: Volatility Compression Breakout (3 type x 2 mode = 6) ──
    elif mode == "NR7":
        for nr_n in (4, 7, 10):
            for md in ("BRK", "ID"):
                smap = {}
                for nm in mkts:
                    m = loaded[nm]
                    os_, hs, ls, cs, de = m[2], m[3], m[4], m[5], m[8]
                    n = len(cs)
                    sigs = []
                    if md == "BRK":
                        rngs = [hs[i] - ls[i] for i in range(n)]
                        for i in range(nr_n, n):
                            if rngs[i - 1] <= min(rngs[i - nr_n:i]):
                                if cs[i] > hs[i - 1]: sigs.append((i, True, ls[i - 1]))
                                elif cs[i] < ls[i - 1]: sigs.append((i, False, hs[i - 1]))
                    else:
                        days = _day_starts_ends(de)
                        dr = [max(hs[a:b+1]) - min(ls[a:b+1]) for a, b in days]
                        for di in range(nr_n, len(days)):
                            if dr[di - 1] <= min(dr[di - nr_n:di]):
                                pa, pb = days[di - 1]
                                ph, pl = max(hs[pa:pb+1]), min(ls[pa:pb+1])
                                da, db = days[di]
                                for j in range(da, db + 1):
                                    if cs[j] > ph:
                                        sigs.append((j, True, ls[j]))
                                        break
                                    if cs[j] < pl:
                                        sigs.append((j, False, hs[j]))
                                        break
                    smap[nm] = sigs
                items.append((f"NR{nr_n} {md}", smap))

    # ── 10. IB: Morning / Initial Balance High/Low (3 mins x 2 mode x 2 rej = 12) ──
    elif mode == "IB":
        for ib_end_min in (615, 660, 810):  # 10:15, 11:00, 13:30 IST
            tag = f"{ib_end_min//60:02d}{ib_end_min%60:02d}"
            for md in ("BRK", "SWP"):
                for rj in ("A", "C"):
                    smap = {}
                    for nm in mkts:
                        m = loaded[nm]
                        os_, hs, ls, cs, de, tso = m[2], m[3], m[4], m[5], m[8], m[12]
                        days = _day_starts_ends(de)
                        sigs = []
                        for ds, d_e in days:
                            ib_h = -1.0
                            ib_l = 1e18
                            started = False
                            for j in range(ds, d_e + 1):
                                mm = _mins_ist(tso[j])
                                if mm < ib_end_min:
                                    if hs[j] > ib_h: ib_h = hs[j]
                                    if ls[j] < ib_l: ib_l = ls[j]
                                    started = True
                                elif started:
                                    if md == "BRK":
                                        if cs[j] > ib_h and (rj == "A" or cs[j] > os_[j]):
                                            sigs.append((j, True, ls[j]))
                                        elif cs[j] < ib_l and (rj == "A" or cs[j] < os_[j]):
                                            sigs.append((j, False, hs[j]))
                                    else:
                                        if ls[j] < ib_l and cs[j] > ib_l and (rj == "A" or cs[j] > os_[j]):
                                            sigs.append((j, True, ls[j]))
                                        elif hs[j] > ib_h and cs[j] < ib_h and (rj == "A" or cs[j] < os_[j]):
                                            sigs.append((j, False, hs[j]))
                        smap[nm] = sigs
                    items.append((f"IB {tag} {md} {rj}", smap))

    # ── 11. MSS: A+ Trifecta Sweep + CHoCH + FVG (3 S x 3 G x 2 W = 18) ──
    elif mode == "MSS":
        for sp in (5, 8, 12):
            for g in (0.0002, 0.0005, 0.0008):
                for w in (3, 6):
                    smap = {}
                    for nm in mkts:
                        m = loaded[nm]
                        os_, hs, ls, cs = m[2], m[3], m[4], m[5]
                        n = len(cs)
                        sh, sl = _swings_bool(hs, ls, sp)
                        last_sh = last_sl = None
                        sigs = []
                        for i in range(max(sp, 2), n):
                            ci = i - sp
                            if sh[ci]: last_sh = hs[ci]
                            if sl[ci]: last_sl = ls[ci]
                            if cs[i] <= 0: continue
                            if last_sh is not None and cs[i] > last_sh and ls[i] > hs[i - 2]:
                                gap = (ls[i] - hs[i - 2]) / cs[i]
                                if gap >= g:
                                    lo_sw = min(ls[max(0, i - w):i + 1])
                                    if last_sl is not None and lo_sw < last_sl:
                                        sigs.append((i, True, lo_sw))
                            elif last_sl is not None and cs[i] < last_sl and hs[i] < ls[i - 2]:
                                gap = (ls[i - 2] - hs[i]) / cs[i]
                                if gap >= g:
                                    hi_sw = max(hs[max(0, i - w):i + 1])
                                    if last_sh is not None and hi_sw > last_sh:
                                        sigs.append((i, False, hi_sw))
                        smap[nm] = sigs
                    items.append((f"MSS S{sp} G{g*100:.2f} W{w}", smap))

    # ── 12. TWAP: Pure Price Intraday Mean (2 band x 2 mode = 4) ──
    elif mode == "TWAP":
        for bd in (0.0, 0.0010):
            for md in ("BRK", "REJ"):
                smap = {}
                for nm in mkts:
                    m = loaded[nm]
                    os_, hs, ls, cs, de = m[2], m[3], m[4], m[5], m[8]
                    days = _day_starts_ends(de)
                    sigs = []
                    for ds, d_e in days:
                        s_tp = 0.0
                        cnt = 0
                        prev_tw = None
                        for j in range(ds, d_e + 1):
                            tp = (hs[j] + ls[j] + cs[j]) / 3.0
                            s_tp += tp
                            cnt += 1
                            tw = s_tp / cnt
                            if prev_tw is not None and cnt >= 4:
                                up = tw * (1.0 + bd)
                                dn = tw * (1.0 - bd)
                                if md == "BRK":
                                    if cs[j - 1] <= up and cs[j] > up:
                                        sigs.append((j, True, ls[j]))
                                    elif cs[j - 1] >= dn and cs[j] < dn:
                                        sigs.append((j, False, hs[j]))
                                else:
                                    if ls[j] <= dn and cs[j] > dn and cs[j] > os_[j]:
                                        sigs.append((j, True, ls[j]))
                                    elif hs[j] >= up and cs[j] < up and cs[j] < os_[j]:
                                        sigs.append((j, False, hs[j]))
                            prev_tw = tw
                    smap[nm] = sigs
                items.append((f"TWAP {md} B{bd*100:.2f}", smap))

    return items


def _eval_fast_wr(sigs_map, loaded, winners, htf_tag="NONE", aligned_bias=None, label="", rnd="R1"):
    """Evaluate all 30 SL/RR combos for one (setup, htf_bias) and append >= MIN_PROFIT winners with WR%."""
    sl_n = len(pmb.SL_MODES)
    rr_n = len(pmb.RRS)
    for sl_i in range(sl_n):
        tot = [0.0] * rr_n
        rs_sum = [0.0] * rr_n
        wins = [0] * rr_n
        eq = [0.0] * rr_n
        pk = [0.0] * rr_n
        dd = [0.0] * rr_n
        dd_all = [0.0] * rr_n
        tr_cnt = 0
        for nm, _, _, _ in pmb.MARKETS:
            raw_sigs = sigs_map.get(nm)
            if not raw_sigs:
                continue
            mkt = loaded[nm]
            day_end = mkt[8]
            bias_arr = aligned_bias[nm] if aligned_bias is not None else None
            busy = -1
            for ri in range(rr_n):
                eq[ri] = pk[ri] = dd[ri] = 0.0
            for entry_i, is_l, lv_p in raw_sigs:
                if entry_i <= busy:
                    continue
                if bias_arr is not None:
                    b = bias_arr[entry_i]
                    if is_l and b != 1: continue
                    if (not is_l) and b != -1: continue
                sim = pmb._get_sim(mkt, is_l, entry_i, lv_p, sl_i)
                if sim is None:
                    continue
                busy = day_end[entry_i]
                tr_cnt += 1
                rs, ps = sim
                for ri in range(rr_n):
                    p = ps[ri]
                    if p > 0:
                        wins[ri] += 1
                    tot[ri] += p
                    rs_sum[ri] += rs[ri]
                    e = eq[ri] + p
                    eq[ri] = e
                    if e > pk[ri]: pk[ri] = e
                    elif pk[ri] - e > dd[ri]: dd[ri] = pk[ri] - e
            for ri in range(rr_n):
                dd_all[ri] += dd[ri]
        if tr_cnt == 0:
            continue
        slm = pmb.SL_MODES[sl_i]
        for ri in range(rr_n):
            if tot[ri] >= pmb.MIN_PROFIT:
                wr = 100.0 * wins[ri] / tr_cnt
                winners.append((tot[ri], rs_sum[ri], tr_cnt, wr, dd_all[ri], rnd, label, htf_tag, slm, pmb.RRS[ri]))


def run_full_2026(page=0, prog=None):
    """Run ALL 19 modes (R1 7 + R2 5 + R3 7) x 6 native TFs x HTF biases x 30 SL/RR on 2026!"""
    t0 = time.time()
    page = max(0, int(page))
    pmb._TF_CACHE.clear()
    pmb._TF_ORDER_USED.clear()
    tf_data, tf_bias, audits = {}, {}, []
    for idx_tf, tf in enumerate(("1D", "1H", "30m", "15m", "5m", "3m")):
        if prog:
            prog(f"FULL 19-MODE 2026: Loading {tf} ({idx_tf+1}/6)\n{pmb._bar(int(100 * idx_tf / 6))}")
        ld, aud = pmb._fetch_tf(2026, tf, prog=None)
        tf_data[tf] = ld
        tf_bias[tf] = pmb._compute_htf_bias(ld)
        n_ok = "MISS:0" if all("MISS:0" in a for a in aud) else "MISS!"
        n_d = aud[0].split(":")[1].split("|")[0].strip() if aud else "?"
        audits.append(f"{tf}:{n_d}({n_ok})")
        pmb._log(f"FULL26 fetched {tf}: {audits[-1]}")

    winners = []
    total_combos = 0
    total_steps = len(ALL_TFS) * len(ALL_19_MODES)
    step = 0
    for ltf in ALL_TFS:
        ld = tf_data[ltf]
        ltf_idx = ALL_TFS.index(ltf)
        htf_list = list(ALL_TFS[ltf_idx + 1:])
        # Precompute aligned biases for this LTF
        aligned_list = [("NONE", None)]
        for htf in htf_list:
            hb = tf_bias[htf]
            for bt in BIAS_KINDS:
                al = {nm: pmb._align_htf(ld[nm][12], hb[nm][0], hb[nm][1][bt]) for nm, _, _, _ in pmb.MARKETS}
                aligned_list.append((f"{htf}:{bt}", al))
        for mode in ALL_19_MODES:
            step += 1
            if prog and (step % 3 == 0 or step == 1 or step == total_steps):
                prog(f"FULL 19-MODE 2026: [{ltf}] {mode} ({step}/{total_steps})\nWinners: {len(winners)}\n{pmb._bar(int(100 * step / total_steps))}")
            if mode in R1_MODES:
                rnd = "R1"
                sig_items = pmb._build_signals(mode, ld)
            else:
                rnd = "R2" if mode in R2_MODES else "R3"
                sig_items = build_new_signals(mode, ld)
            for base_lbl, smap in sig_items:
                flbl = f"[{ltf}] {base_lbl}"
                for htag, al in aligned_list:
                    _eval_fast_wr(smap, ld, winners, htf_tag=htag, aligned_bias=al, label=flbl, rnd=rnd)
                    total_combos += len(pmb.SL_MODES) * len(pmb.RRS)
            for nm, _, _, _ in pmb.MARKETS:
                ld[nm][14].clear()
        del aligned_list
        gc.collect()

    winners.sort(key=lambda x: x[0], reverse=True)
    dt = time.time() - t0
    pmb._log(f"FULL26 DONE: {total_combos} combos | {len(winners)} winners >= ₹10k in {dt:.1f}s")

    # Save CSV locally + send straight to Telegram
    csv_name = "full_19_modes_2026_10k.csv"
    header = ["rank", "profit_2026", "R_2026", "trades_2026", "wr_2026", "dd_2026", "round", "setup", "check_htf", "sl_mode", "rr"]
    rows = [[i, f"{x[0]:.0f}", f"{x[1]:.1f}", x[2], f"{x[3]:.1f}%", f"{x[4]:.0f}", x[5], x[6], x[7], x[8], f"1:{x[9]}"] for i, x in enumerate(winners, 1)]
    pmb._send_tg_csv(
        csv_name,
        header,
        rows,
        caption=f"FULL 19-MODE 2026: {len(winners)} setups >= ₹10,000 | {total_combos:,} combos | {dt:.0f}s",
    )

    lines = [
        f"<b>2026 FULL 19-MODE COMPLETE!</b>",
        f"Tested: <b>{total_combos:,}</b> combos | &gt;=₹10k: <b>{len(winners)}</b> | {dt:.1f}s",
        " ".join(audits),
        f"CSV sent: <code>{csv_name}</code>",
        "",
    ]
    for i, x in enumerate(winners[:25], 1):
        p, r, tr, wr, dd, rnd, lbl, ht, slm, rr = x
        c_tag = f" C:{ht}" if ht != "NONE" else ""
        lines.append(f"{i}. [{rnd}] {lbl}{c_tag} | {slm} 1:{rr} | T:{tr} WR:{wr:.0f}% | <b>₹{p:+,.0f}</b> DD:₹{dd:,.0f}")
    return "\n".join(lines), []