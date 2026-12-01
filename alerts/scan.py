"""Scanner pe Gate.io Futures USDT: aceleasi reguli zilnice ca tab-ul Scanner din Radar.

Etichete: A = Baza (iesire din baza), B = Revenire, V = Volum neobisnuit, P = Parabolic.
universe() intoarce monedele care au cel putin o eticheta dorita, plus watchlist-ul.
"""
import re
from concurrent.futures import ThreadPoolExecutor

import check

SKIP = re.compile(r"^(USDC|FDUSD|TUSD|BUSD|DAI|USDP|EUR|GBP)_")


def sma_last(values, n):
    return sum(values[-n:]) / n if len(values) >= n else None


def avg(a, s, e):
    s = max(0, s)
    x = a[s:e]
    return sum(x) / len(x) if x else 0


def daily_setups(contract, ch24=None):
    raw = check.get("/candlesticks", {"contract": contract, "interval": "1d", "limit": 120})
    raw.sort(key=lambda c: int(c["t"]))
    c = [float(x["c"]) for x in raw]
    h = [float(x["h"]) for x in raw]
    lo = [float(x["l"]) for x in raw]
    q = [float(x.get("sum") or 0) or float(x["v"]) * float(x["c"]) for x in raw]
    n = len(c)
    tags, why = [], []
    if n < 30:
        return tags, "istoric sub 30 de zile"
    P = c[-1]
    m7, m25 = sma_last(c, 7), sma_last(c, 25)
    if n >= 50:
        s, e = n - 46, n - 4
        bh, bl = max(h[s:e]), min(lo[s:e])
        vb, vr = avg(q, s, e), avg(q, n - 3, n)
        if bl > 0 and bh / bl <= 3 and bh * 1.03 < P <= bh * 2.5 and m7 > m25 and vb and vr >= 2 * vb:
            tags.append("A")
            why.append(f"ieșire din bază {check.fmt(bl)}–{check.fmt(bh)}")
    if n >= 45:
        s = n - 25
        pi = max(range(s, n), key=lambda j: h[j])
        pk = h[pi]
        dd = 1 - P / pk
        vo, vn = avg(q, n - 60, n - 30), avg(q, n - 7, n)
        if pi <= n - 4 and pk >= 2 * c[n - 41] and 0.3 <= dd <= 0.65 and m25 and P > m25 and P > c[n - 3] and (not vo or vn >= 1.5 * vo):
            tags.append("B")
            why.append(f"revenire după corecție de {dd*100:.0f}%")
    if n >= 25:
        y = n - 2
        vb = avg(q, n - 22, n - 2)
        if vb and q[y] >= 3 * vb and abs(c[y] / c[y - 1] - 1) * 100 < 15:
            tags.append("V")
            why.append(f"volum {q[y]/vb:.1f}× media")
    if (m25 and P >= 1.8 * m25) or (ch24 is not None and ch24 >= 60):
        tags.append("P")
        why.append("parabolic")
    return tags, ", ".join(why)


def all_tickers():
    out = {}
    for t in check.get("/tickers", {}):
        try:
            out[t["contract"]] = {
                "last": float(t["last"]),
                "ch": float(t.get("change_percentage") or 0),
                "qv": float(t.get("volume_24h_quote") or t.get("volume_24h_settle") or 0),
            }
        except (KeyError, ValueError, TypeError):
            continue
    return out


def crypto_contracts():
    """Doar contracte crypto active: Gate marcheaza actiunile cu contract_type='stocks'."""
    ok = set()
    for c in check.get("/contracts", {}):
        if (c.get("contract_type") or "") == "" and c.get("status", "trading") == "trading" and not c.get("in_delisting"):
            ok.add(c["name"])
    return ok


def universe(cfg, tickers=None):
    """cfg: {'scanner_tags': [...], 'min_quote_volume': x, 'top_by_volume': n, 'top_by_change': n, 'watchlist': [...]}"""
    tickers = tickers or all_tickers()
    try:
        crypto = crypto_contracts()
    except Exception:
        crypto = None  # daca lista nu vine, nu blocam scanarea
    pool = {k: v for k, v in tickers.items() if k.endswith("_USDT") and not SKIP.match(k) and v["qv"] >= cfg.get("min_quote_volume", 3e6) and (crypto is None or k in crypto)}
    by_vol = sorted(pool, key=lambda k: -pool[k]["qv"])[: cfg.get("top_by_volume", 60)]
    by_ch = sorted(pool, key=lambda k: -pool[k]["ch"])[: cfg.get("top_by_change", 30)]
    watch = [w for w in cfg.get("watchlist", []) if w in tickers]
    cands = list(dict.fromkeys(by_vol + by_ch + watch))
    wanted = set(cfg.get("scanner_tags", ["A", "B", "V", "P"]))

    def work(k):
        try:
            tags, why = daily_setups(k, tickers.get(k, {}).get("ch"))
            return k, tags, why
        except Exception as e:
            return k, None, str(e)

    res = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        for k, tags, why in ex.map(work, cands):
            if tags is None:
                continue
            if wanted.intersection(tags) or k in watch:
                res[k] = {"tags": tags, "why": why}
    return res, len(cands)
