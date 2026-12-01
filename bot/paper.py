"""Bot de SIMULARE pe Gate.io Futures (USDT), regula MA30 pe 1h.

Nu trimite niciun ordin real si nu foloseste chei de exchange.
Sold virtual, pozitii virtuale, comisioane si alunecare simulate.
Telegram: notificari + comenzi (/status /pauza /porneste /inchide /ajutor).
"""
import csv
import json
import math
import os
import sys
import time
import traceback
import urllib.parse
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "alerts"))
import check  # noqa: E402  (aceeasi regula ca alertele)
import scan  # noqa: E402  (acelasi scanner ca in Radar)

BOT = os.path.join(ROOT, "bot")
DATA = os.environ.get("RADAR_DATA", "/var/lib/crypto-radar")
STATE = os.path.join(DATA, "paper_state.json")
TRADES = os.path.join(DATA, "paper_trades.csv")
TOKEN = os.environ.get("TELEGRAM_TOKEN")
CHAT = os.environ.get("TELEGRAM_CHAT_ID")


def log(msg):
    print(datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def tg(text):
    if not TOKEN or not CHAT:
        log("[tg] " + text.replace("\n", " | "))
        return
    data = urllib.parse.urlencode({"chat_id": CHAT, "text": text, "disable_web_page_preview": "true"}).encode()
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{TOKEN}/sendMessage", data=data, timeout=20).read()
    except Exception as e:
        log(f"[tg] eroare: {e}")


def tg_updates(offset):
    if not TOKEN:
        return [], offset
    url = f"https://api.telegram.org/bot{TOKEN}/getUpdates?" + urllib.parse.urlencode({"offset": offset, "timeout": 0})
    try:
        res = json.loads(urllib.request.urlopen(url, timeout=20).read())
    except Exception as e:
        log(f"[tg] getUpdates: {e}")
        return [], offset
    msgs = []
    for u in res.get("result", []):
        offset = max(offset, u["update_id"] + 1)
        m = u.get("message") or {}
        if str(m.get("chat", {}).get("id")) == str(CHAT) and m.get("text"):  # doar de la tine
            msgs.append(m["text"].strip().lower())
    return msgs, offset


def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def save(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def record(row):
    new = not os.path.exists(TRADES)
    with open(TRADES, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["contract", "intrare_ora", "pret_intrare", "contracte", "monede", "stop_initial", "iesire_ora", "pret_iesire", "motiv", "pnl_usdt", "sold_dupa"])
        w.writerow(row)


def contract_info(contract, cache):
    if contract not in cache:
        c = check.get(f"/contracts/{contract}", {})
        cache[contract] = {"mult": float(c["quanto_multiplier"]), "min": int(c.get("order_size_min", 1)), "lev_max": float(c.get("leverage_max", 20))}
    return cache[contract]


def last_price(contract):
    t = check.get("/tickers", {"contract": contract})
    return float(t[0]["last"])


def today():
    return datetime.now().strftime("%Y-%m-%d")


def fmt(x):
    return check.fmt(x)


def status_text(st, prices):
    lines = [f"🧪 SIMULARE · sold {st['balance']:.2f} USDT · {'PAUZĂ' if st['paused'] else 'activ'}"]
    for c, p in st["positions"].items():
        px = prices.get(c)
        pnl = (px - p["entry"]) * p["coins"] if px else 0
        lines.append(f"{c.replace('_USDT','')}: {p['contracts']} contr. ({p['coins']:g} monede) de la {fmt(p['entry'])} · acum {fmt(px)} · stop {fmt(p['stop'])} · PnL {pnl:+.2f}")
    if not st["positions"]:
        lines.append("Nicio poziție deschisă.")
    lines.append(f"Azi: {st['day_pnl']:+.2f} USDT · tranzacții închise total: {st['closed']} ({st['wins']} pe plus)")
    return "\n".join(lines)


def close(st, c, price, reason, cfg):
    p = st["positions"].pop(c)
    exit_px = price * (1 - cfg["slippage_pct"] / 100)
    fees = (p["entry"] + exit_px) * p["coins"] * cfg["fee_pct"] / 100
    pnl = (exit_px - p["entry"]) * p["coins"] - fees
    st["balance"] += pnl
    st["day_pnl"] += pnl
    st["closed"] += 1
    st["wins"] += 1 if pnl > 0 else 0
    record([c, p["opened"], p["entry"], p["contracts"], p["coins"], p["stop0"], datetime.now().isoformat(timespec="minutes"), exit_px, reason, round(pnl, 4), round(st["balance"], 4)])
    tg(f"🧪 {'✅' if pnl > 0 else '❌'} IEȘIRE {c.replace('_USDT','')} ({reason})\nIntrare {fmt(p['entry'])} → ieșire {fmt(exit_px)}\nPnL {pnl:+.2f} USDT · sold {st['balance']:.2f}")


def step(st, cfg, acfg, cache):
    rules = acfg["rules"]
    if st["day"] != today():
        st["day"], st["day_pnl"], st["halted_today"] = today(), 0.0, False

    tickers = scan.all_tickers()  # un singur apel pentru toate preturile
    prices = {k: v["last"] for k, v in tickers.items()}

    # 1) stopuri (verificate la fiecare minut, ca un stop pe exchange)
    for c in list(st["positions"]):
        px = prices.get(c)
        if px is not None and px <= st["positions"][c]["stop"]:
            close(st, c, st["positions"][c]["stop"], "stop atins", cfg)

    # 2) semnale pe lumanarea de 1h inchisa (o data pe ora)
    hour = int(time.time() // 3600)
    if st.get("last_hour") != hour:
        st["last_hour"] = hour
        uni, scanned = scan.universe(acfg, tickers)
        st["universe"] = {k: v["tags"] for k, v in uni.items()}
        log(f"scanner: {scanned} analizate, {len(uni)} în listă: {', '.join(uni)}")
        watch = list(dict.fromkeys(list(uni) + list(st["positions"])))  # pozitiile deschise raman urmarite
        for c in watch:
            try:
                r = check.analyse(c, rules, "1h")
            except Exception as e:
                log(f"{c}: analiză eșuată: {e}")
                continue
            if r.get("error"):
                continue
            log(f"{c}: close {fmt(r['close'])} MA30 {fmt(r['ma30'])} semnal {r['signal']}")
            pos = st["positions"].get(c)
            if pos:
                new_stop = max(pos["stop"], r["ma30"] * rules.get("stop_ma_mult", 0.97))  # stopul urca odata cu MA30
                if new_stop > pos["stop"]:
                    pos["stop"] = new_stop
                if r["signal"] == "IESIRE":
                    close(st, c, prices.get(c, r["close"]), "2 închideri sub MA30", cfg)
                continue
            if r["signal"] != "INTRARE" or st["paused"] or st["halted_today"]:
                continue
            if len(st["positions"]) >= cfg["max_open_positions"]:
                tg(f"🧪 Semnal {c} ignorat: deja {len(st['positions'])} poziții deschise.")
                continue
            entry = prices.get(c, r["close"]) * (1 + cfg["slippage_pct"] / 100)
            stop = r["stop"]
            if stop >= entry:
                continue
            info = contract_info(c, cache)
            risk_usdt = st["balance"] * cfg["risk_per_trade_pct"] / 100
            coins_wanted = risk_usdt / (entry - stop)
            coins_cap = st["balance"] * cfg["max_leverage"] / entry
            coins = min(coins_wanted, coins_cap)
            contracts = math.floor(coins / info["mult"])
            if contracts < info["min"]:
                contracts = info["min"]
                real_risk = contracts * info["mult"] * (entry - stop)
                if real_risk > risk_usdt * 2 or contracts * info["mult"] * entry > coins_cap * entry:
                    tg(f"🧪 Semnal {c} sărit: ordinul minim ({contracts} contr.) ar risca {real_risk:.2f} USDT, peste limita de {risk_usdt*2:.2f}.")
                    continue
            coins = contracts * info["mult"]
            st["positions"][c] = {"entry": entry, "stop": stop, "stop0": stop, "contracts": contracts, "coins": coins, "opened": datetime.now().isoformat(timespec="minutes")}
            lev = coins * entry / st["balance"]
            tagtxt = check.TAGS_TXT(st["universe"].get(c, []))
            tg(f"🧪 INTRARE {c.replace('_USDT','')} (simulare){' · scanner: ' + tagtxt if tagtxt else ''}\n{contracts} contr. = {coins:g} monede la {fmt(entry)} (~{coins*entry:.2f} USDT, ~{lev:.1f}x)\nStop {fmt(stop)} · risc {(entry-stop)*coins:.2f} USDT")

    # 3) limita de pierdere pe zi
    if not st["halted_today"] and st["day_pnl"] <= -st["balance"] * cfg["daily_loss_limit_pct"] / 100:
        st["halted_today"] = True
        tg(f"🧪 ⛔ Limita zilnică atinsă ({st['day_pnl']:+.2f} USDT). Fără intrări noi până mâine.")
    return prices


def handle(cmd, st, cfg, prices):
    if cmd.startswith("/status"):
        tg(status_text(st, prices))
    elif cmd.startswith("/pauza"):
        st["paused"] = True
        tg("🧪 ⏸ Pauză: fără intrări noi. Pozițiile deschise rămân cu stop.")
    elif cmd.startswith("/porneste"):
        st["paused"] = False
        tg("🧪 ▶️ Reluat: botul poate deschide poziții noi.")
    elif cmd.startswith("/inchide"):
        for c in list(st["positions"]):
            close(st, c, prices.get(c, st["positions"][c]["entry"]), "închis manual", cfg)
        tg("🧪 Toate pozițiile simulate au fost închise.")
    elif cmd.startswith("/lista"):
        u = st.get("universe", {})
        tg("🧪 Monede urmărite acum (din scanner):\n" + ("\n".join(f"{k.replace('_USDT','')}: {check.TAGS_TXT(v) or 'watchlist'}" for k, v in u.items()) or "încă nicio scanare"))
    elif cmd.startswith("/ajutor") or cmd.startswith("/start"):
        tg("🧪 Comenzi: /status · /lista (ce urmărește) · /pauza · /porneste · /inchide (închide tot) · /ajutor\nMod: SIMULARE, niciun ordin real.")


def main():
    os.makedirs(DATA, exist_ok=True)
    cfg = load(os.path.join(BOT, "config.json"), {})
    acfg = load(os.path.join(ROOT, "alerts", "config.json"), {})
    st = load(STATE, None) or {"balance": cfg["start_balance_usdt"], "positions": {}, "paused": False, "day": today(), "day_pnl": 0.0, "halted_today": False, "closed": 0, "wins": 0, "tg_offset": 0}
    st.setdefault("universe", {})
    cache = {}
    tg(f"🧪 Bot pornit în SIMULARE · sold {st['balance']:.2f} USDT · scanează toată piața Gate.io la fiecare oră.\nScrie /ajutor pentru comenzi.")
    prices = {}
    while True:
        try:
            msgs, st["tg_offset"] = tg_updates(st.get("tg_offset", 0))
            for m in msgs:
                handle(m, st, cfg, prices)
            prices = step(st, cfg, acfg, cache) or prices
            save(STATE, st)
        except Exception:
            log(traceback.format_exc())
        time.sleep(cfg.get("loop_seconds", 60))


if __name__ == "__main__":
    main()
