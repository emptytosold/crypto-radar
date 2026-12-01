"""Backtest pe ~1 an al strategiei complete, FARA sa stie viitorul.

In fiecare zi D, scanner-ul eticheteaza monedele (A Baza, B Revenire, V Volum, P Parabolic)
folosind DOAR lumanarile zilnice inchise pana la D-1 (construite din lumanari de 1h).
In ziua D, pe monedele etichetate se aplica regula MA30 pe 1h (aceeasi ca botul):
  intrare = revenire la MA30 care se tine; stop = sub minimul recent / MA30*0.97; stopul urca cu MA30;
  iesire = 2 inchideri sub MA30 sau stop atins.
Portofoliu: sold initial 50 USDT, risc 1% pe tranzactie, levier max 3x, max 3 pozitii simultan.
Costuri: comision 0.075% + alunecare 0.25% pe fiecare parte; gap sub stop = executie la deschidere.

Limitari (spuse si in raport): doar contractele care exista azi (cele delistate lipsesc),
lumanari de 1h (ordinea exacta in interiorul orei nu se vede).
"""
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

API = "https://api.gateio.ws/api/v4/futures/usdt"
HERE = os.path.dirname(os.path.abspath(__file__))
DAYS = int(os.environ.get("BT_DAYS", "400"))
FEE, SLIP = 0.075, 0.25
START_BAL, RISK, MAXLEV, MAXPOS = 50.0, 1.0, 3.0, 3


def get(path, params):
    url = f"{API}{path}?{urllib.parse.urlencode(params)}"
    for a in range(5):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "crypto-radar-bt"}), timeout=40) as r:
                return json.loads(r.read())
        except Exception:
            time.sleep(1.5 * (a + 1))
    raise RuntimeError(f"esec {params}")


def hourly(contract):
    end = int(time.time()) // 3600 * 3600
    start = end - DAYS * 86400
    out, t = {}, start
    while t < end:
        t2 = min(end, t + 3600 * 1900)
        for c in get("/candlesticks", {"contract": contract, "interval": "1h", "from": t, "to": t2}):
            out[int(c["t"])] = (float(c["o"]), float(c["h"]), float(c["l"]), float(c["c"]), float(c.get("sum") or 0) or float(c["v"]) * float(c["c"]))
        t = t2
    keys = sorted(k for k in out if k + 3600 <= time.time())
    return [(k, *out[k]) for k in keys]


def daily_from_hourly(h):
    d = defaultdict(list)
    for t, o, hi, lo, c, q in h:
        d[t - t % 86400].append((t, o, hi, lo, c, q))
    days = []
    for day in sorted(d):
        rows = d[day]
        if len(rows) < 20:  # zi incompleta (inceput de listare)
            continue
        days.append((day, rows[0][1], max(r[2] for r in rows), min(r[3] for r in rows), rows[-1][4], sum(r[5] for r in rows)))
    return days


def avg(a, s, e):
    s = max(0, s)
    x = a[s:e]
    return sum(x) / len(x) if x else 0


def tags_until(days, k):
    """Etichete folosind zilele [0..k-1] (inchise inainte de ziua k). Aceleasi reguli ca scanner-ul."""
    c = [x[4] for x in days[:k]]
    h = [x[2] for x in days[:k]]
    lo = [x[3] for x in days[:k]]
    q = [x[5] for x in days[:k]]
    n = len(c)
    if n < 30 or avg(q, n - 3, n) < 3e6:  # volum minim ~3M/zi
        return set()
    P = c[-1]
    m7, m25 = sum(c[-7:]) / 7, sum(c[-25:]) / 25
    t = set()
    if n >= 50:
        s, e = n - 46, n - 4
        bh, bl = max(h[s:e]), min(lo[s:e])
        vb, vr = avg(q, s, e), avg(q, n - 3, n)
        if bl > 0 and bh / bl <= 3 and bh * 1.03 < P <= bh * 2.5 and m7 > m25 and vb and vr >= 2 * vb:
            t.add("A")
    if n >= 45:
        s = n - 25
        pi = max(range(s, n), key=lambda j: h[j])
        pk = h[pi]
        dd = 1 - P / pk
        vo, vn = avg(q, n - 60, n - 30), avg(q, n - 7, n)
        if pi <= n - 4 and pk >= 2 * c[n - 41] and 0.3 <= dd <= 0.65 and P > m25 and P > c[n - 3] and (not vo or vn >= 1.5 * vo):
            t.add("B")
    if n >= 25:
        y = n - 1
        vb = avg(q, n - 21, n - 1)
        if vb and q[y] >= 3 * vb and abs(c[y] / c[y - 1] - 1) * 100 < 15:
            t.add("V")
    if P >= 1.8 * m25 or (n >= 2 and c[-1] / c[-2] >= 1.6):
        t.add("P")
    return t


