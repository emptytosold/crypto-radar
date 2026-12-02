"""Trading in range (zona laterala) pe 1h, toate monedele crypto Gate.io, ~400 zile.

Detectare la ora i, folosind DOAR lumanarile [i-L, i-1]:
  - maxim H si minim B ale zonei, latime w = (H-B)/B <= W
  - cel putin 2 atingeri ale fiecarei margini (high >= H - 0.15*(H-B), low <= B + 0.15*(H-B))
  - media pe 30 de ore aproape plata: |MA30[i-1] - MA30[i-L]| <= 0.2*(H-B)
  - volum minim ~3M USDT/zi
Ordine (limita, puse la inceputul orei i, valabile 12 ore sau pana iese pretul din zona):
  - long: cumparare la B + 0.1*(H-B); profit la H - 0.1*(H-B); stop la B - 0.25*(H-B)
  - short (optional): vanzare la H - 0.1*(H-B); profit la B + 0.1*(H-B); stop la H + 0.25*(H-B)
  Iesire fortata dupa 48h. Daca intr-o lumanare se ating si stopul si profitul, se considera stopul.
Costuri: intrare si profit cu ordin limita = 0.02% (maker); stop si iesire fortata = 0.075% + 0.25% alunecare.
Portofoliu: 50 USDT, risc 1% pe tranzactie (dupa distanta pana la stop), levier max 3x, max 3 pozitii.
"""
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import product

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bt_lab as L  # noqa: E402
import bt_year as by  # noqa: E402

MAKER, TAKER, SLIP = 0.02, 0.075, 0.25
L.COST = 0.0  # costurile sunt incluse direct in pretul de iesire


def load(cn):
    try:
        h = by.hourly(cn)
    except Exception:
        return cn, None
    return cn, h if len(h) > 24 * 60 else None


def gen(cn, h, LB, W, both):
    c, hi, lo, q = [x[4] for x in h], [x[2] for x in h], [x[3] for x in h], [x[5] for x in h]
    ma = L.sma(c, 30)
    out, i, n = [], LB + 31, len(h)
    while i < n - 1:
        H, B = max(hi[i - LB:i]), min(lo[i - LB:i])
        rng = H - B
        if B <= 0 or rng <= 0 or rng / B > W / 100 or sum(q[i - 24:i]) < 3e6 or not ma[i - 1] or not ma[i - LB]:
            i += 1
            continue
        top = sum(1 for j in range(i - LB, i) if hi[j] >= H - 0.15 * rng)
        bot = sum(1 for j in range(i - LB, i) if lo[j] <= B + 0.15 * rng)
        if top < 2 or bot < 2 or abs(ma[i - 1] - ma[i - LB]) > 0.2 * rng:
            i += 1
            continue
        buy, sell = B + 0.1 * rng, H - 0.1 * rng
        trade, j = None, i
        while j < min(n, i + 12) and trade is None:
            if j > i and (c[j - 1] > H or c[j - 1] < B):  # a iesit din zona: anulam ordinele
                break
            lhit, shit = lo[j] <= buy, both and hi[j] >= sell
            if lhit and shit:
                break  # lumanare care atinge ambele: ambiguu, sarim
            if lhit:
                trade = (1, buy, sell, B - 0.25 * rng, j)
            elif shit:
                trade = (-1, sell, buy, H + 0.25 * rng, j)
            j += 1
        if trade is None:
            i = j + 1
            continue
        side, entry, tp, sl, k = trade
        ex, why, m = None, None, k
        # in lumanarea de intrare verificam doar stopul (prudent)
        if (side == 1 and lo[k] <= sl) or (side == -1 and hi[k] >= sl):
            ex, why = sl, "stop"
        else:
            m = k + 1
            while m < n:
                if side == 1:
                    s_hit, t_hit = lo[m] <= sl, hi[m] >= tp
                else:
                    s_hit, t_hit = hi[m] >= sl, lo[m] <= tp
                if s_hit:
                    ex, why = (min(sl, h[m][1]) if side == 1 else max(sl, h[m][1])), "stop"
                    break
                if t_hit:
                    ex, why = tp, "profit"
                    break
                if m - k >= 48:
                    ex, why = c[m], "timp"
                    break
                m += 1
            if ex is None:
                ex, why, m = c[-1], "timp", n - 1
        exit_cost = MAKER if why == "profit" else TAKER + SLIP
        # pret de iesire net: include comisionul de intrare (maker) si costul iesirii
        net = ex * (1 - side * exit_cost / 100) - side * entry * MAKER / 100
        out.append({"c": cn, "t_in": h[k][0], "t_out": h[m][0] + 3600, "side": side, "entry": entry, "exit": net, "stop": sl, "why": why})
        i = m + 1
    return out


def main():
    contracts = [c["name"] for c in by.get("/contracts", {}) if (c.get("contract_type") or "") == "" and c.get("status") == "trading" and not c.get("in_delisting")]
    H = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        for cn, h in ex.map(load, contracts):
            if h:
                H[cn] = h
    ts = [r[0] for h in H.values() for r in (h[:1] + h[-1:])]
    t0, t1 = min(ts), max(ts) + 3600
    split = t0 + int((t1 - t0) * L.TRAIN_FRAC)
    f = lambda t: time.strftime("%Y-%m-%d", time.gmtime(t))
    lines = [f"# Trading în range · {len(H)} monede · {f(t0)} → {f(t1)}", "",
             f"Alegere {f(t0)}–{f(split)} · verificare (nevăzută) {f(split)}–{f(t1)} · 50 USDT la început în fiecare perioadă.",
             f"Costuri: limită {MAKER}% (intrare și profit); stop/ieșire forțată {TAKER}% + {SLIP}% alunecare.", "",
             "| Variantă | alegere: sold | tranz. | % câștig. | PF | verificare: sold | tranz. | % câștig. | PF | scădere max (verif.) |", "|---|---|---|---|---|---|---|---|---|---|"]
    rows, exits = [], "-"
    for LB, W, both in product((24, 48), (6, 12), (False, True)):
        tr = [t for cn, h in H.items() for t in gen(cn, h, LB, W, both)]
        a = L.portfolio(tr, t0, split)
        b = L.portfolio(tr, split, t1)
        wr = lambda d: 100 * sum(1 for x in d if x["pnl"] > 0) / max(1, len(d))
        name = f"zonă {LB}h · lățime ≤{W}% · {'long+short' if both else 'doar long'}"
        rows.append((name, a, b))
        lines.append(f"| {name} | {a[0]:.2f} | {len(a[2])} | {wr(a[2]):.0f}% | {L.pf(a[2]):.2f} | {b[0]:.2f} | {len(b[2])} | {wr(b[2]):.0f}% | {L.pf(b[2]):.2f} | {b[1]:.0f}% |")
        print(lines[-1], flush=True)
        if LB == 48 and W == 12 and both:
            ex = {}
            for x in a[2] + b[2]:
                ex[x["why"]] = ex.get(x["why"], 0) + 1
            exits = ", ".join(f"{k} {v}" for k, v in ex.items())
    both_pos = [r[0] for r in rows if r[1][0] > 50 and r[2][0] > 50]
    lines += ["", f"Pe plus în ambele perioade: **{len(both_pos)} din {len(rows)}**" + (": " + "; ".join(both_pos) if both_pos else "."),
              "", f"Ieșiri (zonă 48h, ≤12%, long+short): {exits}"]
    os.makedirs(os.path.join(HERE, "rezultate"), exist_ok=True)
    with open(os.path.join(HERE, "rezultate", "raport_range.md"), "w") as fh:
        fh.write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
