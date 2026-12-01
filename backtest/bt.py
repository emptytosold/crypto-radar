"""Backtest pe Gate.io Futures USDT, ~30 zile, lumanari 5m (executie) + 1h (MA30).

Strategia A - "OCO in jurul MA30" (ideea ta):
  La inceputul fiecarei ore, MA30 = media ultimelor 30 de inchideri de 1h.
  Daca pretul e in banda MA30 +/- d, se pun 2 ordine stop legate OCO:
    buy-stop la MA30*(1+d), sell-stop la MA30*(1-d). Primul atins deschide pozitia, celalalt se anuleaza.
  Pozitia are stop-loss s% si take-profit t%. Iesire fortata dupa 24h.
  Varianta "cu filtru de trend": doar long daca MA30 urca, doar short daca MA30 scade.
  Ordinele nu atinse se anuleaza la finalul orei.

Strategia B - regula actuala a botului (long, revenire la MA30 pe 1h, stop pe exchange, stop urcat cu MA30,
  iesire la 2 inchideri sub MA30).

Ipoteze prudente: daca in aceeasi lumanare de 5m pot fi atinse si stopul si profitul, se considera stopul.
Costuri: comision taker 0.075% + alunecare pe fiecare parte (doua scenarii).
"""
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from itertools import product

API = "https://api.gateio.ws/api/v4/futures/usdt"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "alerts"))
DAYS = int(os.environ.get("BT_DAYS", "30"))
TOP = int(os.environ.get("BT_TOP", "40"))
FEE = 0.075
SLIPS = [0.1, 0.25]  # % pe fiecare parte


def get(path, params):
    url = f"{API}{path}?{urllib.parse.urlencode(params)}"
    for attempt in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "crypto-radar-bt"}), timeout=30) as r:
                return json.loads(r.read())
        except Exception:
            time.sleep(1 + attempt * 2)
    raise RuntimeError(f"esec {path} {params}")


def candles(contract, interval, step, days):
    end = int(time.time()) // step * step
    start = end - days * 86400
    out, t = {}, start
    while t < end:
        t2 = min(end, t + step * 1900)
        for c in get("/candlesticks", {"contract": contract, "interval": interval, "from": t, "to": t2}):
            out[int(c["t"])] = (float(c["o"]), float(c["h"]), float(c["l"]), float(c["c"]))
        t = t2
    keys = sorted(k for k in out if k + step <= time.time())  # doar inchise
    return [(k, *out[k]) for k in keys]


def universe():
    contracts = {c["name"] for c in get("/contracts", {}) if (c.get("contract_type") or "") == "" and c.get("status") == "trading" and not c.get("in_delisting")}
    tick = [t for t in get("/tickers", {}) if t["contract"] in contracts and not re.match(r"^(USDC|FDUSD|TUSD|DAI|USDP)_", t["contract"])]
    tick.sort(key=lambda t: -float(t.get("volume_24h_quote") or 0))
    top = [t["contract"] for t in tick[:TOP]]
    try:
        import scan
        uni, _ = scan.universe(json.load(open(os.path.join(HERE, "..", "alerts", "config.json"))))
        extra = [c for c in uni if c not in top]
    except Exception as e:
        print("scanner indisponibil:", e)
        extra = []
    return top + extra


# ---------------- strategia A ----------------
def ma30_by_hour(h1):
    """map ora_start -> (MA30 la inceputul orei, MA30 cu 3 ore inainte)."""
    closes = [c[4] for c in h1]
    res = {}
    for i in range(33, len(h1)):
        ma = sum(closes[i - 30:i]) / 30
        ma_prev = sum(closes[i - 33:i - 3]) / 30
        res[h1[i][0]] = (ma, ma_prev)
    return res


