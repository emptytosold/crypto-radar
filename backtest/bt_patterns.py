"""Tipare de timp si serii.

1) Ora din zi (ora Romaniei, cu ora de vara): randamentul mediu al fiecarei lumanari de 1h, pe toate monedele
   crypto Gate.io, ~400 zile. Pentru fiecare ora: medie, % lumanari rosii, t-stat, separat pe cele doua jumatati.
2) Intervale de 30 min pe ~30 zile (5m), pe top 40 dupa volum + EVAA: 07:00-07:30, 10:00-10:30 etc.
3) Serii pe 4h: dupa k lumanari de aceeasi culoare la rand (k=2,3,4,5), cat de des urmatoarea are aceeasi culoare
   si randamentul mediu al urmatoarei in directia seriei.
Costul unei tranzactii dus-intors pe monede mici: ~0.65% (0.075% comision + 0.25% alunecare pe parte).
"""
import math
import os
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bt  # noqa: E402
import bt_lab as L  # noqa: E402
import bt_year as by  # noqa: E402

RO = ZoneInfo("Europe/Bucharest")
ROUND_TRIP = 0.65


def ro_hm(ts):
    d = datetime.fromtimestamp(ts, timezone.utc).astimezone(RO)
    return d.hour, d.minute


def tstat(xs):
    n = len(xs)
    if n < 3:
        return 0.0
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1)) or 1e-12
    return m / (sd / math.sqrt(n))


def load_h1(cn):
    try:
        return cn, by.hourly(cn)
    except Exception:
        return cn, None


