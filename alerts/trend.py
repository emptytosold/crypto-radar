"""Semnale Trend pe Gate.io Futures (USDT): incrucisarea MA20/MA50 si miscari bruste, trimise pe Telegram.

Trei feluri de alerte, mereu pe lumanari INCHISE:
  1. MA20 trece peste MA50 (pe 4h si pe zilnic): inceput posibil de trend.
  2. MA20 coboara sub MA50: incheierea unui semnal anuntat (4h) sau slabire pe zilnic (toata piata).
  3. Crestere brusca pe 1h: lumanare inchisa cu +X%, mult peste miscarea obisnuita a monedei, cu volum de cateva ori
     peste medie. O alerta pe moneda la cateva ore.
Monedele din watchlist primesc toate incrucisarile, in ambele sensuri, si miscarile bruste in ambele sensuri.

Ce a urmat dupa aceste semnale in ultimele 13 luni: backtest/rezultate/raport_incrucisari.md (backtest/bt_cross.py).

Rulare:
  python3 alerts/trend.py              o verificare (GitHub Actions)
  python3 alerts/trend.py --loop       serviciu pe server: verifica la un minut dupa fiecare ora fixa
  python3 alerts/trend.py --dry        nu trimite si nu salveaza nimic, doar afiseaza
  python3 alerts/trend.py --test       trimite pe Telegram si starea monedelor din watchlist
  python3 alerts/trend.py --replay 30  arata ce alerte ar fi venit in ultimele 30 de zile (nu trimite nimic)

Setarile sunt in alerts/config.json, la "trend". Fara chei de exchange: doar date publice. Nu e sfat financiar.
"""
import bisect
import calendar
import json
import os
import statistics
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import check  # noqa: E402
import scan  # noqa: E402

H = 3600
STEP = {"1h": H, "4h": 4 * H, "1d": 24 * H}
DEFAULTS = {
    "enabled": True,
    "github": True,                 # False dupa ce serviciul ruleaza pe server (altfel vin alerte duble)
    "watchlist": [],                # urmarite mereu: toate incrucisarile si miscarile bruste, in ambele sensuri
    "max_coins": 120,               # cele mai tranzactionate monede peste min_quote_volume
    "cross_intervals": ["4h", "1d"],  # "1h", "4h", "1d"
    # filtru pentru incrucisarea in sus, pe interval: "none" | "ma200" (pret peste MA200) | "ma200_rising" (si MA50 urca)
    "cross_filter": {"4h": "none", "1d": "none"},
    # incrucisarea in jos, pe interval: "watch" (doar watchlist) | "open" (si monedele cu semnal anuntat) | "all"
    "down_alerts": {"4h": "open", "1d": "all"},
    "cross_max_age_hours": {"1h": 3, "4h": 24, "1d": 36},  # o incrucisare mai veche nu se mai anunta
    "spike_min_pct": 8.0,           # toata piata
    "spike_min_pct_watch": 5.0,     # watchlist
    "spike_x_usual": 4.0,           # de cate ori peste miscarea obisnuita pe ora (mediana ultimelor 48h)
    "spike_volume_x": 3.0,          # volumul lumanarii fata de media ultimelor 24h
    "spike_pause_hours": 6,
    "spike_max_age_min": 120,
    "digest_over": 1,               # peste atatea semnale de acelasi fel pe aceeasi lumanare: un singur mesaj cu lista
    # ce vine cu sunet: miscarile bruste si incrucisarile de pe 4h ale monedelor din watchlist; restul ajung fara sunet
    "sound": {"spike": True, "cross_watch": True, "cross_market": False, "daily": False, "closures": False},
}
# Ce a urmat in testul pe 13 luni (raport_incrucisari.md), spus pe scurt in fiecare alerta.
NOTES = {
    ("UP", "4h"): "Reper din test (13 luni): cam 4 din 10 erau pe plus după 3 zile, la fel ca într-un moment oarecare; câștigul a venit din puținele care au pornit tare.",
    ("UP", "1d"): "Reper din test (13 luni): doar 1 din 3 era pe plus după 7 zile, dar cele reușite au fost mari.",
    ("UP", "1h"): "Reper din test (13 luni): pe 1h semnalul nu a fost mai bun decât un moment oarecare.",
    ("DOWN", "1d"): "Reper din test (13 luni): după 7 zile prețul era în medie cu 6% mai jos (într-o săptămână oarecare: cu 2%).",
    "PUMP": "Reper din test (13 luni): după 24h prețul era mai jos în 2 cazuri din 3, dar în aproape jumătate a urcat întâi încă 10%. E semnal de atenție, nu de cumpărare și nici de short.",
}
END = "Verifică graficul în Radar (Trend 20/50/200). Nu e sfat financiar."
ORDER = [("UP", "4h"), ("DOWN", "4h"), ("UP", "1d"), ("DOWN", "1d"), ("PUMP", "1h"), ("DUMP", "1h")]
# Variante pentru --replay N --compare: cate mesaje ar fi venit cu alte setari.
COMPARE = [
    ("setările de acum", {}),
    ("4h cu filtru MA200", {"cross_filter": {"4h": "ma200", "1d": "none"}}),
    ("4h cu MA200 și MA50 în urcare", {"cross_filter": {"4h": "ma200_rising", "1d": "none"}}),
    ("creștere bruscă de la 5%", {"spike_min_pct": 5}),
    ("creștere bruscă de la 12%", {"spike_min_pct": 12}),
    ("doar zilnic", {"cross_intervals": ["1d"]}),
    ("4h în jos pentru toată piața", {"down_alerts": {"4h": "all", "1d": "all"}}),
]


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()) + "Z", msg, flush=True)


