"""Laborator: 4 familii de strategii pe toate monedele crypto Gate.io, ~400 zile, cu verificare pe date nevazute.

S1 Donchian (zilnic, long): intrare la inchidere peste maximul ultimelor N zile; stop initial 2×ATR14;
   iesire la inchidere sub minimul ultimelor N/2 zile (sau stop). Optional filtru BTC (BTC peste MA50 zilnic).
S2 Momentum saptamanal (long): in fiecare luni, cumperi in parti egale top K monede dupa randamentul pe 30 de zile;
   optional filtru BTC. Fara stop.
S3 Short pe parabolice rupte (4h): moneda a fost parabolica in ultimele 5 zile (inchidere >= 1.8×MA25 zilnic);
   intrare short la a doua inchidere 4h sub MA30 (4h); stop peste maximul ultimelor 12 lumanari × (1+b);
   iesire la 2 inchideri peste MA30 sau stop.
S4 RSI(2) pe 4h, top 30 dupa volum (long): RSI2 < prag si pret peste MA200 (4h); iesire la inchidere peste MA5; stop 8%.

Fara a sti viitorul: toate filtrele (volum, parabolic, top volum) folosesc doar date inchise inainte de intrare.
Costuri: 0.075% comision + 0.25% alunecare pe parte. Funding-ul NU e inclus (la short-uri poate conta).
Portofoliu S1/S3/S4: 50 USDT, risc 1% pe tranzactie dupa distanta pana la stop, levier max 3x, max 3 pozitii.
"""
import math
import os
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bt_year as by  # noqa: E402

COST = by.FEE + by.SLIP  # % pe parte
TRAIN_FRAC = 0.67
START, RISK, LEV, MAXPOS = 50.0, 1.0, 3.0, 3


