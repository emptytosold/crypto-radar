"""Teste pentru alerts/trend.py pe date sintetice (fara retea). Rulare: python3 tests/test_trend.py

1. Bucati mici: agregare, incrucisare, miscare brusca, ora Romaniei.
2. Reluare ora cu ora pe 70 de zile, pornind ca in productie (prima verificare = "pornirea"): ce trimite modulul
   trebuie sa fie exact ce spun definitiile (calcul independent) si exact evenimentele numarate de backtest (bt_cross),
   fiecare o singura data, la prima verificare dupa inchiderea lumanarii.
3. Reguli de trimitere, prima pornire, verificari rare (ca pe GitHub), esec Telegram, mesaje-lista, API fals,
   bucla de pe server, --replay.
"""
import bisect
import importlib
import io
import json
import math
import os
import random
import statistics
import sys
import tempfile
import time
from contextlib import redirect_stdout

REPO = os.environ.get("REPO") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ["BT_DAYS"] = "110"
os.environ.pop("TELEGRAM_TOKEN", None)
os.environ.pop("GITHUB_ACTIONS", None)
sys.path.insert(0, os.path.join(REPO, "alerts"))
sys.path.insert(0, os.path.join(REPO, "backtest"))
import check  # noqa: E402
import scan  # noqa: E402
import trend  # noqa: E402
import bt_cross  # noqa: E402

H = 3600
END = int(time.time()) // H * H  # ultima ora inchisa se termina aici
DAYS = 110
fails = []


