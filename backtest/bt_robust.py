"""Robustete pentru Donchian: daca merge doar pe N=20 exact, e noroc; daca merge pe vecini, e real.

Grila: N (zile pentru maxim) × multiplu ATR pentru stop. Iesire la minimul ultimelor N/2 zile.
Include un cost de funding estimat pentru long: 0.01% la 8h (0.03%/zi) din valoarea pozitiei.
Raporteaza: alegere/verificare pentru fiecare celula, plus perioada intreaga; concentrarea pe monede
pentru N=20/2ATR; rezultat fara cele mai bune 2 monede; sensibilitate la max pozitii (3 vs 5).
"""
import os
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bt_lab as L  # noqa: E402
import bt_year as by  # noqa: E402

FUND_DAY = 0.03  # % pe zi pentru long


def gen(cn, D, N, k_atr):
    d = D["d"]
    c, hi, lo, q = [x[4] for x in d], [x[2] for x in d], [x[3] for x in d], [x[5] for x in d]
    tr = [max(hi[i] - lo[i], abs(hi[i] - c[i - 1]), abs(lo[i] - c[i - 1])) if i else hi[i] - lo[i] for i in range(len(d))]
    atr = L.sma(tr, 14)
    out, i, X = [], N + 15, max(2, N // 2)
    while i < len(d) - 1:
        if sum(q[i - 3:i]) / 3 >= 3e6 and atr[i] and c[i] > max(hi[i - N:i]):
            entry, stop = c[i], c[i] - k_atr * atr[i]
            j, ex = i + 1, None
            while j < len(d):
                if lo[j] <= stop:
                    ex = min(stop, d[j][1])
                    break
                if c[j] < min(lo[j - X:j]):
                    ex = c[j]
                    break
                j += 1
            if ex is None:
                ex, j = c[-1], len(d) - 1
            days = max(1, j - i)
            # funding estimat inglobat in pretul de iesire
            ex_adj = ex - entry * FUND_DAY / 100 * days
            out.append({"c": cn, "t_in": d[i][0] + 86400, "t_out": d[j][0] + 86400, "side": 1, "entry": entry, "exit": ex_adj, "stop": stop})
            i = j + 1
        else:
            i += 1
    return out


def main():
    contracts = [c["name"] for c in by.get("/contracts", {}) if (c.get("contract_type") or "") == "" and c.get("status") == "trading" and not c.get("in_delisting")]
    data = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        for cn, D in ex.map(L.prep, contracts):
            if D:
                data[cn] = D
    ts = [x[0] for D in data.values() for x in (D["d"][:1] + D["d"][-1:])]
    t0, t1 = min(ts), max(ts) + 86400
    split = t0 + int((t1 - t0) * L.TRAIN_FRAC)
    f = lambda t: time.strftime("%Y-%m-%d", time.gmtime(t))
    print(f"monede {len(data)} · alegere {f(t0)}–{f(split)} · verificare {f(split)}–{f(t1)}", flush=True)

    Ns, Ks = (10, 15, 20, 25, 30, 40), (1.5, 2.0, 3.0)
    cells, cache = {}, {}
    for N in Ns:
        for k in Ks:
            tr = [t for cn, D in data.items() for t in gen(cn, D, N, k)]
            cache[(N, k)] = tr
            a = L.portfolio(tr, t0, split)
            b = L.portfolio(tr, split, t1)
            w = L.portfolio(tr, t0, t1)
            cells[(N, k)] = (a, b, w)
            print(f"N={N} k={k}: alegere {a[0]:.2f} · verificare {b[0]:.2f} · tot {w[0]:.2f} ({len(w[2])} tr)", flush=True)

    lines = [f"# Robustețe Donchian · {len(data)} monede · {f(t0)} → {f(t1)}", "",
             f"Costuri {L.COST:.3f}% pe parte + funding estimat {FUND_DAY}%/zi. Sold inițial 50 USDT în fiecare perioadă, risc 1%, max 3 poziții.", "",
             "## Sold final pe perioada de VERIFICARE (nevăzută), pornind de la 50", "", "| N zile \\ stop | " + " | ".join(f"{k}×ATR" for k in Ks) + " |", "|---|" + "---|" * len(Ks)]
    for N in Ns:
        lines.append(f"| {N} | " + " | ".join(f"{cells[(N,k)][1][0]:.2f}" for k in Ks) + " |")
    lines += ["", "## Sold final pe perioada de ALEGERE", "", "| N zile \\ stop | " + " | ".join(f"{k}×ATR" for k in Ks) + " |", "|---|" + "---|" * len(Ks)]
    for N in Ns:
        lines.append(f"| {N} | " + " | ".join(f"{cells[(N,k)][0][0]:.2f}" for k in Ks) + " |")
    lines += ["", "## Toată perioada (~13 luni), sold final · scădere max · profit factor", "", "| N zile \\ stop | " + " | ".join(f"{k}×ATR" for k in Ks) + " |", "|---|" + "---|" * len(Ks)]
    for N in Ns:
        lines.append(f"| {N} | " + " | ".join(f"{cells[(N,k)][2][0]:.0f} · {cells[(N,k)][2][1]:.0f}% · {L.pf(cells[(N,k)][2][2]):.2f}" for k in Ks) + " |")
    both = sum(1 for v in cells.values() if v[0][0] > 50 and v[1][0] > 50)
    lines += ["", f"Celule pe plus în ambele perioade: **{both} din {len(cells)}**.", ""]

    # concentrare pentru N=20, 2ATR
    done = cells[(20, 2.0)][2][2]
    per = defaultdict(float)
    for x in done:
        per[x["c"]] += x["pnl"]
    top = sorted(per.items(), key=lambda kv: -kv[1])
    total = sum(per.values())
    top2 = sum(v for _, v in top[:2])
    wins = [x for x in done if x["pnl"] > 0]
    lines += ["## Donchian 20 / 2×ATR pe toată perioada", "",
              f"{len(done)} tranzacții · {100*len(wins)/max(1,len(done)):.0f}% câștigătoare · profit total {total:+.2f} USDT",
              f"Cele mai bune 2 monede aduc {top2:+.2f} USDT ({', '.join(k for k,_ in top[:2])}); fără ele: {total-top2:+.2f} USDT.",
              "Top monede: " + ", ".join(f"{k} {v:+.2f}" for k, v in top[:8]),
              "Cele mai slabe: " + ", ".join(f"{k} {v:+.2f}" for k, v in top[-5:])]
    hold = [(x["t_out"] - x["t_in"]) / 86400 for x in done]
    if hold:
        lines.append(f"Durată medie a unei poziții: {sum(hold)/len(hold):.1f} zile.")
    # sensibilitate la nr. maxim de pozitii
    old = L.MAXPOS
    L.MAXPOS = 5
    w5 = L.portfolio(cache[(20, 2.0)], t0, t1)
    L.MAXPOS = old
    lines += ["", f"Cu max 5 poziții în loc de 3: sold final {w5[0]:.2f} · scădere max {w5[1]:.0f}% · {len(w5[2])} tranzacții."]
    os.makedirs(os.path.join(HERE, "rezultate"), exist_ok=True)
    with open(os.path.join(HERE, "rezultate", "raport_robustete.md"), "w") as fh:
        fh.write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
