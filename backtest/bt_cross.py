"""Incrucisari MA20/MA50 si cresteri bruste: ce a urmat dupa ele.

Toate contractele crypto Gate.io (USDT), ~400 zile, lumanari de 1h (cele de 4h si zilnice sunt construite din ele).

Partea 1 - studiu de evenimente, fara a sti viitorul:
  fiecare semnal apare la INCHIDEREA unei lumanari; masuram miscarea pretului dupa cateva orizonturi
  si o comparam cu "un moment oarecare" (lumanari luate la intamplare, aceleasi monede, aceeasi conditie de volum).
  "Cursa": in urmatoarele 7 zile pretul atinge intai +10% sau intai -10% fata de pretul semnalului?
Partea 2 - portofoliu, ca in laborator:
  intrare la incrucisarea in sus, stop initial 2xATR14, iesire la incrucisarea inversa sau la inchidere sub MA50;
  50 USDT, risc 1% pe tranzactie, levier max 3x, max 3 pozitii, costuri 0.325% pe parte.

Volum minim: suma ultimelor 24 de ore dinaintea semnalului peste 3M USDT (ca filtrul scanner-ului).
"""
import os
import re
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bt_lab as lab  # noqa: E402
import bt_year as by  # noqa: E402

COST = by.FEE + by.SLIP
MINVOL = 3e6
H = 3600
NOW = int(time.time()) // H * H
T0 = NOW - by.DAYS * 86400
MID = T0 + (NOW - T0) // 2
SPLIT = T0 + int((NOW - T0) * lab.TRAIN_FRAC)
HORIZ = {"1h": (1, 4, 24, 72), "4h": (4, 24, 72, 168), "1d": (24, 72, 168, 336)}
SECS = {"1h": H, "4h": 4 * H, "1d": 24 * H}
BASE_STEP = {"1h": 25, "4h": 7, "1d": 1}  # esantion pentru "un moment oarecare" (pas prim cu 24h, ca sa roteasca orele)
RACE_H, RACE_PCT = 168, 10.0
PAUSE = 6 * H  # o singura alerta de crestere brusca pe moneda la 6 ore
FILTERS = ("toate", "peste MA200", "peste MA200, MA50 urcă")
EXITS = ("încrucișare inversă", "închidere sub MA50")


class Acc:
    """Ce a urmat dupa un tip de semnal: randamente pe orizonturi, pe jumatati de perioada, si cursa +/-10%."""

    def __init__(self, horizons):
        self.hz = horizons
        self.r = {h: [] for h in horizons}
        self.half = {h: ([], []) for h in horizons}
        self.race = [0, 0, 0]  # +10% intai, -10% intai, niciuna
        self.n = 0
        self.coins = set()


class Coin:
    """O moneda: serii orare si functiile care privesc doar inainte de/dupa un moment T, fara a amesteca viitorul."""

    def __init__(self, cn, h):
        self.cn, self.h = cn, h
        self.t = [x[0] for x in h]
        self.hi = [x[2] for x in h]
        self.lo = [x[3] for x in h]
        self.c = [x[4] for x in h]
        self.q = [x[5] for x in h]
        self.idx = {ts: i for i, ts in enumerate(self.t)}
        self.pre = [0.0]
        for v in self.q:
            self.pre.append(self.pre[-1] + v)

    def liquid(self, T):
        """Volumul ultimelor 24 de lumanari orare inchise pana la T."""
        k = self.idx.get(T - H)
        if k is None or k < 23:
            return False
        return self.pre[k + 1] - self.pre[k - 23] >= MINVOL

    def fwd(self, T, hours):
        i0, i1 = self.idx.get(T - H), self.idx.get(T + hours * H - H)
        if i0 is None or i1 is None:
            return None
        return (self.c[i1] / self.c[i0] - 1) * 100

    def race(self, T):
        i0 = self.idx.get(T - H)
        end = T + RACE_H * H
        if i0 is None or self.t[-1] < end - H:
            return None
        up, dn = self.c[i0] * (1 + RACE_PCT / 100), self.c[i0] * (1 - RACE_PCT / 100)
        for j in range(i0 + 1, len(self.t)):
            if self.t[j] >= end:
                break
            if self.lo[j] <= dn:  # daca ambele sunt atinse in aceeasi ora, o numaram ca -10%
                return 1
            if self.hi[j] >= up:
                return 0
        return 2

    def rec(self, acc, T):
        acc.n += 1
        acc.coins.add(self.cn)
        for hz in acc.hz:
            r = self.fwd(T, hz)
            if r is not None:
                acc.r[hz].append(r)
                acc.half[hz][0 if T < MID else 1].append(r)
        k = self.race(T)
        if k is not None:
            acc.race[k] += 1