def per_tf(value, tf, default=None):
    return value.get(tf, default) if isinstance(value, dict) else value


# ---------- timp ----------
def _eu_summer(ts):
    y = time.gmtime(ts).tm_year

    def last_sunday(month):  # ultima duminica din luna, 01:00 UTC
        t = calendar.timegm((y, month, 31, 1, 0, 0))
        return t - ((time.gmtime(t).tm_wday + 1) % 7) * 86400

    return last_sunday(3) <= ts < last_sunday(10)


def ro_time(ts, fmt="%d.%m %H:%M"):
    """Ora Romaniei."""
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        return datetime.fromtimestamp(ts, ZoneInfo("Europe/Bucharest")).strftime(fmt)
    except Exception:
        return time.strftime(fmt, time.gmtime(ts + (3 if _eu_summer(ts) else 2) * H))


def dur(seconds):
    m = int(round(seconds / 60.0))
    return f"{m} min" if m < 90 else f"{m / 60.0:.0f}h"


def n_txt(n, plural, one=None):
    """Numar + substantiv, romaneste: 1 -> «o lumânare», 5 monede, 62 de monede."""
    if n == 1 and one:
        return one
    return f"{n} {plural}" if 0 < n % 100 < 20 else f"{n} de {plural}"


# ---------- date ----------
def fetch(contract, interval, limit):
    err = None
    for attempt in range(3):
        try:
            raw = check.get("/candlesticks", {"contract": contract, "interval": interval, "limit": limit})
            rows = [(int(c["t"]), float(c["o"]), float(c["h"]), float(c["l"]), float(c["c"]),
                     float(c.get("sum") or 0) or float(c["v"]) * float(c["c"])) for c in raw]
            rows.sort()
            return rows
        except Exception as e:  # retea sau raspuns stricat: mai incercam
            err = e
            time.sleep(1 + attempt)
    raise err


def closed(rows, step, now):
    return [r for r in rows if r[0] + step <= now]


def aggregate(hourly, secs, now):
    """Lumanari mari inchise, construite din cele orare (aceeasi inchidere ca pe exchange)."""
    out = {}
    for r in hourly:
        k = r[0] - r[0] % secs
        if k + secs > now:
            continue
        b = out.get(k)
        if b is None:
            out[k] = [k, r[1], r[2], r[3], r[4], r[5]]
        else:
            b[2], b[3], b[4], b[5] = max(b[2], r[2]), min(b[3], r[3]), r[4], b[5] + r[5]
    return [tuple(out[k]) for k in sorted(out)]


# ---------- semnale ----------
def cross_at(m20, m50, i):
    """+1 daca MA20 trece peste MA50 la lumanarea i, -1 daca trece sub, altfel 0 (aceeasi definitie ca in Radar)."""
    if i < 1:
        return 0
    a0, b0, a1, b1 = m20[i - 1], m50[i - 1], m20[i], m50[i]
    if a0 is None or b0 is None or a1 is None or b1 is None:
        return 0
    if a0 <= b0 and a1 > b1:
        return 1
    if a0 >= b0 and a1 < b1:
        return -1
    return 0


def trend_view(rows):
    """Starea curenta pe un interval: pret, medii, de cate lumanari e MA20 de aceeasi parte a MA50."""
    c = [r[4] for r in rows]
    m20, m50, m200 = check.sma(c, 20), check.sma(c, 50), check.sma(c, 200)
    i = len(c) - 1
    if i < 50 or m50[i] is None:
        return None
    since = None
    for j in range(i, max(i - 300, 0), -1):
        if cross_at(m20, m50, j):
            since = i - j
            break
    return {"price": c[i], "ma20": m20[i], "ma50": m50[i], "ma200": m200[i], "up": m20[i] > m50[i], "since": since}


def cross_event(rows, tf, now, max_age_hours):
    """Cea mai recenta incrucisare MA20/MA50 de pe lumanarile inchise in ultimele max_age_hours, sau None."""
    c = [r[4] for r in rows]
    m20, m50, m200 = check.sma(c, 20), check.sma(c, 50), check.sma(c, 200)
    step = STEP[tf]
    for i in range(len(c) - 1, 0, -1):
        close_t = rows[i][0] + step
        if now - close_t >= max_age_hours * H:
            break
        d = cross_at(m20, m50, i)
        if not d:
            continue
        return {
            "kind": "UP" if d > 0 else "DOWN", "tf": tf, "t": rows[i][0], "close_t": close_t, "price": c[i],
            "ma20": m20[i], "ma50": m50[i], "ma200": m200[i],
            "above200": m200[i] is not None and c[i] > m200[i],
            "ma50_rising": i >= 5 and m50[i - 5] is not None and m50[i] > m50[i - 5],
            "last_price": c[-1],
        }
    return None