def ok(cond, label, detail=""):
    print(("  ok   " if cond else "  FAIL ") + label + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        fails.append(label)


def make(seed):
    rnd = random.Random(seed)
    n = DAYS * 24
    p, out, drift = 1.0 + rnd.random() * 5, [], 0.0
    for k in range(n):
        t = END - (n - k) * H
        if rnd.random() < 0.006:
            drift = rnd.choice([-0.003, -0.0015, 0.0, 0.002, 0.004])
        shock, vol = rnd.gauss(drift, 0.009), 3e5 * (0.4 + rnd.random())
        if rnd.random() < 0.006:
            shock += rnd.choice([0.07, 0.11, 0.16, -0.08, -0.12])
            vol *= rnd.choice([2, 5, 9])
        o = p
        c = max(1e-9, p * math.exp(shock))
        out.append((t, o, max(o, c) * (1 + abs(rnd.gauss(0, 0.003))), min(o, c) * (1 - abs(rnd.gauss(0, 0.003))), c, vol))
        p = c
    return out


COINS = ["BTC_USDT", "AAA_USDT", "BBB_USDT", "CCC_USDT", "DDD_USDT", "EEE_USDT", "FFF_USDT", "GGG_USDT", "WWW_USDT"]
DATA = {cn: make(1000 + i) for i, cn in enumerate(COINS)}
TIMES = {cn: [r[0] for r in rows] for cn, rows in DATA.items()}
WATCH = ["WWW_USDT"]
scan.crypto_contracts = lambda: set(COINS)
TICKERS = {cn: {"last": 1.0, "ch": 0.0, "qv": 1e7 + i} for i, cn in enumerate(COINS)}
calls = {"n": 0}


def daily(rows):
    g = {}
    for r in rows:
        k = r[0] - r[0] % 86400
        b = g.setdefault(k, [k, r[1], r[2], r[3], r[4], 0.0])
        b[2], b[3], b[4], b[5] = max(b[2], r[2]), min(b[3], r[3]), r[4], b[5] + r[5]
    return [tuple(g[k]) for k in sorted(g)]


def fetcher_at(now):
    """Ce ar raspunde exchange-ul la momentul now: ultimele lumanari, inclusiv cea in formare (care NU trebuie folosita)."""
    def f(cn, interval, limit):
        calls["n"] += 1
        j = bisect.bisect_right(TIMES[cn], now)  # randurile cu t <= now; ultimul e in formare
        rows = DATA[cn][:j]
        if interval == "1d":
            rows = daily(rows)
        return rows[-limit:]
    return f


# setarile comparate cu backtest-ul: 4h cu filtru MA200, prag 5% pentru toate monedele
CFG = {"min_quote_volume": 3e6, "trend": {"watchlist": WATCH, "cross_intervals": ["4h"], "cross_filter": "ma200", "spike_min_pct": 5.0}}
CFG_DEF = {"min_quote_volume": 3e6, "trend": {"watchlist": WATCH}}  # setarile implicite
EMPTY = lambda: {"sent": {}, "open": {}, "init": 1}  # noqa: E731  (stare de dupa pornire)

# ---------- 1. bucati mici ----------
print("1. Bucăți mici")
rows = [(t, 1, 2, 0.5, 1 + (t // H) % 7, 10.0) for t in range(0, 20 * H, H)]
agg = trend.aggregate(rows, 4 * H, now=18 * H + 5)
ok([a[0] for a in agg] == [0, 4 * H, 8 * H, 12 * H], "agregare 4h: doar lumânări închise", str([a[0] // H for a in agg]))
ok(all(a[4] == rows[a[0] // H + 3][4] and a[5] == 40.0 and a[1] == 1 for a in agg), "agregare 4h: închidere = ultima oră, volum = suma")
gap = [r for r in rows if r[0] != 7 * H]
ok(trend.aggregate(gap, 4 * H, now=18 * H)[1][4] == rows[6][4], "agregare 4h: oră lipsă -> închiderea ultimei ore existente")
ok(trend.cross_at([1, 1, 2], [1, 1, 1], 2) == 1 and trend.cross_at([1, 1, 0.5], [1, 1, 1], 2) == -1 and trend.cross_at([2, 2, 2], [1, 1, 1], 2) == 0, "încrucișare: sus / jos / nimic")
ok(trend.cross_at([None, 2], [1, 1], 1) == 0, "încrucișare: fără medie -> nimic")
ok(trend.ro_time(1796626800) == "07.12 09:00" and trend.ro_time(1783335600) == "06.07 14:00", "ora României iarna/vara", trend.ro_time(1796626800) + " | " + trend.ro_time(1783335600))
_fb = lambda ts: time.strftime("%d.%m %H:%M", time.gmtime(ts + (3 if trend._eu_summer(ts) else 2) * H))  # noqa: E731
ok(all(trend.ro_time(ts) == _fb(ts) for ts in range(1767225600, 1767225600 + 3 * 365 * 86400, 1800)), "ora României: varianta de rezervă (fără zoneinfo) = zoneinfo, 2026–2028")
ok(trend.dur(61 * 60) == "61 min" and trend.dur(5 * H) == "5h", "durate")
ok([trend.n_txt(n, "monede") for n in (5, 19, 20, 62, 101, 119, 120)] == ["5 monede", "19 monede", "20 de monede", "62 de monede", "101 monede", "119 monede", "120 de monede"] and trend.n_txt(1, "lumânări", "o lumânare") == "o lumânare", "numere românești: «62 de monede», «o lumânare»")
base = [(k * H, 1, 1, 1, 1.0 + 0.001 * (k % 3), 100.0) for k in range(60)]
sp = base[:-1] + [(59 * H, 1, 1, 1, base[-2][4] * 1.08, 500.0)]
tc = trend.settings({})
e = trend.spike_event(sp, 60 * H + 61, tc)
ok(e and e["kind"] == "PUMP" and abs(e["pct"] - 8) < 1e-6 and abs(e["vx"] - 5) < 1e-9, "creștere bruscă: +8% cu volum 5×")
ok(trend.spike_event(base[:-1] + [(59 * H, 1, 1, 1, base[-2][4] * 1.08, 250.0)], 60 * H + 61, tc) is None, "creștere fără volum (2,5×) -> nimic")
ok(trend.spike_event(base[:-1] + [(59 * H, 1, 1, 1, base[-2][4] * 1.04, 900.0)], 60 * H + 61, tc) is None, "creștere sub 5% -> nimic")
ok(trend.spike_event(sp, 60 * H + 3 * H, tc) is None, "creștere mai veche de 2 ore -> nimic")
wild = [(k * H, 1, 1, 1, 1.0 * (1.03 if k % 2 else 1.0), 100.0) for k in range(59)]
ok(trend.spike_event(wild + [(59 * H, 1, 1, 1, wild[-1][4] * 1.08, 500.0)], 60 * H + 61, tc) is None, "monedă care se mișcă mereu 3%/h: +8% nu e „brusc”")
dump = base[:-1] + [(59 * H, 1, 1, 1, base[-2][4] * 0.9, 500.0)]
e = trend.spike_event(dump, 60 * H + 61, tc)
ok(e and e["kind"] == "DUMP" and trend.spike_event(dump, 60 * H + 61, tc, 8.0, allow_down=False) is None, "scădere bruscă: recunoscută, dar ignorată unde nu se cere")
two = base[:-2] + [(58 * H, 1, 1, 1, base[-3][4] * 1.09, 500.0), (59 * H, 1, 1, 1, base[-3][4] * 1.09 * 1.06, 900.0)]
e_all, e_w = trend.spike_event(two, 60 * H + 61, tc, 8.0), trend.spike_event(two, 60 * H + 61, tc, 5.0)
ok(e_all and e_all["t"] == 58 * H and e_w and e_w["t"] == 59 * H, "două creșteri la rând (+9%, apoi +6%): pragul de 8% o vede pe prima, cel de 5% pe ultima")
ok(trend.per_tf({"4h": "a"}, "4h") == "a" and trend.per_tf({"4h": "a"}, "1d", "z") == "z" and trend.per_tf("x", "1d") == "x", "setări pe interval: dicționar sau o singură valoare")

# ---------- 2. reluare ora cu ora ----------
print("2. Reluare oră cu oră (4h cu filtru MA200, prag 5%)")


def naive_sma(a, n, i):
    return sum(a[i - n + 1:i + 1]) / n if i >= n - 1 else None


def raw_crosses(candles, step):
    """Toate incrucisarile, direct din definitie: [(momentul inchiderii, fel, pret peste MA200)]."""
    c = [x[4] for x in candles]
    out = []
    for i in range(1, len(candles)):
        a0, b0, a1, b1 = naive_sma(c, 20, i - 1), naive_sma(c, 50, i - 1), naive_sma(c, 20, i), naive_sma(c, 50, i)
        if None in (a0, b0, a1, b1):
            continue
        m200 = naive_sma(c, 200, i)
        if a0 <= b0 and a1 > b1:
            out.append((candles[i][0] + step, "UP", m200 is not None and c[i] > m200))
        elif a0 >= b0 and a1 < b1:
            out.append((candles[i][0] + step, "DOWN", None))
    return out


def raw_all(cn):
    rows = DATA[cn]
    b = {}
    for r in rows:
        b.setdefault(r[0] - r[0] % (4 * H), []).append(r)
    c4 = [(k, 0, 0, 0, b[k][-1][4]) for k in sorted(b) if k + 4 * H <= END]
    d1 = [x for x in daily(rows) if x[0] + 86400 <= END]
    spikes = []
    c, q, t = [r[4] for r in rows], [r[5] for r in rows], [r[0] for r in rows]
    for i in range(49, len(rows)):
        r = (c[i] / c[i - 1] - 1) * 100
        usual = statistics.median([abs(c[k] / c[k - 1] - 1) * 100 for k in range(i - 48, i)])
        if abs(r) >= 5 and abs(r) >= 4 * usual and q[i] >= 3 * sum(q[i - 24:i]) / 24:
            spikes.append((t[i] + H, "PUMP" if r > 0 else "DUMP", abs(r)))
    return {"4h": raw_crosses(c4, 4 * H), "1d": raw_crosses(d1, 86400), "spikes": spikes}


RAW = {cn: raw_all(cn) for cn in COINS}


def oracle_cross(cn, tf, start, window_h, filt, down_mode):
    """Ce trebuie trimis dupa pornirea de la `start`: {(moneda, fel, inchidere)}. La pornire, cea mai recenta
    incrucisare din fereastra e doar tinuta minte (intra in mesajul de pornire)."""
    w, first_now, out, open_ = cn in WATCH, start + 61, set(), False
    pre = [x for x in RAW[cn][tf] if x[0] <= start and first_now - x[0] < window_h * H]
    if pre and pre[-1][1] == "UP" and (filt == "none" or pre[-1][2] or w):
        open_ = True
    for T, kind, above in RAW[cn][tf]:
        if T <= start:
            continue
        if kind == "UP":
            if filt == "none" or above or w:
                out.add((cn, "UP", T))
                open_ = True
        elif w or down_mode == "all" or (down_mode == "open" and open_):
            out.add((cn, "DOWN", T))
            open_ = False
    return out


def oracle_spike(cn, start, thr_all, thr_watch):
    w = cn in WATCH
    elig = [(T, k) for T, k, size in RAW[cn]["spikes"] if size >= (thr_watch if w else thr_all) and (k == "PUMP" or w)]
    last, out = {}, set()
    pre = [x for x in elig if start - H <= x[0] <= start]
    if pre:
        last[pre[-1][1]] = pre[-1][0]
    for T, k in elig:
        if T > start and T - last.get(k, -10 ** 12) >= 6 * H:
            last[k] = T
            out.add((cn, k, T))
    return out


START = END - 70 * 86400  # inainte e incalzirea pentru MA200 pe 4h
orig_mark = trend.mark
NOWBOX = [0]


def run(cfg, start=START, step=H, offset=61):
    """Porneste de la zero, ca in productie. Intoarce (stare, semnale trimise, semnale tinute minte la pornire, texte, mesaj de pornire).
    Un semnal = (moneda, fel, interval, inchidere, momentul trimiterii)."""
    st, marked, texts = {"sent": {}, "open": {}}, [], []
    trend.mark = lambda s, cn, key, ev: (marked.append((cn, ev["kind"], ev["tf"], ev["close_t"], NOWBOX[0])), orig_mark(s, cn, key, ev))
    for hb in range(start, END + 1, step):
        NOWBOX[0] = hb + offset
        out = trend.scan_once(cfg, st, now=hb + offset, fetcher=fetcher_at(hb + offset), send=lambda text: texts.append(text) or True, tickers=TICKERS)
        assert not out["errors"], out["errors"]
    trend.mark = orig_mark
    first = start + offset
    return st, [m for m in marked if m[4] > first], [m for m in marked if m[4] == first], texts[1:], texts[0]


t0 = time.time()
state, marked, primed, sent_log, hello0 = run(CFG)
print(f"  {len(range(START, END + 1, H))} verificări, {len(sent_log)} mesaje, {calls['n']} cereri, {time.time() - t0:.1f}s")
ok(hello0.startswith("✅ Semnale Trend active (server). Urmăresc 9 monede") and "WWW:" in hello0, "prima verificare trimite doar mesajul de pornire")
ok(all(T <= START for _, _, _, T, _ in primed) and all(T > START for _, _, _, T, _ in marked), "semnalele dinaintea pornirii nu se trimit ca alerte")

exp_cross = set().union(*[oracle_cross(cn, "4h", START, 24, "ma200", "open") for cn in COINS])
exp_spike = set().union(*[oracle_spike(cn, START, 5, 5) for cn in COINS])
got_cross = {(cn, k, T) for cn, k, tf, T, _ in marked if k in ("UP", "DOWN")}
got_spike = {(cn, k, T) for cn, k, tf, T, _ in marked if k in ("PUMP", "DUMP")}
n_up, n_dn = sum(1 for x in exp_cross if x[1] == "UP"), sum(1 for x in exp_cross if x[1] == "DOWN")
ok(got_cross == exp_cross and n_up >= 10 and n_dn >= 5, f"încrucișări trimise = așteptate ({n_up} în sus, {n_dn} în jos)", f"lipsă {sorted(exp_cross - got_cross)[:3]} în plus {sorted(got_cross - exp_cross)[:3]}")
ok(got_spike == exp_spike and len(exp_spike) >= 10, f"mișcări bruște trimise = așteptate ({len(exp_spike)})", f"lipsă {sorted(exp_spike - got_spike)[:3]} în plus {sorted(got_spike - exp_spike)[:3]}")
ok(len(marked + primed) == len(set(m[:4] for m in marked + primed)), "fiecare semnal o singură dată")
ok(all(now == T + 61 for _, _, _, T, now in marked), "fiecare semnal la prima verificare după închiderea lumânării")
ok(any(k == "DUMP" for _, k, _ in exp_spike) and all(cn in WATCH for cn, k, _ in got_spike if k == "DUMP"), "scăderi bruște doar pentru watchlist")
nonwatch_down = [m for m in marked if m[1] == "DOWN" and m[0] not in WATCH]
ok(len(nonwatch_down) >= 3, f"încheieri de semnal și pentru monede din afara watchlist-ului ({len(nonwatch_down)})")
ok(sum(t.count("•") for t in sent_log if t.startswith("📉 Semnal")) == len(nonwatch_down), "încheierile vin ca mesaj scurt, cu rezultatul semnalului")

# paritate cu backtest-ul (aceleasi evenimente ca in raport)
bt_cross.MINVOL = 0
bt_events = []
orig_rec = bt_cross.Coin.rec


def rec(self, acc, T):
    bt_events.append((id(acc), self.cn, T))
    orig_rec(self, acc, T)


bt_cross.Coin.rec = rec
S, trades = {}, {}
for cn in COINS:
    bt_cross.process(cn, DATA[cn], S, trades)
bt_cross.Coin.rec = orig_rec
ids = {id(a): k for k, a in S.items()}


def bt(*key, after=START):
    return {(cn, T) for i, cn, T in bt_events if ids[i] == key and T > after}


got_up = {(cn, T) for cn, k, T in got_cross if k == "UP"}
my_up = {x for x in got_up if x[0] not in WATCH or x in bt("up", "4h", "peste MA200")}
watch_extra = {x for x in got_up if x[0] in WATCH} - bt("up", "4h", "peste MA200")
ok(bt("up", "4h", "peste MA200") == my_up and len(my_up) >= 8, f"backtest „peste MA200” pe 4h = alertele trimise ({len(my_up)}; watchlist are {len(watch_extra)} în plus, sub MA200)", f"{sorted(bt('up', '4h', 'peste MA200') ^ my_up)[:4]}")
clean = [cn for cn in COINS if not any(k == "PUMP" and START - 6 * H <= T <= START for T, k, _ in RAW[cn]["spikes"])]
bt_sp = {x for x in bt("spike", "1h", "≥ 5% și ≥ 4× mișcarea obișnuită a monedei") if x[0] in clean}
my_pump = {(cn, T) for cn, k, T in got_spike if k == "PUMP" and cn in clean}
ok(bt_sp == my_pump and len(bt_sp) >= 8 and len(clean) >= 6, f"backtest „creștere bruscă” = alertele trimise ({len(bt_sp)}, pe {len(clean)} monede)", f"{sorted(bt_sp ^ my_pump)[:4]}")
ok(json.loads(json.dumps(state)) == state and state.get("init"), "starea se poate salva ca JSON")

print("2b. Setările implicite (4h + zilnic, fără filtru, 8% / 5% watchlist)")
st_d, marked_d, primed_d, texts_d, hello_d = run(CFG_DEF)
exp4 = set().union(*[oracle_cross(cn, "4h", START, 24, "none", "open") for cn in COINS])
got4 = {(cn, k, T) for cn, k, tf, T, _ in marked_d if tf == "4h"}
ok(got4 == exp4, f"4h: toate încrucișările în sus + încheierile lor ({sum(1 for x in exp4 if x[1] == 'UP')} + {sum(1 for x in exp4 if x[1] == 'DOWN')})", f"{sorted(got4 ^ exp4)[:4]}")
ok({(cn, T) for cn, k, T in got4 if k == "UP"} == bt("up", "4h", "toate"), "4h în sus = „toate” din backtest")
ok({(cn, T) for cn, k, T in got4 if k == "DOWN"} <= bt("dn", "4h", "toate"), "4h în jos: o parte din cele din backtest (doar încheieri și watchlist)")
exp1 = set().union(*[oracle_cross(cn, "1d", START, 36, "none", "all") for cn in COINS])
got1 = {(cn, k, T) for cn, k, tf, T, _ in marked_d if tf == "1d"}
ok(got1 == exp1 and len(exp1) >= 4 and {k for _, k, _ in exp1} == {"UP", "DOWN"}, f"zilnic: toate încrucișările, în ambele sensuri, pentru toate monedele ({len(exp1)})", f"{sorted(got1 ^ exp1)[:4]}")
ok({(cn, T) for cn, k, T in got1 if k == "UP"} == bt("up", "1d", "toate") and {(cn, T) for cn, k, T in got1 if k == "DOWN"} == bt("dn", "1d", "toate"), "zilnic = aceleași evenimente ca în backtest")
ok(all(now == T + 61 for _, _, _, T, now in marked_d), "fiecare semnal la prima verificare după închidere (zilnic: după miezul nopții UTC)")
exp_sp = set().union(*[oracle_spike(cn, START, 8, 5) for cn in COINS])
got_sp = {(cn, k, T) for cn, k, tf, T, _ in marked_d if k in ("PUMP", "DUMP")}
ok(got_sp == exp_sp and any(cn in WATCH for cn, _, _ in exp_sp) and len(exp_sp) < len(exp_spike), f"mișcări bruște: prag 8% pentru piață, 5% pentru watchlist ({len(exp_sp)})", f"{sorted(got_sp ^ exp_sp)[:4]}")
ok(len(marked_d + primed_d) == len(set(m[:4] for m in marked_d + primed_d)), "fiecare semnal o singură dată")
ok(all(len(t) < 4000 for t in texts_d + sent_log + [hello0, hello_d]), "niciun mesaj peste limita Telegram")
ok(all(not t.startswith("✅") for t in texts_d + sent_log), "mesajul de pornire nu se repetă")

# ---------- 3. cazuri speciale ----------
print("3. Cazuri speciale")
n0 = len(sent_log)
trend.scan_once(CFG, state, now=END + 61, fetcher=fetcher_at(END + 61), send=lambda text: sent_log.append(text) or True, tickers=TICKERS)
ok(len(sent_log) == n0, "a doua verificare în aceeași oră nu trimite nimic")

# prima pornire: semnalele recente intra in mesajul de pornire, nu vin ca un val de alerte
T_up = min(T for cn, k, T in exp4 if k == "UP" and cn not in WATCH)
st_f, got_f = {"sent": {}, "open": {}}, []
r_fail = trend.scan_once(CFG_DEF, st_f, now=T_up + 2 * H + 61, fetcher=fetcher_at(T_up + 2 * H + 61), send=lambda text: False, tickers=TICKERS)
ok(r_fail["failed"] == 1 and st_f == {"sent": {}, "open": {}}, "prima pornire cu Telegram căzut: nimic ținut minte, se reia")
r_f = trend.scan_once(CFG_DEF, st_f, now=T_up + 2 * H + 61, fetcher=fetcher_at(T_up + 2 * H + 61), send=lambda text: got_f.append(text) or True, tickers=TICKERS)
ok(len(got_f) == 1 and "Semnale apărute deja în ultimele ore" in got_f[0] and "📈 MA20 peste MA50, 4h:" in got_f[0] and st_f.get("init") and any(k.endswith(":4h:UP") for k in st_f["sent"]) and st_f["open"], "prima pornire: un singur mesaj, cu semnalele recente pe scurt", got_f[0] if got_f else "")
again = []
trend.scan_once(CFG_DEF, st_f, now=T_up + 3 * H + 61, fetcher=fetcher_at(T_up + 3 * H + 61), send=lambda text: again.append(text) or True, tickers=TICKERS)
ok(not any("MA20 a trecut peste MA50" in t and "4h" in t for t in again) and not any(t.startswith("✅") for t in again), "…iar la verificarea următoare nu se mai trimit")

# verificari rare, ca pe GitHub (o data la 7 ore): incrucisarile ajung o singura data, cu varsta; cresterile vechi se pierd
st2, marked2, primed2, texts2, _ = run(CFG, step=7 * H, offset=1000)
up2 = {(cn, T) for cn, k, tf, T, _ in marked2 + primed2 if k == "UP"}
all_up = {(cn, T) for cn in COINS for T, k, above in RAW[cn]["4h"] if k == "UP" and (above or cn in WATCH) and T > START - 24 * H}
ok(len(marked2 + primed2) == len(set(m[:4] for m in marked2 + primed2)), "verificări rare: fără dubluri")
ok(up2 <= all_up and len(up2) >= 0.8 * len(all_up), f"verificări rare: {len(up2)} din {len(all_up)} încrucișări în sus ajung totuși")
ok(all(now - T <= 24 * H for _, k, _, T, now in marked2 if k in ("UP", "DOWN")), "verificări rare: nicio încrucișare mai veche de 24h")
ok(all(now - T <= 2 * H for _, k, _, T, now in marked2 if k in ("PUMP", "DUMP")), "verificări rare: nicio creștere bruscă mai veche de 2h")
ok(any("(acum " in t and "De atunci: preț" in t for t in texts2), "alertă întârziată: spune de când e și unde e prețul acum")

# Telegram cade: semnalul nu se pierde, se trimite la verificarea urmatoare
T = min(m[3] for m in marked if m[1] == "UP")
st3 = EMPTY()
r1 = trend.scan_once(CFG, st3, now=T + 61, fetcher=fetcher_at(T + 61), send=lambda text: False, tickers=TICKERS)
ok(r1["failed"] >= 1 and not st3["sent"] and not st3["open"], "Telegram căzut: nimic marcat ca trimis")
got = []
r2 = trend.scan_once(CFG, st3, now=T + H + 61, fetcher=fetcher_at(T + H + 61), send=lambda text: got.append(text) or True, tickers=TICKERS)
ok(r2["sent"] >= 1 and any("MA20 a trecut peste MA50" in g for g in got), "Telegram revenit: semnalul e trimis la următoarea verificare")


def ev_up(t, above=True, tf="4h", kind="UP"):
    return {"kind": kind, "tf": tf, "t": t, "close_t": t + trend.STEP[tf], "price": 1.234, "ma20": 1.2, "ma50": 1.19, "ma200": 1.0 if above else 1.5, "above200": above, "ma50_rising": True, "last_price": 1.3}


def ev_pump(t, pct):
    return {"kind": "PUMP" if pct > 0 else "DUMP", "tf": "1h", "t": t, "close_t": t + H, "pct": pct, "vx": 4.2, "usual": 0.9, "price": 0.0599, "last_price": 0.06}


def picks(events, st=None, cfg=None, watch=()):
    st, out = st or EMPTY(), []
    for cn, ev in events:
        out += [(cn, key, e) for key, e in trend.decide({"contract": cn, "events": [ev], "views": {}}, st, trend.settings(cfg or {}), set(watch))]
    return out


tb = 1796616000  # 2026-12-07 04:00 UTC
now4 = tb + 4 * H + 61
m = trend.build_messages(picks([(f"C{i}_USDT", ev_up(tb, i % 2 == 0)) for i in range(5)]), trend.settings({}), now4, qv={f"C{i}_USDT": 10 + i for i in range(5)})
ok(len(m) == 1 and len(m[0][1]) == 5 and m[0][0].count("•") == 5 and "la 5 monede" in m[0][0], "5 încrucișări deodată -> un singur mesaj cu listă")
ok([ln.split()[1] for ln in m[0][0].split("\n") if ln.startswith("•")] == ["C4", "C3", "C2", "C1", "C0"], "lista e în ordinea volumului")
m1 = trend.build_messages(picks([("C0_USDT", ev_up(tb))]), trend.settings({}), now4)
ok(len(m1) == 1 and m1[0][0].startswith("📈 Trend: C0 – MA20 a trecut peste MA50 (4h") and m1[0][2] is True, "o singură încrucișare -> mesaj întreg, fără sunet (nu e în watchlist)")
m2 = trend.build_messages(picks([("C0_USDT", ev_up(tb)), ("C1_USDT", ev_up(tb))]), trend.settings({}), now4)
ok(len(m2) == 1 and "la 2 monede" in m2[0][0], "două pe aceeași lumânare -> o listă")
mw = trend.build_messages(picks([("C0_USDT", ev_up(tb)), ("C1_USDT", ev_up(tb)), ("W_USDT", ev_up(tb))], watch={"W_USDT"}), trend.settings({}), now4)
ok(len(mw) == 2 and mw[0][0].startswith("📈 Trend: W –") and mw[0][2] is False and "la 2 monede" in mw[1][0] and mw[1][2] is True, "moneda din watchlist are mereu mesajul ei, cu sunet; restul vin în listă, fără sunet")
ms = trend.build_messages(picks([("C0_USDT", ev_up(tb))]), trend.settings({"trend": {"sound": {"cross_market": True}}}), now4)
mdw = trend.build_messages(picks([("W_USDT", ev_up(tb, tf="1d"))], watch={"W_USDT"}), trend.settings({}), tb + 86400 + 61)
ok(ms[0][2] is False and mdw[0][2] is True and trend.is_silent(trend.settings({"trend": {"sound": {"spike": False}}}), "PUMP", "1h"), "sunetul se poate schimba din setări; zilnicul e fără sunet și pentru watchlist")
md = trend.build_messages(picks([("C0_USDT", ev_up(tb, tf="1d")), ("C1_USDT", ev_up(tb, tf="1d", kind="DOWN")), ("C2_USDT", ev_up(tb, tf="1d", kind="DOWN"))]), trend.settings({}), tb + 86400 + 61)
ok(len(md) == 2 and all(x[2] is True for x in md) and any("la 2 monede (zilnic" in x[0] for x in md), "pe zilnic: mesajele vin fără sunet")
mpu = trend.build_messages(picks([("C0_USDT", ev_pump(tb, 9.0))]), trend.settings({}), tb + H + 61)
ok(len(mpu) == 1 and mpu[0][2] is False and "Reper din test" in mpu[0][0], "creșterea bruscă vine cu sunet și cu reperul din test")
mb1 = trend.build_messages(picks([("C0_USDT", ev_pump(tb, 9.0))]), trend.settings({}), tb + H + 61, btc=(tb, -2.0))
mb2 = trend.build_messages(picks([("C0_USDT", ev_pump(tb, 9.0))]), trend.settings({}), tb + 2 * H + 61, btc=(tb + H, -2.0))
mb3 = trend.build_messages(picks([("C0_USDT", ev_pump(tb, 9.0))]), trend.settings({}), tb + H + 61, btc=(tb, 0.4))
ok("BTC în aceeași oră: -2.0%" in mb1[0][0] and "BTC" not in mb2[0][0] and "BTC" not in mb3[0][0], "nota despre BTC apare doar pentru aceeași oră și doar la mișcări mari")
mp = trend.build_messages(picks([(f"P{i}_USDT", ev_pump(tb, 8 + i)) for i in range(20)]), trend.settings({}), tb + H + 61, btc=(tb, 2.4))
ok(len(mp) == 1 and mp[0][0].count("•") == 15 and "și încă 5" in mp[0][0] and "BTC în aceeași oră: +2.4%" in mp[0][0] and "la 20 de monede" in mp[0][0] and len(mp[0][0]) < 4000, "20 de creșteri -> listă scurtată, cu nota despre BTC")

ok(picks([("X_USDT", ev_up(tb, False))], cfg={"trend": {"cross_filter": "ma200"}}) == [], "filtru MA200: sub MA200, în afara watchlist-ului -> nu se trimite")
ok(len(picks([("X_USDT", ev_up(tb, False))], cfg={"trend": {"cross_filter": "ma200"}}, watch={"X_USDT"})) == 1, "filtru MA200: sub MA200, dar în watchlist -> se trimite")
ok(len(picks([("X_USDT", ev_up(tb, False))])) == 1, "fără filtru (implicit): se trimite, cu avertisment despre MA200")
e2 = dict(ev_up(tb), ma50_rising=False)
ok(picks([("X_USDT", e2)], cfg={"trend": {"cross_filter": {"4h": "ma200_rising"}}}) == [], "filtru „ma200_rising” doar pe 4h: MA50 nu urcă -> nu se trimite")
ok(len(picks([("X_USDT", dict(e2, tf="1d"))], cfg={"trend": {"cross_filter": {"4h": "ma200_rising"}}})) == 1, "…iar pe zilnic, fără filtru setat, se trimite")
dn4h, dn1d = ev_up(tb, kind="DOWN"), ev_up(tb, tf="1d", kind="DOWN")
ok(picks([("X_USDT", dn4h)]) == [] and len(picks([("X_USDT", dn1d)])) == 1, "în jos: pe 4h nu pentru orice monedă, pe zilnic da")
st_open = {"sent": {}, "open": {"X_USDT:4h": {"t": tb - 86400, "p": 1.0}}, "init": 1}
p_open = picks([("X_USDT", dn4h)], st=st_open)
ok(len(p_open) == 1 and p_open[0][2]["since"]["p"] == 1.0, "în jos pe 4h: da, dacă semnalul în sus a fost anunțat")
mc = trend.build_messages(p_open + picks([("Y_USDT", dn4h)], st={"sent": {}, "open": {"Y_USDT:4h": {"t": tb - 2 * 86400, "p": 2.0}}}), trend.settings({}), now4)
ok(len(mc) == 1 and mc[0][2] is True and mc[0][0].startswith("📉 Semnale încheiate (4h)") and "1.0000 → 1.2340 (+23.4%)" in mc[0][0] and "(-38.3%)" in mc[0][0], "două încheieri -> un mesaj scurt cu rezultatele, fără sunet", mc[0][0])
ok(picks([("X_USDT", dn4h)], cfg={"trend": {"down_alerts": "watch"}}, st=st_open) == [], "în jos „watch”: nici măcar încheierile")
ok(picks([("X_USDT", ev_pump(tb, 7.0))]) == [] and len(picks([("X_USDT", ev_pump(tb, 7.0))], watch={"X_USDT"})) == 1 and len(picks([("X_USDT", ev_pump(tb, 8.5))])) == 1, "creștere de 7%: doar pentru watchlist; de 8,5%: pentru toate")
ok(picks([("X_USDT", ev_pump(tb, -9.0))]) == [] and len(picks([("X_USDT", ev_pump(tb, -9.0))], watch={"X_USDT"})) == 1, "scădere bruscă: doar pentru watchlist")
ok(picks([("X_USDT", ev_pump(tb, 9.0))], st={"sent": {"X_USDT:1h:PUMP": tb - 5 * H}, "open": {}}) == [] and len(picks([("X_USDT", ev_pump(tb, 9.0))], st={"sent": {"X_USDT:1h:PUMP": tb - 6 * H}, "open": {}})) == 1, "pauză de 6 ore între două alerte de creștere pe aceeași monedă")
ok(picks([("X_USDT", ev_up(tb))], st={"sent": {"X_USDT:4h:UP": tb}, "open": {}}) == [], "încrucișare deja trimisă -> nu se repetă")
old1d = trend.cross_event([(k * 86400, 1, 1, 1, (2.0 if k < 30 else 1.0) if k < 59 else 30.0, 1.0) for k in range(60)], "1d", 60 * 86400 + 37 * H, 36)
new1d = trend.cross_event([(k * 86400, 1, 1, 1, (2.0 if k < 30 else 1.0) if k < 59 else 30.0, 1.0) for k in range(60)], "1d", 60 * 86400 + 35 * H, 36)
ok(old1d is None and new1d and new1d["kind"] == "UP", "zilnic: încrucișare de acum 35h se anunță, de acum 37h nu")
st_m = {"sent": {}, "open": {"AAA_USDT:4h": {"t": END - 9 * 86400, "p": 1.0}, "ZZZ_USDT:4h": {"t": END - 200 * 86400, "p": 1.0}}, "init": 1}
res_m = [{"contract": "AAA_USDT", "events": [], "views": {"4h": {"up": False, "price": 1, "ma20": 1, "ma50": 2, "ma200": None, "since": 30}}}]
trend.dispatch(res_m, st_m, trend.settings({}), [], END, send=lambda t: True)
ok(st_m["open"] == {}, "semnal anunțat a cărui încheiere a fost ratată (și cele foarte vechi) -> uitat, fără mesaj")

# fara sunet: ajunge pana in cererea catre Telegram
import urllib.parse
import urllib.request
seen = []


class FakeResp:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


real_open = urllib.request.urlopen
urllib.request.urlopen = lambda req, timeout=0: (seen.append(dict(urllib.parse.parse_qsl(req.data.decode()))), FakeResp())[1]
os.environ["TELEGRAM_TOKEN"], os.environ["TELEGRAM_CHAT_ID"] = "123:TEST", "42"
st_s = {"sent": {}, "open": {"X_USDT:4h": {"t": tb - 86400, "p": 1.0}}, "init": 1}
res_s = [{"contract": "X_USDT", "events": [dn4h], "views": {}}, {"contract": "Y_USDT", "events": [ev_up(tb)], "views": {}}]
o_s = trend.dispatch(res_s, st_s, trend.settings({}), ["Y_USDT"], now4)
urllib.request.urlopen = real_open
os.environ.pop("TELEGRAM_TOKEN"), os.environ.pop("TELEGRAM_CHAT_ID")
ok(o_s["sent"] == 2 and len(seen) == 2 and seen[0].get("disable_notification") == "true" and seen[0]["text"].startswith("📉 Semnal încheiat") and "disable_notification" not in seen[1] and seen[1]["chat_id"] == "42" and "Y_USDT:4h:UP" in st_s["sent"] and not st_s["open"].get("X_USDT:4h"), "încheierea pleacă spre Telegram fără sunet, semnalul monedei din watchlist cu sunet", str(seen)[:300])

# intervalul 1h si starea
cfg2 = {"min_quote_volume": 3e6, "trend": {"watchlist": WATCH, "cross_intervals": ["1h", "1d"]}}
buf = io.StringIO()
with redirect_stdout(buf):
    o = trend.scan_once(cfg2, EMPTY(), now=END + 61, dry=True, fetcher=fetcher_at(END + 61), send=lambda t: True, tickers=TICKERS)
ok(not o["errors"] and all(set(r["views"]) == {"1h", "1d"} and r["views"]["1h"] and r["views"]["1d"] for r in o["results"]), "intervalele 1h și zilnic se calculează")
ok(len(trend.report(o).splitlines()) == len(COINS) + 1, "raportul are o linie pe monedă")
old = trend.analyse("AAA_USDT", trend.settings({}), END + 10 * H, fetcher_at(END))
ok("date vechi" in old.get("error", ""), "date vechi de 10 ore -> nu se analizează", str(old.get("error")))
short = trend.analyse("AAA_USDT", trend.settings({}), END, lambda cn, iv, lim: DATA[cn][-30:])
ok("prea puține" in short.get("error", ""), "istoric prea scurt -> sărit")


# API fals: verifica si citirea raspunsurilor reale (texte, nu numere), universul de monede, bucla de pe server si --replay
def fake_api(now_fn):
    def get(path, params):
        if path == "/tickers":
            base = [{"contract": cn, "last": "1.0", "change_percentage": "1.5", "volume_24h_quote": str(TICKERS[cn]["qv"])} for cn in COINS]
            return base + [{"contract": "AMZN_USDT", "last": "200", "change_percentage": "0", "volume_24h_quote": "90000000"},
                           {"contract": "USDC_USDT", "last": "1", "change_percentage": "0", "volume_24h_quote": "90000000"},
                           {"contract": "LOW_USDT", "last": "1", "change_percentage": "0", "volume_24h_quote": "100000"},
                           {"contract": "BTC_USD", "last": "1", "change_percentage": "0", "volume_24h_quote": "90000000"}]
        if path == "/contracts":
            return [{"name": cn, "contract_type": "", "status": "trading", "in_delisting": False} for cn in COINS + ["USDC_USDT", "LOW_USDT"]] + [{"name": "AMZN_USDT", "contract_type": "stocks", "status": "trading"}]
        assert path == "/candlesticks" and params["interval"] in ("1h", "1d"), (path, params)
        cn = params["contract"]
        j = bisect.bisect_right(TIMES[cn], now_fn())
        rows = DATA[cn][:j]
        if params["interval"] == "1d":
            rows = daily(rows)
        return [{"t": r[0], "o": repr(r[1]), "h": repr(r[2]), "l": repr(r[3]), "c": repr(r[4]), "v": 12345, "sum": repr(r[5])} for r in reversed(rows[-int(params["limit"]):])]
    return get


importlib.reload(scan)  # scan adevarat (cu crypto_contracts nepatch-uit), ca in productie
trend.scan = scan
tmp = tempfile.mkdtemp()
os.environ["TREND_STATE"] = os.path.join(tmp, "sub", "trend_state.json")
B0 = END - 4 * H
clock = [B0 + 30.0]
hellos, scans = [], []


class Stop(Exception):
    pass


def fake_sleep(s):
    clock[0] += 20
    if clock[0] > B0 + 3 * H + 200:
        raise Stop


real = (time.time, time.sleep, check.telegram, trend.load_cfg, check.get)
orig_scan = trend.scan_once


def spy_scan(cfg, st, now=None, **kw):
    scans.append(now)
    return orig_scan(cfg, st, now, **kw)


check.get = fake_api(lambda: clock[0])
cands, watch, qv = trend.candidates(CFG_DEF, trend.settings(CFG_DEF))
ok(cands == WATCH + sorted((c for c in COINS if c not in WATCH), key=lambda c: -TICKERS[c]["qv"]) and watch == WATCH and set(qv) == set(COINS), "univers: watchlist + monede crypto lichide după volum; fără acțiuni, stablecoin, volum mic", str(cands))
one = trend.analyse("AAA_USDT", trend.settings(CFG_DEF), clock[0] + 60, trend.fetch)
ref = trend.analyse("AAA_USDT", trend.settings(CFG_DEF), clock[0] + 60, fetcher_at(clock[0] + 60))
ok(not one.get("error") and one["price"] == ref["price"] and one["views"] == ref["views"] and set(one["views"]) == {"4h", "1d"}, "citirea răspunsului de la exchange (texte, ordine inversă) dă aceleași valori")
time.time, time.sleep, trend.load_cfg, trend.scan_once = (lambda: clock[0]), fake_sleep, (lambda: CFG_DEF), spy_scan
check.telegram = lambda text, **kw: hellos.append(text) or True
buf = io.StringIO()
try:
    with redirect_stdout(buf):
        trend.loop()
except Stop:
    pass
finally:
    time.time, time.sleep, check.telegram, trend.load_cfg = real[:4]
    trend.scan_once = orig_scan
ok([int(s - B0) for s in scans] == [70, H + 70, 2 * H + 70, 3 * H + 70], "buclă: o verificare pe oră, după primul minut", str([int(s - B0) for s in scans]))
starts = [h for h in hellos if "Semnale Trend active (server)" in h]
ok(len(starts) == 1 and hellos[0] == starts[0] and "WWW:" in starts[0] and "pe 4h MA20 e" in starts[0] and "pe zilnic MA20 e" in starts[0], "buclă: un singur mesaj de pornire, cu starea watchlist-ului")
saved = json.load(open(os.environ["TREND_STATE"]))
ok(saved.get("last_scan") == B0 + 3 * H and saved.get("hello") and saved.get("init"), "buclă: starea e salvată pe disc (în folder creat la nevoie)")
ok(buf.getvalue().count("monede: 9 · erori: 0") == 4, "buclă: câte o linie de jurnal pe verificare")

# repornirea serviciului dupa 2 ore: nu mai saluta; dupa 7 ore: saluta din nou, fara lista de semnale vechi
for gap_h, expect in ((2, 0), (9, 1)):
    hellos2 = []
    clock[0] = B0 + (3 + gap_h) * H + 100

    def sleep_once(s):
        raise Stop

    time.time, time.sleep, trend.load_cfg = (lambda: clock[0]), sleep_once, (lambda: CFG_DEF)
    check.telegram = lambda text, **kw: hellos2.append(text) or True
    check.get = fake_api(lambda: min(clock[0], END + 61))
    try:
        with redirect_stdout(io.StringIO()):
            trend.loop()
    except Stop:
        pass
    finally:
        time.time, time.sleep, check.telegram, trend.load_cfg = real[:4]
    n_hello = sum(1 for h in hellos2 if h.startswith("✅"))
    ok(n_hello == expect and not any("apărute deja" in h for h in hellos2), f"buclă: repornire după {gap_h}h -> {'salută din nou, scurt' if expect else 'nu mai salută'}", str(hellos2)[:200])
os.environ.pop("TREND_STATE")

# --replay: aceleasi alerte ca reluarea pas cu pas pornita in acelasi moment
check.get = fake_api(lambda: END + 61)
buf = io.StringIO()
with redirect_stdout(buf):
    runs = trend.replay(30, [("implicit", {}), ("cu filtru", {"cross_filter": "ma200", "spike_min_pct": 5.0, "cross_intervals": ["4h"]})], cfg=CFG_DEF, end=END)
check.get = real[4]
scan.crypto_contracts = lambda: set(COINS)


def counts_of(marks):
    c = {}
    for cn, k, tf, T, now in marks:
        c[(k, tf)] = c.get((k, tf), 0) + 1
    return c


_, m30, _, t30, _ = run(CFG_DEF, start=END - 30 * 86400)
ok(runs[0][4] == counts_of(m30) and len(m30) >= 15 and [x[1] for x in runs[0][3]] == t30, f"--replay 30: aceleași alerte și aceleași mesaje ca reluarea pas cu pas ({len(m30)} semnale, {len(t30)} mesaje)", f"{runs[0][4]} vs {counts_of(m30)}")
_, m30f, _, t30f, _ = run(CFG, start=END - 30 * 86400)
ok(runs[1][4] == counts_of(m30f) and [x[1] for x in runs[1][3]] == t30f and ("UP", "1d") not in runs[1][4], f"--replay: a doua variantă (cu filtru, doar 4h) e calculată separat și corect ({len(m30f)} semnale)", f"{runs[1][4]} vs {counts_of(m30f)}")
ok("| implicit |" in buf.getvalue() and "| cu filtru |" in buf.getvalue() and "Monedele din watchlist" in buf.getvalue() and "✅ Semnale Trend active" not in buf.getvalue(), "--replay: tabel cu variantele și mesajele watchlist-ului")

print("\n--- exemple de mesaje (setările implicite) ---")
shown = set()
for text in [hello_d] + texts_d + texts2 + got_f:
    k = text.split(":")[0].split("–")[0][:22] + ("|z" if "zilnic" in text.split("\n")[0] else "") + ("|r" if "apărute deja" in text else "")
    if k not in shown:
        shown.add(k)
        print(text + "\n")
print(m[0][0] + "\n")
print(mp[0][0] + "\n")
print("\nREZULTAT:", "TOATE TESTELE AU TRECUT" if not fails else f"{len(fails)} EȘUATE: {fails}")
sys.exit(1 if fails else 0)