def gen_cross(coin, rows, secs, m20, m50, m200, filt, exit_mode):
    """Tranzactii long: intrare la inchiderea lumanarii in care MA20 trece peste MA50."""
    c, hi, lo = [x[4] for x in rows], [x[2] for x in rows], [x[3] for x in rows]
    tr = [max(hi[i] - lo[i], abs(hi[i] - c[i - 1]), abs(lo[i] - c[i - 1])) if i else hi[i] - lo[i] for i in range(len(rows))]
    atr = lab.sma(tr, 14)
    out, i = [], 55
    while i < len(rows) - 1:
        ok = m20[i - 1] <= m50[i - 1] and m20[i] > m50[i] and atr[i] and coin.liquid(rows[i][0] + secs)
        if ok and filt != "toate":
            ok = m200[i] is not None and c[i] > m200[i]
            if ok and filt.endswith("urcă"):
                ok = m50[i] > m50[i - 5]
        if not ok:
            i += 1
            continue
        entry, stop = c[i], c[i] - 2 * atr[i]
        j, ex = i + 1, None
        while j < len(rows):
            if lo[j] <= stop:
                ex = min(stop, rows[j][1])
                break
            if (exit_mode == EXITS[0] and m20[j] < m50[j]) or (exit_mode == EXITS[1] and c[j] < m50[j]):
                ex = c[j]
                break
            j += 1
        if ex is None:
            ex, j = c[-1], len(rows) - 1
        out.append({"c": coin.cn, "t_in": rows[i][0] + secs, "t_out": rows[j][0] + secs, "side": 1, "entry": entry, "exit": ex, "stop": stop})
        i = j + 1
    return out


def process(cn, h, S, trades):
    coin = Coin(cn, h)

    def A(*key):
        if key not in S:
            S[key] = Acc(HORIZ[key[1]])
        return S[key]

    series = {"1h": h, "4h": lab.agg(h, 4 * H), "1d": lab.agg(h, 24 * H)}
    for tf, rows in series.items():
        secs = SECS[tf]
        cc, qq = [x[4] for x in rows], [x[5] for x in rows]
        m20, m50, m200 = lab.sma(cc, 20), lab.sma(cc, 50), lab.sma(cc, 200)
        for i in range(55, len(rows)):
            T = rows[i][0] + secs
            if T > NOW or not coin.liquid(T):
                continue
            if i % BASE_STEP[tf] == 0:
                coin.rec(A("base", tf), T)
            a0, b0, a1, b1 = m20[i - 1], m50[i - 1], m20[i], m50[i]
            up, dn = a0 <= b0 and a1 > b1, a0 >= b0 and a1 < b1
            if not (up or dn):
                continue
            above = m200[i] is not None and cc[i] > m200[i]
            below = m200[i] is not None and cc[i] < m200[i]
            if up:
                coin.rec(A("up", tf, FILTERS[0]), T)
                if above:
                    coin.rec(A("up", tf, FILTERS[1]), T)
                    if b1 > m50[i - 5]:
                        coin.rec(A("up", tf, FILTERS[2]), T)
                    if cc[i] <= a1 * 1.10:
                        coin.rec(A("up", tf, "peste MA200, preț la cel mult 10% peste MA20"), T)
                v_old = sum(qq[i - 32:i - 2]) / 30
                if v_old and sum(qq[i - 2:i + 1]) / 3 >= 1.5 * v_old:
                    coin.rec(A("up", tf, "cu volum în creștere (1,5×)"), T)
            else:
                coin.rec(A("dn", tf, "toate"), T)
                if below:
                    coin.rec(A("dn", tf, "sub MA200"), T)
        if tf != "1h":
            for filt in FILTERS:
                for ex in EXITS:
                    trades.setdefault((tf, filt, ex), []).extend(gen_cross(coin, rows, secs, m20, m50, m200, filt, ex))

    # cresteri bruste pe 1h: lumanare inchisa cu +X% fata de inchiderea precedenta si volum de cel putin 3x media pe 24h
    t, c, q = coin.t, coin.c, coin.q
    absr = [abs(c[i] / c[i - 1] - 1) * 100 if i else 0.0 for i in range(len(c))]
    last = {}
    for i in range(49, len(c)):
        r = (c[i] / c[i - 1] - 1) * 100
        if r < 5 or t[i] - t[i - 1] != H:
            continue
        T = t[i] + H
        vavg = sum(q[i - 24:i]) / 24
        if not vavg or q[i] < 3 * vavg or not coin.liquid(T):
            continue
        med = statistics.median(absr[i - 48:i])
        for name, ok in (("≥ 5%", True), ("≥ 8%", r >= 8), ("≥ 12%", r >= 12), ("≥ 5% și ≥ 4× mișcarea obișnuită a monedei", r >= 4 * med)):
            if ok and T - last.get(name, 0) >= PAUSE:
                last[name] = T
                coin.rec(A("spike", "1h", name), T)