def spike_event(hourly, now, tcfg, min_pct=None, allow_down=True):
    """Miscare brusca pe una dintre ultimele doua lumanari de 1h inchise (cea mai recenta care se califica)."""
    floor = min(tcfg["spike_min_pct"], tcfg["spike_min_pct_watch"]) if min_pct is None else min_pct
    n = len(hourly)
    for i in (n - 1, n - 2):
        if i < 49:
            break
        t0 = hourly[i][0]
        if now - (t0 + H) > tcfg["spike_max_age_min"] * 60:
            break
        if t0 - hourly[i - 1][0] != H:
            continue
        r = (hourly[i][4] / hourly[i - 1][4] - 1) * 100
        if abs(r) < floor or (r < 0 and not allow_down):
            continue
        vavg = sum(x[5] for x in hourly[i - 24:i]) / 24
        vx = hourly[i][5] / vavg if vavg else 0
        if vx < tcfg["spike_volume_x"]:
            continue
        usual = statistics.median([abs(hourly[k][4] / hourly[k - 1][4] - 1) * 100 for k in range(i - 48, i)])
        if abs(r) < tcfg["spike_x_usual"] * usual:
            continue
        return {"kind": "PUMP" if r > 0 else "DUMP", "tf": "1h", "t": t0, "close_t": t0 + H, "pct": r, "vx": vx,
                "usual": usual, "price": hourly[i][4], "last_price": hourly[-1][4]}
    return None


def analyse(contract, tcfg, now, fetcher=fetch, watch=None):
    """watch: True/False daca stim ca moneda e (sau nu) in watchlist; None = pastreaza orice miscare peste pragul mic."""
    ivs = tcfg["cross_intervals"]
    limit = 900 if "4h" in ivs else 260 if "1h" in ivs else 60
    hourly = closed(fetcher(contract, "1h", limit), H, now)
    res = {"contract": contract, "events": [], "views": {}}
    if len(hourly) < 50:
        res["error"] = f"prea puține lumânări ({len(hourly)})"
        return res
    if now - (hourly[-1][0] + H) > 3 * H:
        res["error"] = "date vechi (ultima lumânare închisă acum %s)" % dur(now - hourly[-1][0] - H)
        return res
    res["price"] = hourly[-1][4]
    res["h1_t"] = hourly[-1][0]
    res["h1"] = (hourly[-1][4] / hourly[-2][4] - 1) * 100
    vavg = sum(x[5] for x in hourly[-25:-1]) / 24
    res["h1_vx"] = hourly[-1][5] / vavg if vavg else 0
    if watch is None:
        ev = spike_event(hourly, now, tcfg)
    else:
        ev = spike_event(hourly, now, tcfg, tcfg["spike_min_pct_watch"] if watch else tcfg["spike_min_pct"], allow_down=watch)
    if ev:
        res["events"].append(ev)
    for tf in ivs:
        if tf == "1h":
            rows = hourly
        elif tf == "4h":
            rows = aggregate(hourly, STEP[tf], now)
        else:
            rows = closed(fetcher(contract, "1d", 260), STEP[tf], now)
        res["views"][tf] = trend_view(rows)
        ev = cross_event(rows, tf, now, per_tf(tcfg["cross_max_age_hours"], tf, 24))
        if ev:
            res["events"].append(ev)
    return res


# ---------- ce se trimite ----------
def decide(res, state, tcfg, watch):
    """Evenimentele care merita trimise acum, fara duplicate: lista de (cheie, eveniment)."""
    out, cn = [], res["contract"]
    w = cn in watch
    for ev in res["events"]:
        k, tf = ev["kind"], ev["tf"]
        key = f"{cn}:{tf}:{k}"
        since = None
        if k in ("UP", "DOWN"):
            if state["sent"].get(key) == ev["t"]:
                continue
            okey = f"{cn}:{tf}"
            if k == "UP":
                f = per_tf(tcfg["cross_filter"], tf, "none")
                passes = f == "none" or (ev["above200"] and (f == "ma200" or ev["ma50_rising"]))
                if not (passes or w):
                    continue
            else:
                mode = per_tf(tcfg["down_alerts"], tf, "open")
                if not (w or mode == "all" or (mode == "open" and okey in state["open"])):
                    continue
                since = state["open"].get(okey)
        else:
            if k == "DUMP" and not w:
                continue
            if abs(ev["pct"]) < (tcfg["spike_min_pct_watch"] if w else tcfg["spike_min_pct"]):
                continue
            if ev["t"] - state["sent"].get(key, 0) < tcfg["spike_pause_hours"] * H:
                continue
        out.append((key, dict(ev, watch=w, since=since)))
    return out


def mark(state, cn, key, ev):
    state["sent"][key] = ev["t"]
    okey = f"{cn}:{ev['tf']}"
    if ev["kind"] == "UP":
        state["open"][okey] = {"t": ev["close_t"], "p": ev["price"]}
    elif ev["kind"] == "DOWN":
        state["open"].pop(okey, None)