def run_oco(m5, mah, d, s, t, trend, slip):
    trades = []
    pos = None
    hour_orders = None
    for ts, o, h, l, c in m5:
        hour = ts - ts % 3600
        if pos:
            side, entry, sl, tp, t0 = pos
            if side == 1:
                hit_sl, hit_tp = l <= sl, h >= tp
            else:
                hit_sl, hit_tp = h >= sl, l <= tp
            exit_px = None
            if hit_sl:
                exit_px = sl
            elif hit_tp:
                exit_px = tp
            elif ts - t0 >= 86400:
                exit_px = c
            if exit_px is not None:
                gross = (exit_px / entry - 1) * 100 * side
                trades.append(gross - 2 * (FEE + slip))
                pos = None
            continue
        if hour_orders is None or hour_orders[0] != hour:
            hour_orders = None
            if hour in mah and ts == hour:  # ordinele se pun la inceputul orei
                ma, ma_prev = mah[hour]
                up, dn = ma * (1 + d / 100), ma * (1 - d / 100)
                if dn < o < up:
                    allow_long = (not trend) or ma > ma_prev
                    allow_short = (not trend) or ma < ma_prev
                    hour_orders = (hour, up if allow_long else None, dn if allow_short else None)
        if not hour_orders:
            continue
        _, up, dn = hour_orders
        long_hit = up is not None and h >= up
        short_hit = dn is not None and l <= dn
        if long_hit and short_hit:
            # ambele in aceeasi lumanare: caz nefavorabil (intrare + stop imediat)
            trades.append(-s - 2 * (FEE + slip))
            hour_orders = None
            continue
        if long_hit:
            pos = (1, up, up * (1 - s / 100), up * (1 + t / 100), ts)
        elif short_hit:
            pos = (-1, dn, dn * (1 + s / 100), dn * (1 - t / 100), ts)
        if pos:
            hour_orders = None
            # verificare in aceeasi lumanare dupa intrare (prudent: doar stopul)
            side, entry, sl, tp, _ = pos
            if (side == 1 and l <= sl) or (side == -1 and h >= sl):
                trades.append(-s - 2 * (FEE + slip))
                pos = None
    return trades


# ---------------- strategia B (regula actuala) ----------------
def run_rule(h1, slip):
    c = [x[4] for x in h1]
    lo = [x[3] for x in h1]
    n = len(c)

    def ma(arr, k, i):
        return sum(arr[i - k + 1:i + 1]) / k

    trades, pos = [], None
    for i in range(64, n):
        m30, m30p3 = ma(c, 30, i), ma(c, 30, i - 3)
        if pos:
            entry, stop = pos
            if lo[i] <= stop:
                trades.append((stop / entry - 1) * 100 - 2 * (FEE + slip))
                pos = None
                continue
            if c[i] < m30 and c[i - 1] < ma(c, 30, i - 1) and c[i - 2] >= ma(c, 30, i - 2):
                trades.append((c[i] / entry - 1) * 100 - 2 * (FEE + slip))
                pos = None
                continue
            pos = (entry, max(stop, m30 * 0.97))
            continue
        m5, m5p = ma(c, 5, i), ma(c, 5, i - 1)
        if (m30 > m30p3 and min(lo[i - 3:i + 1]) <= m30 * 1.03 and c[i] > m30 and c[i - 1] > ma(c, 30, i - 1)
                and c[i] > c[i - 1] and m5 > m5p and c[i] <= m30 * 1.12):
            stop = min(min(lo[i - 3:i + 1]) * 0.99, m30 * 0.97)
            pos = (c[i], stop)  # intrare la inchiderea lumanarii semnal
    return trades


def stats(tr):
    if not tr:
        return {"n": 0, "win": 0, "avg": 0, "sum": 0, "pf": 0}
    w = [x for x in tr if x > 0]
    lsum = -sum(x for x in tr if x <= 0)
    return {"n": len(tr), "win": 100 * len(w) / len(tr), "avg": sum(tr) / len(tr), "sum": sum(tr), "pf": (sum(w) / lsum) if lsum else 99}