def cell(v):
    if not v:
        return "–"
    return f"{statistics.fmean(v):+.2f}% / {statistics.median(v):+.2f}% / {100 * sum(1 for x in v if x > 0) / len(v):.0f}%"


def table(title, rows, hz, note=None):
    names = {1: "1h", 4: "4h", 24: "24h", 72: "3 zile", 168: "7 zile", 336: "14 zile"}
    k = hz[2]
    out = [f"### {title}", ""]
    if note:
        out += [note, ""]
    out += ["| Semnal | cazuri (monede) | " + " | ".join(f"după {names[h]}" for h in hz) + f" | după {names[k]}: prima / a doua jumătate | cursa în 7 zile: +10% întâi / −10% întâi / niciuna |",
            "|---|---|" + "---|" * (len(hz) + 2)]
    for name, a in rows:
        if a is None or not a.n:
            out.append(f"| {name} | 0 | " + " | ".join("–" for _ in hz) + " | – | – |")
            continue
        h1, h2 = a.half[k]
        halves = f"{statistics.fmean(h1):+.2f}% ({len(h1)}) / {statistics.fmean(h2):+.2f}% ({len(h2)})" if h1 and h2 else "–"
        tot = sum(a.race)
        race = " / ".join(f"{100 * x / tot:.0f}%" for x in a.race) if tot else "–"
        out.append(f"| {name} | {a.n} ({len(a.coins)}) | " + " | ".join(cell(a.r[h]) for h in hz) + f" | {halves} | {race} |")
    return out + [""]