def prune(state, now):
    for key in [k for k, t in state["sent"].items() if now - t > 30 * 86400]:
        del state["sent"][key]
    for key in [k for k, v in state["open"].items() if now - v["t"] > 120 * 86400]:
        del state["open"][key]


# ---------- mesaje ----------
def nm(cn):
    return cn.replace("_USDT", "")


def tf_txt(tf):
    return "zilnic" if tf == "1d" else tf


def when_txt(ev, now):
    age = now - ev["close_t"]
    if ev["tf"] == "1h":
        s = f"Lumânarea {ro_time(ev['t'], '%H:%M')}–{ro_time(ev['close_t'], '%H:%M')}"
    else:
        s = f"Lumânarea închisă la {ro_time(ev['close_t'])}"
    return s + (f" (acum {dur(age)})" if age > 20 * 60 else "")


def ma200_txt(ev):
    if ev["ma200"] is None:
        return "MA200: istoric prea scurt"
    if ev["above200"]:
        return f"MA200 {check.fmt(ev['ma200'])}: prețul e peste ea ✅"
    return f"MA200 {check.fmt(ev['ma200'])}: prețul e sub ea ⚠️ (trendul mare e încă în jos)"


def ma200_short(ev):
    return "peste MA200 ✅" if ev["above200"] else ("sub MA200 ⚠️" if ev["ma200"] is not None else "fără MA200")


def since_txt(ev):
    s = ev["since"]
    return f"{check.fmt(s['p'])} → {check.fmt(ev['price'])} ({(ev['price'] / s['p'] - 1) * 100:+.1f}%)"


def msg_cross(cn, ev, now):
    tf = tf_txt(ev["tf"])
    px = f"Preț {check.fmt(ev['price'])} · MA20 {check.fmt(ev['ma20'])} · MA50 {check.fmt(ev['ma50'])}"
    if ev["kind"] == "UP":
        ext = (ev["price"] / ev["ma20"] - 1) * 100
        lines = [f"📈 Trend: {nm(cn)} – MA20 a trecut peste MA50 ({tf}, Gate.io)", px, ma200_txt(ev)]
        if ext > 10:
            lines.append(f"⚠️ Prețul e deja la {ext:+.0f}% față de MA20: mișcarea a început de ceva timp.")
        lines.append(when_txt(ev, now))
        if now - ev["close_t"] > STEP[ev["tf"]]:
            lines.append(f"De atunci: preț {check.fmt(ev['last_price'])} ({(ev['last_price'] / ev['price'] - 1) * 100:+.1f}%).")
        lines += [NOTES[("UP", ev["tf"])], "Te anunț dacă MA20 coboară înapoi sub MA50. " + END]
        return "\n".join(lines)
    lines = [f"📉 Trend: {nm(cn)} – MA20 a coborât sub MA50 ({tf}, Gate.io)", px, ma200_txt(ev), when_txt(ev, now)]
    if ev.get("since"):
        lines.append(f"Semnalul în sus din {ro_time(ev['since']['t'])} s-a încheiat: {since_txt(ev)}.")
    if ("DOWN", ev["tf"]) in NOTES:
        lines.append(NOTES[("DOWN", ev["tf"])])
    lines.append(END)
    return "\n".join(lines)


def msg_spike(cn, ev, now, btc):
    up = ev["kind"] == "PUMP"
    lines = [f"{'⚡ Creștere' if up else '🔻 Scădere'} bruscă: {nm(cn)} {ev['pct']:+.1f}% într-o oră (1h, Gate.io)",
             f"Preț {check.fmt(ev['price'])} · volum {ev['vx']:.1f}× media pe 24h · de obicei se mișcă ~{ev['usual']:.1f}% pe oră",
             when_txt(ev, now)]
    if btc_note(btc, ev) and cn != "BTC_USDT":
        lines.append(btc_note(btc, ev))
    if up:
        lines.append(NOTES["PUMP"])
    lines.append(END)
    return "\n".join(lines)


def btc_note(btc, ev):
    """btc = (inceputul ultimei ore inchise, miscarea BTC in ea). Nota apare doar daca e aceeasi ora cu semnalul."""
    if btc and btc[0] == ev["t"] and abs(btc[1]) >= 1.5:
        return f"BTC în aceeași oră: {btc[1]:+.1f}% (mișcare de piață)."
    return None


def is_silent(tcfg, kind, tf, watch=False, closure=False):
    s = dict(DEFAULTS["sound"], **(tcfg.get("sound") or {}))
    if kind in ("PUMP", "DUMP"):
        return not s["spike"]
    if closure:
        return not s["closures"]
    if tf == "1d":
        return not s["daily"]
    return not s["cross_watch" if watch else "cross_market"]


