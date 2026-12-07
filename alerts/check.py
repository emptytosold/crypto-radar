"""Regula MA30 pe lumanari reale de 1h de pe Gate.io Futures (USDT).

Ruleaza in GitHub Actions. Trimite pe Telegram doar semnalele NOI
(fiecare semnal o singura data pe lumanare), tinand minte in state.json.
Fara chei de exchange: foloseste doar date publice.
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
API = "https://api.gateio.ws/api/v4/futures/usdt"


def get(path, params):
    url = f"{API}{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "crypto-radar"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def sma(values, n):
    out = [None] * len(values)
    s = 0.0
    for i, v in enumerate(values):
        s += v
        if i >= n:
            s -= values[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def fmt(x):
    if x is None:
        return "–"
    if x >= 100:
        return f"{x:.2f}"
    if x >= 1:
        return f"{x:.4f}"
    if x >= 0.01:
        return f"{x:.5f}"
    return f"{x:.8f}"


def analyse(contract, rules, interval):
    raw = get("/candlesticks", {"contract": contract, "interval": interval, "limit": 200})
    candles = [{"t": int(c["t"]), "o": float(c["o"]), "h": float(c["h"]), "l": float(c["l"]), "c": float(c["c"])} for c in raw]
    candles.sort(key=lambda c: c["t"])
    step = 3600 if interval == "1h" else 0
    now = time.time()
    closed = [c for c in candles if c["t"] + step <= now]  # doar lumanari inchise
    if len(closed) < 70:
        return {"contract": contract, "error": f"prea putine lumanari ({len(closed)})"}

    c = [x["c"] for x in closed]
    lo = [x["l"] for x in closed]
    ma5, ma10, ma30, ma60 = sma(c, 5), sma(c, 10), sma(c, 30), sma(c, 60)
    i = len(c) - 1
    touch = 1 + rules["touch_pct"] / 100
    maxab = 1 + rules["max_above_ma30_pct"] / 100

    def entry(k):
        return (
            ma30[k] > ma30[k - 3]
            and min(lo[k - 3:k + 1]) <= ma30[k] * touch
            and c[k] > ma30[k] and c[k - 1] > ma30[k - 1]
            and c[k] > c[k - 1]
            and ma5[k] > ma5[k - 1]
            and c[k] <= ma30[k] * maxab
        )

    def exit_(k):
        return c[k] < ma30[k] and c[k - 1] < ma30[k - 1] and c[k - 2] >= ma30[k - 2]

    res = {
        "contract": contract,
        "candle": closed[i]["t"],
        "close": c[i], "ma5": ma5[i], "ma10": ma10[i], "ma30": ma30[i], "ma60": ma60[i],
        "signal": None,
    }
    mult = rules.get("stop_ma_mult", 0.97)
    if entry(i):
        stop = min(lo[i - 3:i + 1]) * (1 - rules["stop_buffer_pct"] / 100)
        stop = min(stop, ma30[i] * mult)
        res.update(signal="INTRARE", stop=stop, risk_pct=(c[i] - stop) / c[i] * 100)
    elif rules.get("exit_on_ma30", True) and exit_(i):
        res.update(signal="IESIRE")
    return res


def telegram(text, silent=False):
    """silent=True: mesajul ajunge fara sunet (pentru lucruri care nu sunt urgente)."""
    token, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("[telegram] secretele lipsesc, mesajul doar in log:\n" + text)
        return False
    fields = {"chat_id": chat, "text": text, "disable_web_page_preview": "true"}
    if silent:
        fields["disable_notification"] = "true"
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status == 200
    except Exception as e:  # nu oprim rularea pentru o notificare esuata
        print(f"[telegram] eroare: {e}")
        return False


TAG_NAMES = {"A": "Bază", "B": "Revenire", "V": "Volum", "P": "Parabolic"}


def TAGS_TXT(tags):
    return ", ".join(TAG_NAMES.get(t, t) for t in tags)


def message(r):
    name = r["contract"].replace("_USDT", "")
    if r["signal"] == "INTRARE":
        return (
            f"🟢 Regula MA30: {name} INTRARE (1h, Gate.io)\n"
            f"Preț {fmt(r['close'])} · MA30 {fmt(r['ma30'])}\n"
            f"Stop {fmt(r['stop'])} (−{r['risk_pct']:.1f}%)\n"
            f"MA5 {fmt(r['ma5'])} · MA10 {fmt(r['ma10'])} · MA60 {fmt(r['ma60'])}\n"
            f"Mărime: (cont × 1%) / (preț − stop). Verifică graficul în Radar. Nu e sfat financiar."
        )
    return (
        f"🔴 Regula MA30: {name} SLĂBIRE (1h, Gate.io)\n"
        f"A închis de 2 ori sub MA30 ({fmt(r['ma30'])}). Preț {fmt(r['close'])}\n"
        f"Următorul suport: MA60 {fmt(r['ma60'])}"
    )


def main():
    cfg = json.load(open(os.path.join(HERE, "config.json")))
    state_path = os.path.join(HERE, "state.json")
    try:
        state = json.load(open(state_path))
    except Exception:
        state = {}
    test = os.environ.get("TEST_MESSAGE") == "1"

    import scan
    uni, scanned = scan.universe(cfg)
    print(f"scanner: {scanned} monede analizate, {len(uni)} în listă: " + ", ".join(f"{k}[{''.join(v['tags'])}]" for k, v in uni.items()))

    lines, changed = [], False
    for contract in uni:
        try:
            r = analyse(contract, cfg["rules"], cfg["interval"])
        except Exception as e:
            print(f"{contract}: eroare la date: {e}")
            continue
        if r.get("error"):
            print(f"{contract}: {r['error']}")
            continue
        lines.append(f"{contract}: preț {fmt(r['close'])} · MA30 {fmt(r['ma30'])} · semnal {r['signal'] or '–'}")
        if r["signal"]:
            key = f"{contract}:{r['signal']}"
            if state.get(key) != r["candle"]:  # o singura alerta pe lumanare
                tags = uni[contract]["tags"]
                if telegram(message(r) + (f"\nScanner: {TAGS_TXT(tags)} ({uni[contract]['why']})" if tags else "")):
                    state[key] = r["candle"]
                    changed = True
                elif not os.environ.get("TELEGRAM_TOKEN"):
                    state[key] = r["candle"]
                    changed = True

    print("\n".join(lines) or "nicio monedă analizată")
    if test:
        telegram("✅ Radar conectat. Stare acum (1h, Gate.io):\n" + ("\n".join(lines) or "fără date"))
    if changed:
        json.dump(state, open(state_path, "w"), indent=1, sort_keys=True)
    if not lines:
        sys.exit(1)


if __name__ == "__main__":
    main()