def sma(a, n):
    out, s = [None] * len(a), 0.0
    for i, v in enumerate(a):
        s += v
        if i >= n:
            s -= a[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def agg(h, secs):
    g = defaultdict(list)
    for r in h:
        g[r[0] - r[0] % secs].append(r)
    need = secs // 3600
    return [(k, g[k][0][1], max(x[2] for x in g[k]), min(x[3] for x in g[k]), g[k][-1][4], sum(x[5] for x in g[k])) for k in sorted(g) if len(g[k]) >= need * 0.8]


def rsi2(c):
    out = [None] * len(c)
    ag = al = None
    for i in range(1, len(c)):
        ch = c[i] - c[i - 1]
        g, l = max(ch, 0), max(-ch, 0)
        if ag is None:
            ag, al = g, l
        else:
            ag, al = (ag + g) / 2, (al + l) / 2
        out[i] = 100 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def prep(cn):
    try:
        h = by.hourly(cn)
    except Exception:
        return cn, None
    if len(h) < 24 * 60:
        return cn, None
    return cn, {"d": agg(h, 86400), "h4": agg(h, 14400)}


# ---------- generatoare de tranzactii (pe moneda) ----------
def gen_donchian(cn, D, N, btc_ok):
    d = D["d"]
    c, hi, lo, q = [x[4] for x in d], [x[2] for x in d], [x[3] for x in d], [x[5] for x in d]
    tr = [max(hi[i] - lo[i], abs(hi[i] - c[i - 1]), abs(lo[i] - c[i - 1])) if i else hi[i] - lo[i] for i in range(len(d))]
    atr = sma(tr, 14)
    out, i = [], N + 15
    while i < len(d) - 1:
        vol_ok = sum(q[i - 3:i]) / 3 >= 3e6
        if vol_ok and atr[i] and c[i] > max(hi[i - N:i]) and btc_ok(d[i][0]):
            entry, stop = c[i], c[i] - 2 * atr[i]
            j, ex = i + 1, None
            while j < len(d):
                if lo[j] <= stop:
                    ex = min(stop, d[j][1])
                    break
                if c[j] < min(lo[j - N // 2:j]):
                    ex = c[j]
                    break
                j += 1
            if ex is None:
                ex, j = c[-1], len(d) - 1
            out.append({"c": cn, "t_in": d[i][0] + 86400, "t_out": d[j][0] + 86400, "side": 1, "entry": entry, "exit": ex, "stop": stop})
            i = j + 1
        else:
            i += 1
    return out


def gen_short_parab(cn, D, b):
    d, h4 = D["d"], D["h4"]
    dc = [x[4] for x in d]
    m25 = sma(dc, 25)
    parab_days = set()
    for i in range(len(d)):
        if m25[i] and dc[i] >= 1.8 * m25[i] and sum(x[5] for x in d[max(0, i - 2):i + 1]) / 3 >= 3e6:
            for k in range(1, 6):  # disponibil in urmatoarele 5 zile (doar dupa inchiderea zilei)
                parab_days.add(d[i][0] + k * 86400)
    c, hi, lo = [x[4] for x in h4], [x[2] for x in h4], [x[3] for x in h4]
    m30 = sma(c, 30)
    out, i = [], 40
    while i < len(h4) - 1:
        day = h4[i][0] - h4[i][0] % 86400
        if day in parab_days and m30[i] and c[i] < m30[i] and c[i - 1] < m30[i - 1] and c[i - 2] >= m30[i - 2]:
            entry, stop = c[i], max(hi[i - 12:i + 1]) * (1 + b)
            j, ex = i + 1, None
            while j < len(h4):
                if hi[j] >= stop:
                    ex = max(stop, h4[j][1])
                    break
                if m30[j] and c[j] > m30[j] and c[j - 1] > m30[j - 1]:
                    ex = c[j]
                    break
                j += 1
            if ex is None:
                ex, j = c[-1], len(h4) - 1
            out.append({"c": cn, "t_in": h4[i][0] + 14400, "t_out": h4[j][0] + 14400, "side": -1, "entry": entry, "exit": ex, "stop": stop})
            i = j + 1
        else:
            i += 1
    return out


def gen_rsi(cn, D, thr, top_days):
    h4 = D["h4"]
    c, lo = [x[4] for x in h4], [x[3] for x in h4]
    r, m5, m200 = rsi2(c), sma(c, 5), sma(c, 200)
    out, i = [], 201
    while i < len(h4) - 1:
        day = h4[i][0] - h4[i][0] % 86400
        if cn in top_days.get(day, ()) and r[i] is not None and r[i] < thr and m200[i] and c[i] > m200[i]:
            entry, stop = c[i], c[i] * 0.92
            j, ex = i + 1, None
            while j < len(h4):
                if lo[j] <= stop:
                    ex = min(stop, h4[j][1])
                    break
                if c[j] > m5[j]:
                    ex = c[j]
                    break
                j += 1
            if ex is None:
                ex, j = c[-1], len(h4) - 1
            out.append({"c": cn, "t_in": h4[i][0] + 14400, "t_out": h4[j][0] + 14400, "side": 1, "entry": entry, "exit": ex, "stop": stop})
            i = j + 1
        else:
            i += 1
    return out


# ---------- portofoliu ----------
def portfolio(trades, t0, t1):
    trades = sorted([t for t in trades if t0 <= t["t_in"] < t1], key=lambda t: t["t_in"])
    eq, peak, dd = START, START, 0.0
    open_, done = [], []

    def close_until(ts):
        nonlocal eq, peak, dd
        open_.sort(key=lambda o: o["t_out"])
        while open_ and open_[0]["t_out"] <= ts:
            o = open_.pop(0)
            gross = (o["exit"] - o["entry"]) * o["side"] * o["coins"]
            cost = (o["exit"] + o["entry"]) * o["coins"] * COST / 100
            pnl = gross - cost
            eq += pnl
            done.append({**o, "pnl": pnl})
            peak = max(peak, eq)
            dd = max(dd, (peak - eq) / peak * 100 if peak > 0 else 0)

    for t in trades:
        close_until(t["t_in"])
        if len(open_) >= MAXPOS or eq <= 1 or any(o["c"] == t["c"] for o in open_):
            continue
        dist = abs(t["entry"] - t["stop"])
        if dist <= 0:
            continue
        coins = min(eq * RISK / 100 / dist, eq * LEV / t["entry"])
        open_.append({**t, "coins": coins})
    close_until(float("inf"))
    return eq, dd, done


def momentum(data, K, use_btc, btc_ok, t0, t1):
    """Rotatie saptamanala, parti egale, fara levier."""
    closes = {cn: {x[0]: x[4] for x in D["d"]} for cn, D in data.items()}
    vols = {cn: {x[0]: x[5] for x in D["d"]} for cn, D in data.items()}
    mondays = sorted({t for D in data.values() for t in (x[0] for x in D["d"]) if time.gmtime(t).tm_wday == 0 and t0 <= t < t1})
    eq, peak, dd, hold, n_trades = START, START, 0.0, {}, 0
    for k, mon in enumerate(mondays):
        prev = mon - 86400  # ultima zi inchisa
        # evaluare pozitii la inchiderea zilei precedente
        if hold:
            val = 0
            for cn, (coins, px) in hold.items():
                p = closes[cn].get(prev) or px
                val += coins * p
            eq = val
        peak = max(peak, eq)
        dd = max(dd, (peak - eq) / peak * 100 if peak else 0)
        if use_btc and not btc_ok(mon):
            if hold:
                eq -= eq * COST / 100
                hold = {}
            continue
        ranks = []
        for cn in closes:
            a, b0 = closes[cn].get(prev), closes[cn].get(prev - 30 * 86400)
            v = [vols[cn].get(prev - j * 86400, 0) for j in range(3)]
            if a and b0 and sum(v) / 3 >= 3e6:
                ranks.append((a / b0 - 1, cn))
        ranks.sort(reverse=True)
        new = [cn for _, cn in ranks[:K]]
        turnover = len(set(new) ^ set(hold)) / max(1, 2 * K)
        eq -= eq * turnover * 2 * COST / 100
        n_trades += len(set(new) - set(hold))
        hold = {cn: (eq / K / closes[cn][prev], closes[cn][prev]) for cn in new}
    if hold:
        last = mondays[-1] + 6 * 86400 if mondays else t1
        val = 0
        for cn, (coins, px) in hold.items():
            ts = max([t for t in closes[cn] if t <= last], default=None)
            val += coins * (closes[cn][ts] if ts else px)
        eq = val - val * COST / 100
    return eq, dd, n_trades


def pf(done):
    g = sum(x["pnl"] for x in done if x["pnl"] > 0)
    l = -sum(x["pnl"] for x in done if x["pnl"] <= 0)
    return g / l if l else (99 if g else 0)


def main():
    contracts = [c["name"] for c in by.get("/contracts", {}) if (c.get("contract_type") or "") == "" and c.get("status") == "trading" and not c.get("in_delisting")]
    data = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        for cn, D in ex.map(prep, contracts):
            if D:
                data[cn] = D
    print(f"monede: {len(data)}", flush=True)
    btc = data.get("BTC_USDT")
    btc_c = [x[4] for x in btc["d"]] if btc else []
    btc_m50 = sma(btc_c, 50)
    btc_map = {btc["d"][i][0] + 86400: (btc_c[i] > btc_m50[i]) for i in range(len(btc_c)) if btc_m50[i]} if btc else {}
    btc_ok = lambda ts: btc_map.get(ts - ts % 86400, False)

    # top 30 dupa volum, pe zile (din ziua precedenta)
    vol_day = defaultdict(list)
    for cn, D in data.items():
        for x in D["d"]:
            vol_day[x[0] + 86400].append((x[5], cn))
    top30 = {day: {cn for _, cn in sorted(v, reverse=True)[:30]} for day, v in vol_day.items()}

    ts_all = [x[0] for D in data.values() for x in (D["d"][:1] + D["d"][-1:])]
    t0, t1 = min(ts_all), max(ts_all) + 86400
    split = t0 + int((t1 - t0) * TRAIN_FRAC)
    f = lambda t: time.strftime("%Y-%m-%d", time.gmtime(t))

    variants = []
    for N in (20, 55):
        for filt in (False, True):
            tr = [t for cn, D in data.items() for t in gen_donchian(cn, D, N, btc_ok if filt else (lambda ts: True))]
            variants.append((f"Donchian {N} zile{' + filtru BTC' if filt else ''}", "trades", tr))
    for b in (0.02, 0.10):
        tr = [t for cn, D in data.items() for t in gen_short_parab(cn, D, b)]
        variants.append((f"Short parabolice rupte (4h), stop +{int(b*100)}%", "trades", tr))
    for thr in (5, 10):
        tr = [t for cn, D in data.items() for t in gen_rsi(cn, D, thr, top30)]
        variants.append((f"RSI2 < {thr} pe 4h, top 30 volum", "trades", tr))
    for K in (5, 10):
        for filt in (False, True):
            variants.append((f"Momentum săptămânal top {K}{' + filtru BTC' if filt else ''}", "mom", (K, filt)))

    lines = [f"# Laborator strategii · {len(data)} monede · {f(t0)} → {f(t1)}", "",
             f"Alegere: {f(t0)}–{f(split)} · Verificare (nevăzută): {f(split)}–{f(t1)} · fiecare perioadă pornește de la {START:.0f} USDT.",
             f"Costuri {COST:.3f}% pe parte. Funding-ul nu e inclus.", "",
             "| Strategie | alegere: sold | tranz. | PF | scădere max | verificare: sold | tranz. | PF | scădere max |", "|---|---|---|---|---|---|---|---|---|"]
    summary = []
    for name, kind, payload in variants:
        if kind == "trades":
            e1, d1, x1 = portfolio(payload, t0, split)
            e2, d2, x2 = portfolio(payload, split, t1)
            row = (name, e1, len(x1), pf(x1), d1, e2, len(x2), pf(x2), d2)
        else:
            K, filt = payload
            e1, d1, n1 = momentum(data, K, filt, btc_ok, t0, split)
            e2, d2, n2 = momentum(data, K, filt, btc_ok, split, t1)
            row = (name, e1, n1, float("nan"), d1, e2, n2, float("nan"), d2)
        summary.append(row)
        pfs = lambda v: "–" if v != v else f"{v:.2f}"
        lines.append(f"| {row[0]} | {row[1]:.2f} | {row[2]} | {pfs(row[3])} | {row[4]:.0f}% | {row[5]:.2f} | {row[6]} | {pfs(row[7])} | {row[8]:.0f}% |")
        print(lines[-1], flush=True)
    both = [r for r in summary if r[1] > START and r[5] > START]
    lines += ["", f"Pe plus în **ambele** perioade: **{len(both)} din {len(summary)}**" + (": " + "; ".join(r[0] for r in both) if both else "."),
              "", "Atenție: cu 12 variante testate, una sau două pot ieși pe plus din noroc. Contează ce ține în ambele perioade și cu o marjă clară."]
    os.makedirs(os.path.join(HERE, "rezultate"), exist_ok=True)
    with open(os.path.join(HERE, "rezultate", "raport_laborator.md"), "w") as fh:
        fh.write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