def build_messages(picked, tcfg, now, btc=None, qv=None):
    """picked: [(cn, cheie, eveniment)]. Intoarce [(text, [(cn, cheie, eveniment), ...], fara_sunet)].

    Cu sunet vin (implicit) doar miscarile bruste si incrucisarile de pe 4h ale monedelor din watchlist; vezi "sound".
    Monedele din watchlist au mereu mesajul lor; celelalte, cand sunt mai multe pe aceeasi lumanare, vin intr-o lista.
    """
    qv = qv or {}
    liq = lambda it: -qv.get(it[0], 0)  # noqa: E731
    msgs, groups, closures = [], {}, {}
    for item in picked:
        ev = item[2]
        if ev["kind"] == "DOWN" and ev.get("since") and not ev.get("watch"):
            closures.setdefault(ev["tf"], []).append(item)  # incheierea unui semnal anuntat: mesaj scurt
        else:
            groups.setdefault((ev["kind"], ev["tf"], ev["t"]), []).append(item)
    for tf, items in sorted(closures.items()):
        head = f"📉 {'Semnal încheiat' if len(items) == 1 else 'Semnale încheiate'} ({tf_txt(tf)}): MA20 a coborât înapoi sub MA50"
        rows = [f"• {nm(cn)}: {since_txt(ev)}, din {ro_time(ev['since']['t'])}" for cn, key, ev in sorted(items, key=liq)]
        tail = [NOTES[("DOWN", tf)]] if ("DOWN", tf) in NOTES else []
        msgs.append(("\n".join([head] + rows[:20] + tail), items, is_silent(tcfg, "DOWN", tf, closure=True)))
    for (kind, tf, _), group in sorted(groups.items(), key=lambda kv: (kv[0][2], kv[0][0])):
        items = [it for it in group if not it[2].get("watch")]
        single = [it for it in group if it[2].get("watch")] + (items if len(items) <= tcfg["digest_over"] else [])
        for cn, key, ev in single:
            text = msg_cross(cn, ev, now) if kind in ("UP", "DOWN") else msg_spike(cn, ev, now, btc)
            msgs.append((text, [(cn, key, ev)], is_silent(tcfg, kind, tf, ev.get("watch"))))
        if len(items) <= tcfg["digest_over"]:
            continue
        ev0 = items[0][2]
        if kind in ("UP", "DOWN"):
            head = f"{'📈 MA20 a trecut peste MA50' if kind == 'UP' else '📉 MA20 a coborât sub MA50'} la {n_txt(len(items), 'monede')} ({tf_txt(tf)}, Gate.io)"
            rows = [f"• {nm(cn)} {check.fmt(ev['price'])} · {ma200_short(ev)}" for cn, key, ev in sorted(items, key=liq)]
            tail = [NOTES[(kind, tf)]] if (kind, tf) in NOTES else []
            tail.append("Sunt în ordinea volumului. " + END)
        else:
            up = kind == "PUMP"
            head = f"{'⚡ Creșteri' if up else '🔻 Scăderi'} bruște la {n_txt(len(items), 'monede')} (1h, Gate.io)"
            rows = [f"• {nm(cn)} {ev['pct']:+.1f}% · volum {ev['vx']:.1f}× · preț {check.fmt(ev['price'])}"
                    for cn, key, ev in sorted(items, key=lambda it: -abs(it[2]["pct"]))]
            tail = [btc_note(btc, ev0)] if btc_note(btc, ev0) else []
            tail += ([NOTES["PUMP"]] if up else []) + [END]
        more = len(rows) - 15
        text = "\n".join([head, when_txt(ev0, now)] + rows[:15] + ([f"… și încă {more}"] if more > 0 else []) + tail)
        msgs.append((text, items, is_silent(tcfg, kind, tf)))
    return msgs


def recent_lines(picked):
    """La prima pornire: semnalele deja aparute in ultimele ore, pe scurt (nu se mai trimit separat)."""
    names = {"UP": "📈 MA20 peste MA50", "DOWN": "📉 MA20 sub MA50", "PUMP": "⚡ creștere bruscă", "DUMP": "🔻 scădere bruscă"}
    groups = {}
    for cn, key, ev in picked:
        groups.setdefault((ev["kind"], ev["tf"]), []).append((cn, ev))
    out = []
    for k in [k for k in ORDER if k in groups]:
        items = sorted(groups[k], key=lambda it: -it[1]["close_t"])
        txt = ", ".join(f"{nm(cn)} ({ev['pct']:+.0f}%, {ro_time(ev['close_t'], '%H:%M')})" if "pct" in ev else f"{nm(cn)} ({ro_time(ev['close_t'])})" for cn, ev in items[:12])
        out.append(f"{names[k[0]]}, {tf_txt(k[1])}: {txt}" + (f" și încă {len(items) - 12}" if len(items) > 12 else ""))
    return out