def prep(contract):
    try:
        h = hourly(contract)
    except Exception as e:
        return contract, None, str(e)
    if len(h) < 24 * 60:
        return contract, None, "istoric scurt"
    days = daily_from_hourly(h)
    day_idx = {d[0]: i for i, d in enumerate(days)}
    tags = {d[0]: tags_until(days, i) for i, d in enumerate(days)}
    c = [x[4] for x in h]
    ma30 = [None] * len(c)
    ma5 = [None] * len(c)
    s30 = s5 = 0.0
    for i, v in enumerate(c):
        s30 += v
        s5 += v
        if i >= 30:
            s30 -= c[i - 30]
        if i >= 5:
            s5 -= c[i - 5]
        if i >= 29:
            ma30[i] = s30 / 30
        if i >= 4:
            ma5[i] = s5 / 5
    return contract, {"h": h, "ma30": ma30, "ma5": ma5, "tags": tags}, None


def simulate(data, allowed_tags, use_scanner=True):
    """Portofoliu pe toate monedele, pas cu pas pe ore."""
    events = defaultdict(list)  # ora -> [(contract, index)]
    for cn, d in data.items():
        for i, row in enumerate(d["h"]):
            events[row[0]].append((cn, i))
    bal, peak, maxdd = START_BAL, START_BAL, 0.0
    pos = {}
    trades = []
    monthly = defaultdict(float)
    for ts in sorted(events):
        for cn, i in events[ts]:
            d = data[cn]
            t, o, hi, lo, cl, q = d["h"][i]
            m30 = d["ma30"][i]
            if cn in pos:
                p = pos[cn]
                exit_px, why = None, None
                if lo <= p["stop"]:
                    exit_px, why = min(p["stop"], o), "stop"
                elif m30 and i >= 2 and d["ma30"][i - 1] and d["ma30"][i - 2] and cl < m30 and d["h"][i - 1][4] < d["ma30"][i - 1] and d["h"][i - 2][4] >= d["ma30"][i - 2]:
                    exit_px, why = cl, "MA30"
                if exit_px is not None:
                    ex = exit_px * (1 - SLIP / 100)
                    pnl = p["coins"] * (ex - p["entry"]) - p["coins"] * (ex + p["entry"]) * FEE / 100
                    bal += pnl
                    trades.append({"c": cn, "pct": (ex / p["entry"] - 1) * 100 - 2 * FEE, "pnl": pnl, "why": why, "t": t, "tags": p["tags"]})
                    monthly[time.strftime("%Y-%m", time.gmtime(t))] += pnl
                    del pos[cn]
                elif m30:
                    p["stop"] = max(p["stop"], m30 * 0.97)
                continue
            if len(pos) >= MAXPOS or i < 64 or not m30:
                continue
            day = t - t % 86400
            tg = d["tags"].get(day, set())
            if use_scanner and not (tg & allowed_tags):
                continue
            if not use_scanner:
                # fara scanner: doar volum minim (aceeasi conditie de 3M/zi)
                if not tg and not d.get("_vol_ok", {}).get(day, True):
                    continue
            c = d["h"]
            m30p3, m5, m5p = d["ma30"][i - 3], d["ma5"][i], d["ma5"][i - 1]
            lows = [c[j][3] for j in range(i - 3, i + 1)]
            if (m30p3 and m30 > m30p3 and min(lows) <= m30 * 1.03 and cl > m30 and c[i - 1][4] > d["ma30"][i - 1]
                    and cl > c[i - 1][4] and m5 > m5p and cl <= m30 * 1.12):
                stop = min(min(lows) * 0.99, m30 * 0.97)
                entry = cl * (1 + SLIP / 100)
                if stop >= entry or bal <= 1:
                    continue
                coins = min(bal * RISK / 100 / (entry - stop), bal * MAXLEV / entry)
                pos[cn] = {"entry": entry, "stop": stop, "coins": coins, "tags": "".join(sorted(tg))}
        eq = bal
        peak = max(peak, eq)
        maxdd = max(maxdd, (peak - eq) / peak * 100 if peak else 0)
    return bal, maxdd, trades, monthly


