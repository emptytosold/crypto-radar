"""Pivoti clasici: reactioneaza pretul la S1/R1 si se poate tranzactiona spre P?

Pivotii perioadei curente (H4 sau zi) se calculeaza din perioada ANTERIOARA inchisa:
  P = (H+L+C)/3, R1 = 2P - L, S1 = 2P - H, R2 = P + (H - L), S2 = P - (H - L)
Executie pe lumanari de 15m (~100 zile, top 60 dupa volum + EVAA, Gate.io futures).

1) Reactie: dupa prima atingere a lui S1 (sau R1) intr-o perioada, cat de des ajunge pretul la P inainte de S2 (R2)?
   Comparatie cu pivoti "vechi" (din perioada de acum 6 perioade, mutati la pretul de deschidere al perioadei curente):
   aceleasi distante, dar niveluri fara sens. Daca pivotii reali nu sunt mai buni decat cei vechi, nivelul nu conteaza.
2) Strategie: limita long la S1 (tinta P, stop S2), limita short la R1 (tinta P, stop R2); cel mult o tranzactie
   pe perioada pe moneda; pozitia se inchide la sfarsitul perioadei daca nu a atins nici tinta, nici stopul.
   Costuri: limita 0.02%; stop/inchidere fortata 0.075% + 0.25% alunecare (monede mici) sau + 0.05% (BTC/ETH).
   Daca intr-o lumanare de 15m se ating si tinta si stopul, se considera stopul.
Rezultat: % pe tranzactie si suma, pe doua jumatati ale perioadei.
"""
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bt  # noqa: E402
import bt_year as by  # noqa: E402

DAYS = 100
TOPN = 60
MAKER, TAKER = 0.02, 0.075
MAJORS = {"BTC_USDT", "ETH_USDT"}


def load(cn):
    try:
        return cn, bt.candles(cn, "15m", 900, DAYS)
    except Exception:
        return cn, None


def periods(rows, secs):
    g = {}
    for r in rows:
        g.setdefault(r[0] - r[0] % secs, []).append(r)
    need = secs // 900
    return [(k, g[k]) for k in sorted(g) if len(g[k]) == need]


def piv(H, L, C):
    P = (H + L + C) / 3
    return P, 2 * P - L, 2 * P - H, P + (H - L), P - (H - L)  # P, R1, S1, R2, S2


def run(cn, rows, secs, stale):
    per = periods(rows, secs)
    slip = 0.05 if cn in MAJORS else 0.25
    react, trades = [], []
    for k in range(7, len(per)):
        t, cur = per[k]
        src = per[k - 6][1] if stale else per[k - 1][1]
        H, L, C = max(r[2] for r in src), min(r[3] for r in src), src[-1][4]
        P, R1, S1, R2, S2 = piv(H, L, C)
        if stale:  # aceleasi distante, ancorate la deschiderea perioadei curente
            shift = cur[0][1] - P
            P, R1, S1, R2, S2 = P + shift, R1 + shift, S1 + shift, R2 + shift, S2 + shift
        o = cur[0][1]
        if not (S1 < o < R1) or S2 <= 0:
            continue
        # 1) reactie
        for side, lvl, tgt, stp in ((1, S1, P, S2), (-1, R1, P, R2)):
            touched = None
            for j, r in enumerate(cur):
                if touched is None:
                    if (side == 1 and r[3] <= lvl) or (side == -1 and r[2] >= lvl):
                        touched = j
                        if (side == 1 and r[3] <= stp) or (side == -1 and r[2] >= stp):
                            react.append((side, 0, t))
                            break
                    continue
                s_hit = r[3] <= stp if side == 1 else r[2] >= stp
                t_hit = r[2] >= tgt if side == 1 else r[3] <= tgt
                if s_hit:
                    react.append((side, 0, t))
                    break
                if t_hit:
                    react.append((side, 1, t))
                    break
            else:
                if touched is not None:
                    react.append((side, 0.5, t))  # nici una pana la sfarsitul perioadei
        # 2) strategie: primul nivel atins
        for j, r in enumerate(cur):
            lhit, shit = r[3] <= S1, r[2] >= R1
            if not (lhit or shit):
                continue
            if lhit and shit:
                break
            side, entry, tgt, stp = (1, S1, P, S2) if lhit else (-1, R1, P, R2)
            ex, why = None, None
            if (side == 1 and r[3] <= stp) or (side == -1 and r[2] >= stp):
                ex, why = stp, "stop"
            else:
                for r2 in cur[j + 1:]:
                    s_hit = r2[3] <= stp if side == 1 else r2[2] >= stp
                    t_hit = r2[2] >= tgt if side == 1 else r2[3] <= tgt
                    if s_hit:
                        ex, why = stp, "stop"
                        break
                    if t_hit:
                        ex, why = tgt, "tinta"
                        break
                if ex is None:
                    ex, why = cur[-1][4], "timp"
            cost = MAKER + (MAKER if why == "tinta" else TAKER + slip)
            pct = side * (ex / entry - 1) * 100 - cost
            trades.append((t, pct, why, cn in MAJORS))
            break
    return react, trades


