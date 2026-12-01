"""Test pe istoric lung (zilnic, spot Gate.io) pentru BTC, ETH, SOL, UNI.

Strategii (fara levier, pozitie 100% sau 0%; la long+short si -100%):
  - Cumperi si tii (referinta)
  - Peste MA(N): long cat inchiderea e peste media pe N zile, altfel USDT. N = 50, 100, 200
  - Donchian N/X: long la inchidere peste maximul ultimelor N zile, iesire sub minimul ultimelor X zile
    (20/10 si 55/20). Varianta long+short: simetric pentru short.
Fara a sti viitorul: pozitia pentru ziua t se decide la inchiderea zilei t-1.
Costuri: 0.075% comision + 0.05% alunecare la fiecare schimbare de pozitie (monede mari, lichide)
         + funding estimat 0.03%/zi pentru long si -0.03%/zi (castig) pentru short pe futures.
Portofoliu: parti egale intre monedele existente in ziua respectiva, reechilibrat zilnic.
"""
import json
import math
import os
import time
import urllib.parse
import urllib.request
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
COINS = os.environ.get("BT_COINS", "BTC,ETH,SOL,UNI").split(",")
COST = 0.125  # % per schimbare de pozitie (o parte)
FUND = 0.03   # %/zi


def get(params):
    url = "https://api.gateio.ws/api/v4/spot/candlesticks?" + urllib.parse.urlencode(params)
    for a in range(5):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "crypto-radar-bt"}), timeout=40) as r:
                return json.loads(r.read())
        except Exception:
            time.sleep(2 * (a + 1))
    raise RuntimeError(f"esec {params}")


def daily(pair):
    start = int(time.mktime((2017, 1, 1, 0, 0, 0, 0, 0, 0)))
    end = int(time.time()) // 86400 * 86400
    out, t = {}, start
    while t < end:
        t2 = min(end, t + 86400 * 990)
        try:
            rows = get({"currency_pair": pair, "interval": "1d", "from": t, "to": t2})
        except Exception:
            rows = []
        for r in rows:
            ts = int(r[0])
            if ts + 86400 <= time.time():
                out[ts] = (float(r[5]), float(r[3]), float(r[4]), float(r[2]))  # o, h, l, c
        t = t2
    return [(k, *out[k]) for k in sorted(out)]


def positions_ma(d, N):
    c = [x[4] for x in d]
    pos, s = [0] * len(d), 0.0
    for i in range(len(d)):
        s += c[i]
        if i >= N:
            s -= c[i - N]
        if i >= N - 1 and i + 1 < len(d):
            pos[i + 1] = 1 if c[i] > s / N else 0
    return pos


def positions_donch(d, N, X, short):
    hi, lo, c = [x[2] for x in d], [x[3] for x in d], [x[4] for x in d]
    pos, cur = [0] * len(d), 0
    for i in range(N, len(d) - 1):
        up, dn = max(hi[i - N:i]), min(lo[i - N:i])
        ex_long, ex_short = min(lo[i - X:i]), max(hi[i - X:i])
        if cur == 1 and c[i] < ex_long:
            cur = 0
        elif cur == -1 and c[i] > ex_short:
            cur = 0
        if cur == 0:
            if c[i] > up:
                cur = 1
            elif short and c[i] < dn:
                cur = -1
        pos[i + 1] = cur
    return pos


def returns(d, pos):
    """randament zilnic (fractie) pentru pozitia data, cu costuri si funding."""
    r = [0.0] * len(d)
    for i in range(1, len(d)):
        ch = d[i][4] / d[i - 1][4] - 1
        p, pp = pos[i], pos[i - 1]
        x = p * ch
        x -= abs(p - pp) * COST / 100
        x -= (FUND / 100) * p  # long plateste, short incaseaza (estimare)
        r[i] = x
    return r


def stats(dates, r):
    if not r:
        return {}
    eq, peak, dd, curve = 1.0, 1.0, 0.0, []
    for x in r:
        eq *= 1 + x
        peak = max(peak, eq)
        dd = max(dd, 1 - eq / peak)
        curve.append(eq)
    years = len(r) / 365
    cagr = eq ** (1 / years) - 1 if years > 0 and eq > 0 else -1
    m = sum(r) / len(r)
    sd = math.sqrt(sum((x - m) ** 2 for x in r) / len(r)) or 1e-9
    by_year = defaultdict(lambda: 1.0)
    for t, x in zip(dates, r):
        by_year[time.gmtime(t).tm_year] *= 1 + x
    return {"mult": eq, "cagr": cagr * 100, "dd": dd * 100, "sharpe": m / sd * math.sqrt(365), "years": {y: (v - 1) * 100 for y, v in by_year.items()}}