def status_text(results, watch, tcfg, n, where, recent=None):
    ivs = " și ".join(tf_txt(t) for t in tcfg["cross_intervals"])
    lines = [f"✅ Semnale Trend active ({where}). Urmăresc {n_txt(n, 'monede')} pe Gate.io: încrucișarea MA20/MA50 pe {ivs} și creșterile bruște pe 1h."]
    by = {r["contract"]: r for r in results}
    for cn in watch:
        r = by.get(cn)
        if not r or r.get("error"):
            lines.append(f"{nm(cn)}: fără date" + (f" ({r['error']})" if r else ""))
            continue
        parts = [f"{nm(cn)}: {check.fmt(r['price'])}"]
        for tf, v in r["views"].items():
            if not v:
                parts.append(f"{tf_txt(tf)}: istoric prea scurt")
                continue
            since = f" de {n_txt(v['since'], 'lumânări', 'o lumânare')}" if v["since"] else ""
            m200 = "" if v["ma200"] is None else (", preț peste MA200" if v["price"] > v["ma200"] else ", preț sub MA200")
            parts.append(f"pe {tf_txt(tf)} MA20 e {'peste' if v['up'] else 'sub'} MA50{since}{m200}")
        lines.append(" · ".join(parts))
    if recent:
        lines += ["", "Semnale apărute deja în ultimele ore (de acum vin separat, pe măsură ce apar):"] + recent_lines(recent)
    lines.append("")
    if dict(DEFAULTS["sound"], **(tcfg.get("sound") or {})) == DEFAULTS["sound"]:
        mine = f" și încrucișările de pe 4h la {', '.join(nm(w) for w in watch)}" if watch else ""
        lines.append(f"Cu sunet vin creșterile bruște{mine}. Restul pieței, zilnicul și încheierile de semnal ajung fără sunet.")
    lines.append("Primești mesaj doar când apare un semnal nou. Nu e sfat financiar.")
    return "\n".join(lines)


# ---------- verificare ----------
def settings(cfg):
    tcfg = dict(DEFAULTS)
    tcfg.update(cfg.get("trend") or {})
    return tcfg


def candidates(cfg, tcfg, tickers=None):
    """Monedele verificate: watchlist + cele mai tranzactionate contracte crypto. Intoarce (lista, watchlist, volume)."""
    tickers = tickers or scan.all_tickers()
    try:
        crypto = scan.crypto_contracts()
    except Exception:
        crypto = None  # daca lista nu vine, nu blocam verificarea
    minq = tcfg.get("min_quote_volume", cfg.get("min_quote_volume", 3e6))
    pool = {k: v for k, v in tickers.items() if k.endswith("_USDT") and not scan.SKIP.match(k) and v["qv"] >= minq and (crypto is None or k in crypto)}
    top = sorted(pool, key=lambda k: -pool[k]["qv"])[: tcfg["max_coins"]]
    watch = [w for w in tcfg["watchlist"] if w in tickers]
    cands = list(dict.fromkeys(watch + top))
    return cands, watch, {k: tickers[k]["qv"] for k in cands}


def analyse_all(cands, tcfg, now, fetcher=fetch, watch=None):
    def work(cn):
        try:
            return analyse(cn, tcfg, now, fetcher, None if watch is None else cn in watch)
        except Exception as e:
            return {"contract": cn, "events": [], "views": {}, "error": f"eroare la date: {e}"}

    with ThreadPoolExecutor(max_workers=4) as ex:
        return list(ex.map(work, cands))


def dispatch(results, state, tcfg, watch, now, dry=False, send=None, qv=None):
    """Alege semnalele noi, trimite mesajele si tine minte ce s-a trimis.

    La prima pornire (stare goala) nu trimite un val de alerte vechi: le pune pe scurt in mesajul de pornire.
    """
    send = send or check.telegram
    if not state.get("init") and not dry:
        return first_run(results, state, tcfg, watch, now, send)
    picked = []
    for r in results:
        if r.get("error"):
            continue
        picked += [(r["contract"], key, ev) for key, ev in decide(r, state, tcfg, set(watch))]
        for tf, v in r["views"].items():  # incheierea unui semnal anuntat a fost ratata (pauza lunga): il uitam, fara mesaj
            okey = f"{r['contract']}:{tf}"
            if okey in state["open"] and v and not v["up"] and not any(e["kind"] == "DOWN" and e["tf"] == tf for e in r["events"]) and not dry:
                del state["open"][okey]
    btc = next(((r["h1_t"], r["h1"]) for r in results if r["contract"] == "BTC_USDT" and not r.get("error")), None)
    sent = failed = 0
    messages = build_messages(picked, tcfg, now, btc, qv)
    for text, items, silent in messages:
        if dry:
            print(f"[probă] s-ar trimite{' (fără sunet)' if silent else ''}:\n" + text + "\n", flush=True)
            continue
        if (check.telegram(text, silent=True) if silent and send is check.telegram else send(text)):
            sent += 1
            for cn, key, ev in items:
                mark(state, cn, key, ev)
        else:
            failed += 1
    prune(state, now)
    return {"results": results, "picked": picked, "sent": sent, "failed": failed, "watch": watch, "tcfg": tcfg,
            "errors": [r for r in results if r.get("error")], "messages": [(text, silent) for text, items, silent in messages]}


def where_txt():
    return "GitHub" if os.environ.get("GITHUB_ACTIONS") == "true" else "server"