def main():
    contracts = [c["name"] for c in by.get("/contracts", {}) if (c.get("contract_type") or "") == "" and c.get("status") == "trading"
                 and not c.get("in_delisting") and not re.match(r"^(USDC|FDUSD|TUSD|BUSD|DAI|USDP)_", c["name"])]
    print(f"contracte crypto: {len(contracts)}", flush=True)

    def load(cn):
        try:
            h = by.hourly(cn)
        except Exception:
            return cn, None
        return cn, (h if len(h) >= 24 * 60 else None)

    S, trades, used = {}, {}, 0
    with ThreadPoolExecutor(max_workers=6) as ex:
        for k, (cn, h) in enumerate(ex.map(load, contracts)):
            if h:
                process(cn, h, S, trades)
                used += 1
            if k % 50 == 0:
                print(f"  {k}/{len(contracts)} încărcate", flush=True)
    f = lambda ts: time.strftime("%Y-%m-%d", time.gmtime(ts))
    g = lambda *key: S.get(key)

    L = [f"# Încrucișări MA20/MA50 și creșteri bruște · {used} monede · {f(T0)} → {f(NOW)}", "",
         "Ce a urmat după fiecare semnal, măsurat de la închiderea lumânării în care a apărut. În celule: **medie / mediană / câte au fost pe plus**.",
         f"Fără costuri în partea 1 (o tranzacție dus-întors costă ~{2 * COST:.2f}%). Volum minim: {MINVOL / 1e6:.0f}M USDT în ultimele 24h dinaintea semnalului.",
         "Rândul „un moment oarecare” e termenul de comparație: dacă semnalul nu e clar mai bun decât el, nu spune nimic.", "",
         "## 1) MA20 trece peste MA50 (încrucișare în sus)", ""]
    for tf, label in (("1h", "lumânări de 1h"), ("4h", "lumânări de 4h"), ("1d", "lumânări zilnice")):
        rows = [("Un moment oarecare", g("base", tf))] + [(n, g("up", tf, n)) for n in
                (FILTERS[0], FILTERS[1], FILTERS[2], "peste MA200, preț la cel mult 10% peste MA20", "cu volum în creștere (1,5×)")]
        L += table(label, rows, HORIZ[tf])
    L += ["## 2) MA20 trece sub MA50 (încrucișare în jos)", "", "Aici un semnal bun de ieșire sau de short ar însemna valori clar **sub** „un moment oarecare”.", ""]
    for tf, label in (("4h", "lumânări de 4h"), ("1d", "lumânări zilnice")):
        L += table(label, [("Un moment oarecare", g("base", tf)), ("toate", g("dn", tf, "toate")), ("sub MA200", g("dn", tf, "sub MA200"))], HORIZ[tf])
    L += ["## 3) Creștere bruscă pe 1h", "",
          "Lumânare de 1h închisă cu cel puțin +X% față de închiderea precedentă și volum de cel puțin 3× media ultimelor 24h. O singură numărare pe monedă la 6 ore.", ""]
    L += table("ce a urmat după închiderea lumânării", [("Un moment oarecare", g("base", "1h"))] + [(n, g("spike", "1h", n)) for n in
               ("≥ 5%", "≥ 8%", "≥ 12%", "≥ 5% și ≥ 4× mișcarea obișnuită a monedei")], HORIZ["1h"])

    L += ["## 4) Dacă ai fi tranzacționat încrucișarea în sus", "",
          f"Intrare la închiderea lumânării cu încrucișarea, stop 2×ATR14. {lab.START:.0f} USDT în fiecare perioadă, risc {lab.RISK:.0f}%, levier max {lab.LEV:.0f}x, max {lab.MAXPOS} poziții, costuri {COST:.3f}% pe parte, fără funding.",
          f"Alegere: {f(T0)}–{f(SPLIT)} · Verificare: {f(SPLIT)}–{f(NOW)}.", "",
          "| Interval | Filtru | Ieșire | alegere: sold | tranz. | PF | scădere max | verificare: sold | tranz. | PF | scădere max |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    both, total = [], 0
    for tf in ("4h", "1d"):
        for filt in FILTERS:
            for exm in EXITS:
                tr = trades.get((tf, filt, exm), [])
                e1, d1, x1 = lab.portfolio(tr, T0, SPLIT)
                e2, d2, x2 = lab.portfolio(tr, SPLIT, NOW + 1)
                total += 1
                if e1 > lab.START and e2 > lab.START:
                    both.append(f"{tf} · {filt} · {exm}")
                L.append(f"| {tf} | {filt} | {exm} | {e1:.2f} | {len(x1)} | {lab.pf(x1):.2f} | {d1:.0f}% | {e2:.2f} | {len(x2)} | {lab.pf(x2):.2f} | {d2:.0f}% |")
    L += ["", f"Pe plus în **ambele** perioade: **{len(both)} din {total}**" + (": " + "; ".join(both) if both else "."), "",
          "Limite: lipsesc monedele delistate; mediile sunt trase în sus de câteva creșteri foarte mari, de aceea contează și mediana; "
          "cu multe variante testate, unele ies bine din întâmplare. Nu e sfat financiar."]
    os.makedirs(os.path.join(HERE, "rezultate"), exist_ok=True)
    with open(os.path.join(HERE, "rezultate", "raport_incrucisari.md"), "w") as fh:
        fh.write("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    main()
