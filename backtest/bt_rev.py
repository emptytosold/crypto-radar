"""Optimizare pentru eticheta 'Revenire' (B), cu verificare pe date nevazute.

Selectia variantei se face DOAR pe perioada de antrenare (primele TRAIN_FRAC din zile);
apoi toate variantele sunt rulate pe perioada de verificare (ultimele zile), cu sold nou de 50 USDT.
Scanner-ul (eticheta B) e calculat fara sa stie viitorul, ca in bt_year.py.

Variante: interval 1h/4h × stop (3%, 6%, 10% sub media) × iesire (MA30 / MA60 / doar stop mobil)
× take-profit partial (nu / jumatate la 2R + stop la pretul de intrare).
"""
import json
import os
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from itertools import product

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bt_year as by  # noqa: E402

TRAIN_FRAC = 0.67
FEE, SLIP = by.FEE, by.SLIP
START_BAL, RISK, MAXLEV, MAXPOS = 50.0, 1.0, 3.0, 3


def sma(c, n):
    out, s = [None] * len(c), 0.0
    for i, v in enumerate(c):
        s += v
        if i >= n:
            s -= c[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def to_4h(h):
    g = defaultdict(list)
    for r in h:
        g[r[0] - r[0] % 14400].append(r)
    out = []
    for k in sorted(g):
        rows = g[k]
        if len(rows) == 4:  # doar blocuri complete
            out.append((k, rows[0][1], max(x[2] for x in rows), min(x[3] for x in rows), rows[-1][4], sum(x[5] for x in rows)))
    return out


def prep(contract):
    try:
        h = by.hourly(contract)
    except Exception:
        return contract, None
    if len(h) < 24 * 60:
        return contract, None
    days = by.daily_from_hourly(h)
    tagsB = {d[0]: ("B" in by.tags_until(days, i)) for i, d in enumerate(days)}
    series = {}
    for tf, rows in (("1h", h), ("4h", to_4h(h))):
        c = [x[4] for x in rows]
        series[tf] = {"r": rows, "ma5": sma(c, 5), "ma30": sma(c, 30), "ma60": sma(c, 60)}
    return contract, {"B": tagsB, "s": series}


def simulate(data, tf, stopm, exitm, tp, t_from, t_to):
    step = 3600 if tf == "1h" else 14400
    events = defaultdict(list)
    for cn, d in data.items():
        for i, row in enumerate(d["s"][tf]["r"]):
            if t_from <= row[0] < t_to:
                events[row[0]].append((cn, i))
    bal, peak, maxdd = START_BAL, START_BAL, 0.0
    pos, trades = {}, []
    for ts in sorted(events):
        for cn, i in events[ts]:
            S = data[cn]["s"][tf]
            r = S["r"]
            t, o, hi, lo, cl, _ = r[i]
            m30, m60, m5 = S["ma30"][i], S["ma60"][i], S["ma5"][i]
            if cn in pos:
                p = pos[cn]
                done = False
                # take-profit partial
                if tp and not p["tp_done"] and hi >= p["tp"]:
                    half = p["coins"] / 2
                    ex = p["tp"] * (1 - SLIP / 100)
                    pnl = half * (ex - p["entry"]) - half * (ex + p["entry"]) * FEE / 100
                    bal += pnl
                    p["pnl"] += pnl
                    p["coins"] -= half
                    p["tp_done"] = True
                    p["stop"] = max(p["stop"], p["entry"])
                exit_px = None
                if lo <= p["stop"]:
                    exit_px = min(p["stop"], o)
                else:
                    ref = S["ma30"] if exitm == "ma30" else S["ma60"] if exitm == "ma60" else None
                    if ref and ref[i] and ref[i - 1] and ref[i - 2] and cl < ref[i] and r[i - 1][4] < ref[i - 1] and r[i - 2][4] >= ref[i - 2]:
                        exit_px = cl
                if exit_px is not None:
                    ex = exit_px * (1 - SLIP / 100)
                    pnl = p["coins"] * (ex - p["entry"]) - p["coins"] * (ex + p["entry"]) * FEE / 100
                    bal += pnl
                    p["pnl"] += pnl
                    trades.append({"c": cn, "pnl": p["pnl"]})
                    del pos[cn]
                    done = True
                if not done:
                    trail = (m60 if exitm == "ma60" else m30)
                    if trail:
                        p["stop"] = max(p["stop"], trail * stopm)
                continue
            if len(pos) >= MAXPOS or i < 64 or not m30 or not m60:
                continue
            day = t - t % 86400
            if not data[cn]["B"].get(day):
                continue
            m30p3, m5p = S["ma30"][i - 3], S["ma5"][i - 1]
            lows = [r[j][3] for j in range(i - 3, i + 1)]
            if (m30p3 and m30 > m30p3 and min(lows) <= m30 * 1.03 and cl > m30 and r[i - 1][4] > S["ma30"][i - 1]
                    and cl > r[i - 1][4] and m5 > m5p and cl <= m30 * 1.12):
                stop = min(min(lows) * 0.99, m30 * stopm)
                entry = cl * (1 + SLIP / 100)
                if stop >= entry or bal <= 1:
                    continue
                coins = min(bal * RISK / 100 / (entry - stop), bal * MAXLEV / entry)
                pos[cn] = {"entry": entry, "stop": stop, "coins": coins, "tp": entry + 2 * (entry - stop), "tp_done": False, "pnl": 0.0}
        peak = max(peak, bal)
        maxdd = max(maxdd, (peak - bal) / peak * 100 if peak else 0)
    return bal, maxdd, trades


def pf(tr):
    g = sum(x["pnl"] for x in tr if x["pnl"] > 0)
    l = -sum(x["pnl"] for x in tr if x["pnl"] <= 0)
    return g / l if l else (99 if g else 0)


def main():
    contracts = [c["name"] for c in by.get("/contracts", {}) if (c.get("contract_type") or "") == "" and c.get("status") == "trading" and not c.get("in_delisting")]
    print(f"contracte: {len(contracts)}", flush=True)
    data = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        for cn, d in ex.map(prep, contracts):
            if d:
                data[cn] = d
    t_all = [r[0] for d in data.values() for r in (d["s"]["1h"]["r"][:1] + d["s"]["1h"]["r"][-1:])]
    t0, t1 = min(t_all), max(t_all)
    split = t0 + int((t1 - t0) * TRAIN_FRAC)
    fmt = lambda t: time.strftime("%Y-%m-%d", time.gmtime(t))
    print(f"monede: {len(data)} · antrenare {fmt(t0)}–{fmt(split)} · verificare {fmt(split)}–{fmt(t1)}", flush=True)

    grid = list(product(["1h", "4h"], [0.97, 0.94, 0.90], ["ma30", "ma60", "trail"], [False, True]))
    res = []
    for tf, sm, em, tp in grid:
        b1, d1, tr1 = simulate(data, tf, sm, em, tp, t0, split)
        b2, d2, tr2 = simulate(data, tf, sm, em, tp, split, t1 + 1)
        res.append({"v": (tf, sm, em, tp), "train": (b1, d1, len(tr1), pf(tr1), tr1), "test": (b2, d2, len(tr2), pf(tr2), tr2)})
        print(f"{tf} stop{int(round((1-sm)*100))}% {em} tp={tp}: antrenare {b1:.2f} ({len(tr1)} tr) · verificare {b2:.2f} ({len(tr2)} tr)", flush=True)

    elig = [x for x in res if x["train"][2] >= 20]
    elig.sort(key=lambda x: -x["train"][0])
    name = lambda v: f"{v[0]} · stop {int(round((1-v[1])*100))}% · ieșire {'MA30' if v[2]=='ma30' else 'MA60' if v[2]=='ma60' else 'doar stop mobil'} · TP {'da' if v[3] else 'nu'}"
    lines = [f"# Optimizare „Revenire” · {len(data)} monede · {time.strftime('%Y-%m-%d', time.gmtime())}", "",
             f"Antrenare: {fmt(t0)} – {fmt(split)} · Verificare (nevăzută): {fmt(split)} – {fmt(t1)}",
             f"Fiecare perioadă pornește de la {START_BAL:.0f} USDT · risc 1% · max 3 poziții · costuri {FEE}% + {SLIP}% pe parte.", "",
             "## Top 8 după antrenare și rezultatul lor pe verificare", "",
             "| Variantă | antrenare: sold | tranz. | PF | verificare: sold | tranz. | PF | scădere max (verif.) |", "|---|---|---|---|---|---|---|---|"]
    for x in elig[:8]:
        a, b = x["train"], x["test"]
        lines.append(f"| {name(x['v'])} | {a[0]:.2f} | {a[2]} | {a[3]:.2f} | {b[0]:.2f} | {b[2]} | {b[3]:.2f} | {b[1]:.0f}% |")
    pos_test = sum(1 for x in res if x["test"][0] > START_BAL)
    pos_train = sum(1 for x in res if x["train"][0] > START_BAL)
    lines += ["", f"Variante pe plus la antrenare: **{pos_train} din {len(res)}** · pe plus la verificare: **{pos_test} din {len(res)}**.", ""]
    if elig:
        best = elig[0]
        per = defaultdict(float)
        for t in best["test"][4]:
            per[t["c"]] += t["pnl"]
        top = sorted(per.items(), key=lambda kv: -kv[1])
        lines += [f"Varianta aleasă (cea mai bună la antrenare): **{name(best['v'])}**",
                  f"Pe verificare: {START_BAL:.0f} → {best['test'][0]:.2f} USDT, {best['test'][2]} tranzacții, PF {best['test'][3]:.2f}, scădere max {best['test'][1]:.0f}%.",
                  "Cele mai bune monede la verificare: " + ", ".join(f"{k} {v:+.2f}" for k, v in top[:5]), ""]
    lines += ["## Toate variantele", "", "| Variantă | antrenare | verificare |", "|---|---|---|"]
    for x in sorted(res, key=lambda x: -x["test"][0]):
        lines.append(f"| {name(x['v'])} | {x['train'][0]:.2f} ({x['train'][2]}) | {x['test'][0]:.2f} ({x['test'][2]}) |")
    os.makedirs(os.path.join(HERE, "rezultate"), exist_ok=True)
    with open(os.path.join(HERE, "rezultate", "raport_revenire.md"), "w") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines[:30]))


if __name__ == "__main__":
    main()