def main():
    coins = universe()
    print(f"monede: {len(coins)}: {', '.join(coins)}", flush=True)

    def load(cn):
        try:
            return cn, candles(cn, "5m", 300, DAYS), candles(cn, "1h", 3600, DAYS + 3)
        except Exception as e:
            print("sar", cn, e, flush=True)
            return cn, None, None

    data = {}
    with ThreadPoolExecutor(max_workers=4) as ex:
        for cn, m5, h1 in ex.map(load, coins):
            if m5 and h1 and len(h1) > 100:
                data[cn] = (m5, h1, ma30_by_hour(h1))
    print(f"date încărcate pentru {len(data)} monede", flush=True)

    grid = list(product([0.5, 1, 2], [1, 2, 3], [2, 4, 6], [False, True]))
    rows = []
    for slip in SLIPS:
        for d, s, t, trend in grid:
            allt, per = [], {}
            for cn, (m5, h1, mah) in data.items():
                tr = run_oco(m5, mah, d, s, t, trend, slip)
                allt += tr
                per[cn] = sum(tr)
            st = stats(allt)
            rows.append({"strategie": "OCO MA30", "d": d, "s": s, "t": t, "trend": trend, "slip": slip, **st, "per": per})
        allb, perb = [], {}
        for cn, (m5, h1, mah) in data.items():
            tr = run_rule(h1, slip)
            allb += tr
            perb[cn] = sum(tr)
        rows.append({"strategie": "Regula actuală", "d": "-", "s": "-", "t": "-", "trend": "-", "slip": slip, **stats(allb), "per": perb})

    out = [f"# Backtest Gate.io · {DAYS} zile · {len(data)} monede · {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}", "",
           f"Costuri: comision {FEE}% pe parte + alunecare (0,1% sau 0,25% pe parte). Rezultate în % pe tranzacție (nu în USDT).", ""]
    for slip in SLIPS:
        rs = sorted([r for r in rows if r["slip"] == slip and r["n"] >= 30], key=lambda r: -r["avg"])
        out += [f"## Alunecare {slip}% pe parte", "", "| Strategie | distanță d | stop s | profit t | filtru trend | tranzacții | câștigătoare | medie/tranz. | total | profit factor |", "|---|---|---|---|---|---|---|---|---|---|"]
        rule = [r for r in rows if r["slip"] == slip and r["strategie"] == "Regula actuală"]
        for r in rs[:10] + [x for x in rs[-3:] if x not in rs[:10]] + [x for x in rule if x not in rs]:
            out.append(f"| {r['strategie']} | {r['d']} | {r['s']} | {r['t']} | {'da' if r['trend'] is True else 'nu' if r['trend'] is False else '-'} | {r['n']} | {r['win']:.0f}% | {r['avg']:+.3f}% | {r['sum']:+.1f}% | {r['pf']:.2f} |")
        oco = [r for r in rows if r["slip"] == slip and r["strategie"] == "OCO MA30" and r["n"] >= 30]
        pos = sum(1 for r in oco if r["avg"] > 0)
        out += ["", f"Combinații OCO pe plus: **{pos} din {len(oco)}**.", ""]
        best = rs[0] if rs else None
        if best:
            per = sorted(best["per"].items(), key=lambda kv: -kv[1])
            out += [f"Cea mai bună combinație, pe monede (top 5 / ultimele 5): " + ", ".join(f"{k} {v:+.1f}%" for k, v in per[:5]) + " … " + ", ".join(f"{k} {v:+.1f}%" for k, v in per[-5:]), ""]
    os.makedirs(os.path.join(HERE, "rezultate"), exist_ok=True)
    with open(os.path.join(HERE, "rezultate", "raport.md"), "w") as f:
        f.write("\n".join(out) + "\n")
    print("\n".join(out))


if __name__ == "__main__":
    main()