def first_run(results, state, tcfg, watch, now, send):
    picked = []
    for r in results:
        if not r.get("error"):
            picked += [(r["contract"], key, ev) for key, ev in decide(r, state, tcfg, set(watch))]
    good = [r for r in results if not r.get("error")]
    sent = failed = 0
    if len(good) * 2 > len(results) and send(status_text(results, watch, tcfg, len(good), where_txt(), picked)):
        sent = 1
        for cn, key, ev in picked:
            mark(state, cn, key, ev)
        state["init"] = state["hello"] = int(now)
    else:
        failed = 1
    return {"results": results, "picked": picked, "sent": sent, "failed": failed, "watch": watch, "tcfg": tcfg,
            "errors": [r for r in results if r.get("error")], "messages": []}


def scan_once(cfg, state, now=None, dry=False, fetcher=fetch, send=None, tickers=None):
    tcfg = settings(cfg)
    now = now or time.time()
    cands, watch, qv = candidates(cfg, tcfg, tickers)
    return dispatch(analyse_all(cands, tcfg, now, fetcher, watch), state, tcfg, watch, now, dry, send, qv)


def report(out):
    lines = []
    for r in out["results"]:
        if r.get("error"):
            lines.append(f"{nm(r['contract']):<12} {r['error']}")
            continue
        s = f"{nm(r['contract']):<12} preț {check.fmt(r['price']):>12} · 1h {r['h1']:+6.2f}% (vol {r['h1_vx']:.1f}×)"
        for tf, v in r["views"].items():
            if v:
                s += f" · {tf}: MA20 {check.fmt(v['ma20'])} {'>' if v['up'] else '<'} MA50 {check.fmt(v['ma50'])} · MA200 {check.fmt(v['ma200'])} · de {'?' if v['since'] is None else v['since']} lum."
            else:
                s += f" · {tf}: istoric scurt"
        ev = ", ".join(f"{e['kind']}/{e['tf']}@{ro_time(e['close_t'])}" for e in r["events"])
        lines.append(s + (f"  ⟵ {ev}" if ev else ""))
    lines.append(f"monede: {len(out['results'])} · erori: {len(out['errors'])} · de trimis: {len(out['picked'])} · trimise: {out['sent']} · eșuate: {out['failed']}")
    return "\n".join(lines)


def replay(days, variants=None, cfg=None, fetcher=fetch, end=None, show=14):
    """Ce alerte ar fi venit in ultimele `days` zile, cu setarile de acum (si cu alte variante, pentru comparatie).

    Descarca o singura data istoricul, apoi reia verificarile ora cu ora, fiecare vazand doar datele de pana atunci.
    Universul e cel de azi (monedele lichide acum), deci numarul de alerte e orientativ.
    """
    cfg = cfg or load_cfg()
    base = settings(cfg)
    cands, watch, qv = candidates(cfg, base)
    end = end or int(time.time()) // H * H
    cache = {}

    def load(cn):
        try:
            h, d = fetcher(cn, "1h", 2000), fetcher(cn, "1d", 260)
            return cn, (h, [r[0] for r in h], d, [r[0] for r in d])
        except Exception as e:
            print(f"{cn}: fără istoric ({e})")
            return cn, None

    with ThreadPoolExecutor(max_workers=4) as ex:
        for cn, v in ex.map(load, cands):
            if v:
                cache[cn] = v
    cands = [c for c in cands if c in cache]

    def fetcher_at(t):
        def f(cn, interval, limit):
            h, ht, d, dt = cache[cn]
            rows, times = (h, ht) if interval == "1h" else (d, dt)
            j = bisect.bisect_right(times, t)
            return rows[max(0, j - limit):j]
        return f

    variants = variants or [("setările de acum", {})]
    runs = [(name, dict(base, **over), {"sent": {}, "open": {}}, [], {}) for name, over in variants]
    wide = dict(base, cross_intervals=sorted({i for run in runs for i in run[1]["cross_intervals"]}, key=list(STEP).index),
                spike_min_pct=min(run[1]["spike_min_pct"] for run in runs), spike_min_pct_watch=min(run[1]["spike_min_pct_watch"] for run in runs))
    start = end - days * 86400
    for hb in range(start, end + 1, H):
        now = hb + 61
        results = analyse_all(cands, wide, now, fetcher_at(now))
        for name, tcfg, state, msgs, counts in runs:
            res = [dict(r, events=[e for e in r["events"] if e["tf"] in tcfg["cross_intervals"] or e["kind"] in ("PUMP", "DUMP")],
                        views={k: v for k, v in r["views"].items() if k in tcfg["cross_intervals"]}) for r in results]
            # prima verificare e "pornirea": semnalele vechi intra in mesajul de pornire si nu se numara
            out = dispatch(res, state, tcfg, watch, now, send=lambda text: True, qv=qv)
            msgs += [(now, text, silent) for text, silent in out["messages"]]
            for cn, key, ev in out["picked"] if hb > start else []:
                k = (ev["kind"], ev["tf"])
                counts[k] = counts.get(k, 0) + 1
    print(f"\nReluare pe {days} zile · {len(cands)} monede (universul de azi) · watchlist: {', '.join(nm(w) for w in watch) or '–'}\n")
    print("| Variantă | mesaje/zi | din care cu sunet | cele mai multe cu sunet într-o zi | zile fără niciun mesaj | " + " | ".join(f"{k} {tf}" for k, tf in ORDER) + " |")
    print("|---|---|---|---|---|" + "---|" * len(ORDER))
    for name, tcfg, state, msgs, counts in runs:
        per_day, loud = {}, {}
        for t, _, silent in msgs:
            d = ro_time(t, "%d.%m")
            per_day[d] = per_day.get(d, 0) + 1
            loud[d] = loud.get(d, 0) + (0 if silent else 1)
        print(f"| {name} | {len(msgs) / days:.1f} | {sum(loud.values()) / days:.1f} | {max(loud.values()) if loud else 0} | {max(0, days - len(per_day))} | " + " | ".join(str(counts.get(k, 0)) for k in ORDER) + " |")
    name, tcfg, state, msgs, counts = runs[0]
    print(f"\n===== Mesajele din ultimele {min(days, show)} zile cu „{name}” =====\n")
    for t, text, silent in msgs:
        if t >= end - min(days, show) * 86400:
            print(f"--- {ro_time(t)}{' (fără sunet)' if silent else ''} ---\n{text}\n")
    print("===== Monedele din watchlist, toate mesajele din perioadă =====\n")
    for t, text, silent in msgs:
        if any(f" {nm(w)} " in text.split("\n")[0] or f"• {nm(w)}" in text for w in watch):
            print(f"--- {ro_time(t)}{' (fără sunet)' if silent else ''} ---\n{text}\n")
    return runs