def main():
    contracts = [c["name"] for c in by.get("/contracts", {}) if (c.get("contract_type") or "") == "" and c.get("status") == "trading" and not c.get("in_delisting")]
    H = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        for cn, h in ex.map(load_h1, contracts):
            if h and len(h) > 24 * 60:
                H[cn] = h
    ts = [r[0] for h in H.values() for r in (h[:1] + h[-1:])]
    t0, t1 = min(ts), max(ts)
    mid = (t0 + t1) // 2
    f = lambda t: time.strftime("%Y-%m-%d", time.gmtime(t))
    lines = [f"# Tipare de timp și serii · {len(H)} monede · {f(t0)} → {f(t1)}", "",
             f"Cost dus-întors pe monede mici: ~{ROUND_TRIP}%. Un tipar e folosibil doar dacă mișcarea medie e clar peste asta.", ""]

    # 1) ora din zi
    by_hour = {k: defaultdict(list) for k in ("a", "b")}
    for cn, h in H.items():
        for r in h:
            if r[1] <= 0:
                continue
            ret = (r[4] / r[1] - 1) * 100
            if abs(ret) > 50:  # erori de date
                continue
            by_hour["a" if r[0] < mid else "b"][ro_hm(r[0])[0]].append(ret)
    lines += ["## 1) Fiecare oră a zilei (ora României), toate monedele", "",
              "| Ora | medie (prima jumătate) | % roșii | t | medie (a doua jumătate) | % roșii | t |", "|---|---|---|---|---|---|---|"]
    for hr in range(24):
        a, b = by_hour["a"][hr], by_hour["b"][hr]
        ra = 100 * sum(1 for x in a if x < 0) / max(1, len(a))
        rb = 100 * sum(1 for x in b if x < 0) / max(1, len(b))
        mark = " ⬅" if hr in (7, 10) else ""
        lines.append(f"| {hr:02d}:00{mark} | {sum(a)/max(1,len(a)):+.3f}% | {ra:.0f}% | {tstat(a):+.1f} | {sum(b)/max(1,len(b)):+.3f}% | {rb:.0f}% | {tstat(b):+.1f} |")
    lines += ["", "t peste ~3 (sau sub −3) înseamnă un efect care probabil nu e întâmplător; contează să aibă același semn în ambele jumătăți.", ""]

    # EVAA separat, pe ore
    if "EVAA_USDT" in H:
        ev = defaultdict(list)
        for r in H["EVAA_USDT"]:
            if r[1] > 0:
                ev[ro_hm(r[0])[0]].append((r[4] / r[1] - 1) * 100)
        lines += ["### Doar EVAA (toată perioada)", "", "| Ora | medie | % roșii | lumânări |", "|---|---|---|---|"]
        for hr in range(24):
            x = ev[hr]
            lines.append(f"| {hr:02d}:00 | {sum(x)/max(1,len(x)):+.2f}% | {100*sum(1 for v in x if v<0)/max(1,len(x)):.0f}% | {len(x)} |")
        lines.append("")

    # 2) intervale de 30 min pe ultimele ~30 zile
    vol = sorted(((sum(r[5] for r in h[-72:]), cn) for cn, h in H.items()), reverse=True)
    top = [cn for _, cn in vol[:40]] + (["EVAA_USDT"] if "EVAA_USDT" in H and "EVAA_USDT" not in [c for _, c in vol[:40]] else [])
    slots = defaultdict(list)
    ev30 = defaultdict(list)

    def l5(cn):
        try:
            return cn, bt.candles(cn, "5m", 300, 30)
        except Exception:
            return cn, None

    with ThreadPoolExecutor(max_workers=4) as ex:
        for cn, m5 in ex.map(l5, top):
            if not m5:
                continue
            by_slot = defaultdict(list)
            for r in m5:
                d = datetime.fromtimestamp(r[0], timezone.utc).astimezone(RO)
                key = (d.date(), d.hour, 0 if d.minute < 30 else 30)
                by_slot[key].append(r)
            for (dd, hh, mm), rows in by_slot.items():
                if len(rows) < 6:
                    continue
                ret = (rows[-1][4] / rows[0][1] - 1) * 100
                slots[(hh, mm)].append(ret)
                if cn == "EVAA_USDT":
                    ev30[(hh, mm)].append(ret)
    lines += ["## 2) Intervale de 30 min, ultimele ~30 de zile (top 40 după volum + EVAA)", "",
              "| Interval | medie | % roșii | t | EVAA medie | EVAA % roșii |", "|---|---|---|---|---|---|"]
    for hh in range(24):
        for mm in (0, 30):
            x, e = slots[(hh, mm)], ev30[(hh, mm)]
            mark = " ⬅" if (hh, mm) in ((7, 0), (10, 0)) else ""
            lines.append(f"| {hh:02d}:{mm:02d}–{hh if mm==0 else (hh+1)%24:02d}:{30 if mm==0 else 0:02d}{mark} | {sum(x)/max(1,len(x)):+.3f}% | {100*sum(1 for v in x if v<0)/max(1,len(x)):.0f}% | {tstat(x):+.1f} | {sum(e)/max(1,len(e)):+.2f}% | {100*sum(1 for v in e if v<0)/max(1,len(e)):.0f}% |")
    lines.append("")

    # 3) serii pe 4h
    stats = {k: {"a": [], "b": []} for k in (2, 3, 4, 5)}
    base = {"a": [], "b": []}
    for cn, h in H.items():
        h4 = L.agg(h, 14400)
        col = [1 if r[4] > r[1] else -1 if r[4] < r[1] else 0 for r in h4]
        for i in range(5, len(h4) - 1):
            half = "a" if h4[i][0] < mid else "b"
            nxt = (h4[i + 1][4] / h4[i + 1][1] - 1) * 100 if h4[i + 1][1] > 0 else 0
            if abs(nxt) > 50:
                continue
            base[half].append(1 if col[i + 1] == col[i] and col[i] != 0 else 0)
            for k in (2, 3, 4, 5):
                seg = col[i - k + 1:i + 1]
                if seg and all(c == seg[0] for c in seg) and seg[0] != 0 and (i - k < 0 or col[i - k] != seg[0]):
                    stats[k][half].append((col[i + 1] == seg[0], nxt * seg[0]))
    pb = {k: 100 * sum(v) / max(1, len(v)) for k, v in base.items()}
    lines += ["## 3) Serii pe 4h: după k lumânări de aceeași culoare la rând", "",
              f"Referință: oricare lumânare are aceeași culoare cu precedenta în {pb['a']:.0f}% / {pb['b']:.0f}% din cazuri.", "",
              "| k la rând | cazuri | continuă (prima jum.) | mișcare medie în direcția seriei | continuă (a doua jum.) | mișcare medie |", "|---|---|---|---|---|---|"]
    for k in (2, 3, 4, 5):
        a, b = stats[k]["a"], stats[k]["b"]
        ca = 100 * sum(1 for x in a if x[0]) / max(1, len(a))
        cb = 100 * sum(1 for x in b if x[0]) / max(1, len(b))
        ma = sum(x[1] for x in a) / max(1, len(a))
        mb = sum(x[1] for x in b) / max(1, len(b))
        lines.append(f"| {k} | {len(a)+len(b)} | {ca:.0f}% | {ma:+.3f}% | {cb:.0f}% | {mb:+.3f}% |")
    lines += ["", f"Ca să merite tranzacționat, mișcarea medie ar trebui să fie peste ~{ROUND_TRIP}% (costul dus-întors)."]
    os.makedirs(os.path.join(HERE, "rezultate"), exist_ok=True)
    with open(os.path.join(HERE, "rezultate", "raport_tipare.md"), "w") as fh:
        fh.write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