def main():
    contracts = {c["name"] for c in by.get("/contracts", {}) if (c.get("contract_type") or "") == "" and c.get("status") == "trading" and not c.get("in_delisting")}
    tick = sorted((t for t in by.get("/tickers", {}) if t["contract"] in contracts), key=lambda t: -float(t.get("volume_24h_quote") or 0))
    coins = list(dict.fromkeys([t["contract"] for t in tick[:TOPN]] + (["EVAA_USDT"] if "EVAA_USDT" in contracts else [])))
    data = {}
    with ThreadPoolExecutor(max_workers=4) as ex:
        for cn, rows in ex.map(load, coins):
            if rows and len(rows) > 2000:
                data[cn] = rows
    ts = [r[0] for rows in data.values() for r in (rows[:1] + rows[-1:])]
    mid = (min(ts) + max(ts)) / 2
    f = lambda t: time.strftime("%Y-%m-%d", time.gmtime(int(t)))
    lines = [f"# Pivoți clasici · {len(data)} monede · 15m · {f(min(ts))} → {f(max(ts))}", "",
             "P=(H+L+C)/3 din perioada anterioară; R1=2P−L, S1=2P−H, R2=P+(H−L), S2=P−(H−L).", ""]
    for label, secs in (("H4", 14400), ("Zi", 86400)):
        res = {}
        for stale in (False, True):
            R, T = [], []
            for cn, rows in data.items():
                r, t = run(cn, rows, secs, stale)
                R += r
                T += t
            res[stale] = (R, T)
        lines += [f"## Pivoți {label}", "", "### 1) După atingerea S1 / R1: ajunge prețul la P înainte de S2 / R2?", "",
                  "| niveluri | atingeri | ajunge la P | atinge S2/R2 | niciuna (expiră) |", "|---|---|---|---|---|"]
        for stale in (False, True):
            R = res[stale][0]
            n = len(R)
            w = sum(1 for x in R if x[1] == 1)
            l_ = sum(1 for x in R if x[1] == 0)
            lines.append(f"| {'pivoți vechi (fără sens)' if stale else 'pivoți reali'} | {n} | {100*w/max(1,n):.0f}% | {100*l_/max(1,n):.0f}% | {100*(n-w-l_)/max(1,n):.0f}% |")
        lines += ["", "### 2) Strategia S1→P / R1→P (stop S2/R2), net după costuri", "",
                  "| niveluri | perioadă | tranzacții | % câștigătoare | medie netă/tranz. | sumă % |", "|---|---|---|---|---|---|"]
        for stale in (False, True):
            T = res[stale][1]
            for half, sel in (("prima jumătate", lambda x: x[0] < mid), ("a doua jumătate", lambda x: x[0] >= mid), ("doar BTC/ETH (tot)", lambda x: x[3])):
                tt = [x for x in T if sel(x)]
                n = len(tt)
                if not n:
                    continue
                lines.append(f"| {'vechi' if stale else 'reali'} | {half} | {n} | {100*sum(1 for x in tt if x[1]>0)/n:.0f}% | {sum(x[1] for x in tt)/n:+.3f}% | {sum(x[1] for x in tt):+.1f}% |")
        lines.append("")
        print("\n".join(lines[-14:]), flush=True)
    lines += ["Dacă pivoții reali nu se descurcă clar mai bine decât cei „vechi”, nivelurile în sine nu au putere de predicție: rezultatul vine doar din distanțe și volatilitate."]
    os.makedirs(os.path.join(HERE, "rezultate"), exist_ok=True)
    with open(os.path.join(HERE, "rezultate", "raport_pivoti.md"), "w") as fh:
        fh.write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