def main():
    data = {}
    for coin in COINS:
        d = daily(f"{coin}_USDT")
        if len(d) > 300:
            data[coin] = d
            print(f"{coin}: {len(d)} zile, din {time.strftime('%Y-%m-%d', time.gmtime(d[0][0]))}", flush=True)
    strategies = [("Cumperi și ții", lambda d: [0] + [1] * (len(d) - 1))]
    for N in (50, 100, 200):
        strategies.append((f"Peste MA{N}", lambda d, N=N: positions_ma(d, N)))
    for N, X in ((20, 10), (55, 20)):
        strategies.append((f"Donchian {N}/{X} long", lambda d, N=N, X=X: positions_donch(d, N, X, False)))
        strategies.append((f"Donchian {N}/{X} long+short", lambda d, N=N, X=X: positions_donch(d, N, X, True)))

    lines = [f"# Istoric lung · {', '.join(data)} · zilnic, spot Gate.io · {time.strftime('%Y-%m-%d', time.gmtime())}", "",
             f"Fără levier. Costuri {COST}% la fiecare schimbare de poziție + funding estimat {FUND}%/zi. Decizia pentru ziua t se ia la închiderea zilei t−1.", ""]
    port = {}
    for coin, d in data.items():
        dates = [x[0] for x in d]
        lines += [f"## {coin} ({time.strftime('%Y-%m', time.gmtime(dates[0]))} → azi)", "",
                  "| Strategie | multiplicare | randament anual | scădere max | Sharpe | prima jumătate | a doua jumătate |", "|---|---|---|---|---|---|---|"]
        half = len(d) // 2
        for name, fn in strategies:
            pos = fn(d)
            r = returns(d, pos)
            s = stats(dates, r)
            s1, s2 = stats(dates[:half], r[:half]), stats(dates[half:], r[half:])
            lines.append(f"| {name} | ×{s['mult']:.2f} | {s['cagr']:+.0f}% | {s['dd']:.0f}% | {s['sharpe']:.2f} | {s1['cagr']:+.0f}%/an | {s2['cagr']:+.0f}%/an |")
            for t, x in zip(dates, r):
                port.setdefault(name, defaultdict(list))[t].append(x)
        lines.append("")
    lines += ["## Portofoliu: părți egale între monede", "", "| Strategie | multiplicare | randament anual | scădere max | Sharpe | prima jumătate | a doua jumătate |", "|---|---|---|---|---|---|---|"]
    yrs_rows = []
    for name, _ in strategies:
        days_ = sorted(port[name])
        r = [sum(port[name][t]) / len(port[name][t]) for t in days_]
        s = stats(days_, r)
        h = len(r) // 2
        s1, s2 = stats(days_[:h], r[:h]), stats(days_[h:], r[h:])
        lines.append(f"| {name} | ×{s['mult']:.2f} | {s['cagr']:+.0f}% | {s['dd']:.0f}% | {s['sharpe']:.2f} | {s1['cagr']:+.0f}%/an | {s2['cagr']:+.0f}%/an |")
        yrs_rows.append((name, s["years"]))
    years = sorted({y for _, ys in yrs_rows for y in ys})
    lines += ["", "## Portofoliu pe ani", "", "| Strategie | " + " | ".join(str(y) for y in years) + " |", "|---|" + "---|" * len(years)]
    for name, ys in yrs_rows:
        lines.append(f"| {name} | " + " | ".join(f"{ys.get(y, 0):+.0f}%" for y in years) + " |")
    lines += ["", "Notă: datele spot de la Gate pot începe mai târziu decât listarea reală a monedei. Funding-ul real variază mult (în bull poate fi mai mare)."]
    os.makedirs(os.path.join(HERE, "rezultate"), exist_ok=True)
    with open(os.path.join(HERE, "rezultate", "raport_istoric_lung.md"), "w") as fh:
        fh.write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