def summary(name, bal, dd, tr):
    if not tr:
        return f"| {name} | 0 | – | – | – | {bal:.2f} | – |"
    w = [x for x in tr if x["pnl"] > 0]
    gl = -sum(x["pnl"] for x in tr if x["pnl"] <= 0)
    pf = sum(x["pnl"] for x in w) / gl if gl else 99
    return f"| {name} | {len(tr)} | {100*len(w)/len(tr):.0f}% | {sum(x['pct'] for x in tr)/len(tr):+.2f}% | {pf:.2f} | {bal:.2f} ({(bal/START_BAL-1)*100:+.0f}%) | {dd:.0f}% |"


def main():
    contracts = [c["name"] for c in get("/contracts", {}) if (c.get("contract_type") or "") == "" and c.get("status") == "trading"
                 and not c.get("in_delisting") and not re.match(r"^(USDC|FDUSD|TUSD|DAI|USDP)_", c["name"])]
    print(f"contracte crypto: {len(contracts)}", flush=True)
    data, skipped = {}, 0
    with ThreadPoolExecutor(max_workers=6) as ex:
        for k, (cn, d, err) in enumerate(ex.map(prep, contracts)):
            if d:
                data[cn] = d
            else:
                skipped += 1
            if k % 50 == 0:
                print(f"  {k}/{len(contracts)} încărcate", flush=True)
    print(f"monede cu istoric suficient: {len(data)} (sărite {skipped})", flush=True)

    variants = [("Toate etichetele (ca botul)", {"A", "B", "V", "P"}), ("Doar Bază (A)", {"A"}), ("Doar Revenire (B)", {"B"}),
                ("Doar Volum (V)", {"V"}), ("Doar Parabolic (P)", {"P"}), ("Bază + Revenire", {"A", "B"})]
    lines = [f"# Backtest pe ~{DAYS} zile · {len(data)} monede crypto Gate.io · {time.strftime('%Y-%m-%d', time.gmtime())}", "",
             f"Sold inițial {START_BAL:.0f} USDT · risc {RISK:.0f}% pe tranzacție · levier max {MAXLEV:.0f}x · max {MAXPOS} poziții · comision {FEE}% + alunecare {SLIP}% pe parte.",
             "Scanner-ul folosește doar zilele închise înainte de ziua tranzacției (fără să știe viitorul).", "",
             "| Variantă | tranzacții | câștigătoare | medie/tranz. | profit factor | sold final | scădere max |", "|---|---|---|---|---|---|---|"]
    best = None
    for name, tags in variants:
        bal, dd, tr, mon = simulate(data, tags)
        lines.append(summary(name, bal, dd, tr))
        if name.startswith("Toate"):
            best = (tr, mon, bal)
        print(lines[-1], flush=True)
    tr, mon, bal = best
    if tr:
        per = defaultdict(float)
        for x in tr:
            per[x["c"]] += x["pnl"]
        top = sorted(per.items(), key=lambda kv: -kv[1])
        top2 = sum(v for _, v in top[:2])
        lines += ["", "## Varianta botului (toate etichetele)", "",
                  f"Profit/pierdere total: {bal-START_BAL:+.2f} USDT. Din care cele mai bune 2 monede: {top2:+.2f} USDT ({', '.join(k for k, _ in top[:2])}). Fără ele: {bal-START_BAL-top2:+.2f} USDT.", "",
                  "Cele mai bune monede: " + ", ".join(f"{k} {v:+.2f}" for k, v in top[:8]),
                  "", "Cele mai slabe: " + ", ".join(f"{k} {v:+.2f}" for k, v in top[-8:]), "",
                  "Pe luni (USDT): " + " · ".join(f"{m} {v:+.2f}" for m, v in sorted(mon.items())), "",
                  "Ieșiri: " + ", ".join(f"{w} {sum(1 for x in tr if x['why']==w)}" for w in ("stop", "MA30"))]
    lines += ["", "Limitări: lipsesc monedele delistate (rezultatele pot fi puțin mai bune decât realitatea); pe 1h nu se vede ordinea exactă a prețului în interiorul orei."]
    os.makedirs(os.path.join(HERE, "rezultate"), exist_ok=True)
    with open(os.path.join(HERE, "rezultate", "raport_an.md"), "w") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