# ---------- stare ----------
def state_path():
    p = os.environ.get("TREND_STATE")
    if p:
        return p
    d = os.environ.get("RADAR_DATA")
    return os.path.join(d, "trend_state.json") if d else os.path.join(HERE, "trend_state.json")


def load_state():
    try:
        with open(state_path()) as fh:
            st = json.load(fh)
    except Exception:
        st = {}
    st.setdefault("sent", {})
    st.setdefault("open", {})
    return st


def save_state(st):
    path = state_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(st, fh, indent=1, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)


def load_cfg():
    with open(os.path.join(HERE, "config.json")) as fh:
        return json.load(fh)


# ---------- rulare ----------
def loop():
    """Serviciu pe server: o verificare la un minut dupa fiecare ora fixa (cand lumanarea de 1h tocmai s-a inchis)."""
    state = load_state()
    tries, hello = {}, True
    log("semnale Trend: pornit")
    while True:
        now = time.time()
        boundary = int(now) // H * H
        if state.get("last_scan", 0) < boundary and now - boundary >= 60 and tries.get(boundary, 0) < 5:
            tries = {boundary: tries.get(boundary, 0) + 1}
            try:
                cfg = load_cfg()
                ok = True
                if settings(cfg)["enabled"]:
                    out = scan_once(cfg, state, now)
                    log(report(out).splitlines()[-1])
                    if hello and state.get("init") and time.time() - state.get("hello", 0) > 6 * H:  # la pornire, dar nu la fiecare repornire
                        if check.telegram(status_text(out["results"], out["watch"], out["tcfg"], len(out["results"]), "server")):
                            state["hello"] = int(time.time())
                    hello = False
                    ok = not out["failed"] and len(out["errors"]) * 2 < max(1, len(out["results"]))
                if ok:
                    state["last_scan"] = boundary
                save_state(state)
            except Exception:
                log("eroare: " + traceback.format_exc())
        time.sleep(15)


def main(argv):
    if "--loop" in argv:
        return loop()
    if "--replay" in argv:
        i = argv.index("--replay")
        days = int(argv[i + 1]) if len(argv) > i + 1 and argv[i + 1].isdigit() else 30
        replay(max(1, min(45, days)), COMPARE if "--compare" in argv else None)
        return 0
    dry = "--dry" in argv or not os.environ.get("TELEGRAM_TOKEN")
    test = "--test" in argv or os.environ.get("TEST_MESSAGE") == "1"
    cfg = load_cfg()
    tcfg = settings(cfg)
    on_github = os.environ.get("GITHUB_ACTIONS") == "true"
    if not tcfg["enabled"]:
        print("semnale Trend: oprite din config")
        return 0
    if on_github and not tcfg["github"] and not test and "--dry" not in argv:
        print("semnale Trend: pe GitHub sunt oprite (rulează pe server)")
        return 0
    state = load_state()
    before = json.dumps(state, sort_keys=True)
    first = not state.get("init") and not dry  # prima pornire trimite singura mesajul de stare
    out = scan_once(cfg, state, dry=dry)
    print(report(out), flush=True)
    if first:
        print("prima pornire: mesaj de stare", "trimis" if out["sent"] else "EȘUAT")
    elif test:
        text = status_text(out["results"], out["watch"], out["tcfg"], len(out["results"]) - len(out["errors"]), where_txt())
        print(text)
        if not dry:
            print("mesaj de test:", "trimis" if check.telegram(text) else "EȘUAT")
    if not dry and json.dumps(state, sort_keys=True) != before:
        save_state(state)
    ok = len(out["errors"]) * 2 < max(1, len(out["results"])) and not out["failed"]
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
