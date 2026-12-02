"""Bot de EXECUTIE pe Gate.io: aceeasi regula MA30 ca simularea, dar cu ordine prin API.

Mod din variabila RADAR_MODE: "testnet" (bani virtuali, implicit) sau "live" (bani reali).
Live porneste DOAR daca bot/config.json are "allow_live": true.
Semnalele vin din datele reale (mainnet); ordinele merg pe exchange-ul modului ales.
Stop-loss-ul se pune PE EXCHANGE imediat dupa intrare; daca nu se poate pune, pozitia se inchide.
Telegram: bot separat (TELEGRAM_TOKEN_EXEC), comenzi: /status /lista /pauza /porneste /inchide /test_ordin /ajutor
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
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "alerts"))
sys.path.insert(0, os.path.join(ROOT, "bot"))
import check  # noqa: E402
import scan  # noqa: E402
import ma50  # noqa: E402
from gate import Gate, GateError, floor_dec, round_to  # noqa: E402

MODE = os.environ.get("RADAR_MODE", "testnet")
DATA = os.environ.get("RADAR_DATA", "/var/lib/crypto-radar")
STATE = os.path.join(DATA, f"{MODE}_state.json")
TRADES = os.path.join(DATA, f"{MODE}_trades.csv")
TOKEN = os.environ.get("TELEGRAM_TOKEN_EXEC")
CHAT = os.environ.get("TELEGRAM_CHAT_ID")
ICON = "⚙️ TESTNET" if MODE == "testnet" else "💰 REAL"


def log(m):
    print(datetime.now().strftime("%Y-%m-%d %H:%M:%S"), m, flush=True)


def tg(text):
    text = f"{ICON} · {text}"
    if not TOKEN or not CHAT:
        log("[tg] " + text.replace("\n", " | "))
        return
    data = urllib.parse.urlencode({"chat_id": CHAT, "text": text, "disable_web_page_preview": "true"}).encode()
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{TOKEN}/sendMessage", data=data, timeout=20).read()
    except Exception as e:
        log(f"[tg] {e}")


def tg_updates(offset):
    if not TOKEN:
        return [], offset
    try:
        res = json.loads(urllib.request.urlopen(f"https://api.telegram.org/bot{TOKEN}/getUpdates?offset={offset}&timeout=0", timeout=20).read())
    except Exception as e:
        log(f"[tg] getUpdates {e}")
        return [], offset
    out = []
    for u in res.get("result", []):
        offset = max(offset, u["update_id"] + 1)
        m = u.get("message") or {}
        if str(m.get("chat", {}).get("id")) == str(CHAT) and m.get("text"):
            out.append(m["text"].strip().lower())
    return out, offset


def load(p, d):
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return d


def save(p, o):
    with open(p + ".tmp", "w") as f:
        json.dump(o, f, indent=1)
    os.replace(p + ".tmp", p)


def record(row):
    new = not os.path.exists(TRADES)
    with open(TRADES, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["contract", "intrare_ora", "pret_intrare", "contracte", "stop_initial", "iesire_ora", "motiv", "pnl_usdt"])
        w.writerow(row)


fmt = check.fmt


class Bot:
    def __init__(self):
        self.cfg = load(os.path.join(ROOT, "bot", "config.json"), {})
        self.acfg = load(os.path.join(ROOT, "alerts", "config.json"), {})
        if MODE == "live" and not self.cfg.get("allow_live"):
            raise SystemExit("Modul live e blocat: pune \"allow_live\": true in bot/config.json cand esti gata.")
        pre = "GATE_TESTNET" if MODE == "testnet" else "GATE_LIVE"
        self.gx = Gate(MODE, os.environ.get(f"{pre}_KEY"), os.environ.get(f"{pre}_SECRET"))
        self.st = load(STATE, None) or {"positions": {}, "paused": False, "day": "", "day_start_equity": None, "halted_today": False, "tg_offset": 0, "universe": {}, "last_hour": None}
        self.st.setdefault("trend", {"day": None, "positions": {}})
        self.st.setdefault("spot", {"held": {}})
        self.available = set()
        self.info = {}

    # ---------- ajutatoare ----------
    def equity(self):
        a = self.gx.account()
        return float(a.get("total", 0)) + float(a.get("unrealised_pnl", 0) or 0)

    def budget(self):
        cap = self.cfg.get("virtual_balance_cap_usdt") if MODE == "testnet" else None
        eq = self.equity()
        return min(eq, cap) if cap else eq

    def cinfo(self, c):
        if c not in self.info:
            x = self.gx.contract(c)
            self.info[c] = {"mult": float(x["quanto_multiplier"]), "min": int(x.get("order_size_min", 1)), "round": x.get("order_price_round", "0.0001"), "lev_max": float(x.get("leverage_max", 10))}
        return self.info[c]

    # ---------- actiuni ----------
    def open_long(self, c, stop_pct, reason):
        """stop_pct: distanta stopului sub pret, ca fractie (ex 0.05)."""
        info = self.cinfo(c)
        px = self.gx.last(c)
        stop = round_to(px * (1 - stop_pct), info["round"])
        bal = self.budget()
        risk = bal * self.cfg["risk_per_trade_pct"] / 100
        coins = min(risk / (px - stop), bal * self.cfg["max_leverage"] / px)
        n = math.floor(coins / info["mult"])
        if n < info["min"]:
            n = info["min"]
            real = n * info["mult"] * (px - stop)
            if real > 2 * risk:
                tg(f"Semnal {c} sărit: ordinul minim ar risca {real:.2f} USDT (limita {2*risk:.2f}).")
                return False
        lev = min(self.cfg["max_leverage"], info["lev_max"])
        self.gx.set_leverage(c, lev)
        self.gx.market_buy(c, n)
        time.sleep(1.5)
        pos = self.gx.position(c)
        size = int(pos.get("size", 0))
        if size <= 0:
            tg(f"❗ Ordinul pe {c} nu s-a executat (poziție 0). Nimic deschis.")
            return False
        entry = float(pos.get("entry_price") or px)
        try:
            sid = self.gx.place_stop(c, stop)
        except Exception as e:
            self.gx.close_position(c)
            tg(f"❗ Stopul pe {c} NU a putut fi pus ({e}). Poziția a fost închisă imediat, din siguranță.")
            return False
        self.st["positions"][c] = {"entry": entry, "size": size, "stop": stop, "stop0": stop, "stop_id": sid, "opened": datetime.now().isoformat(timespec="minutes")}
        tg(f"🟢 INTRARE {c} ({reason})\n{size} contr. la {fmt(entry)} (~{size*info['mult']*entry:.2f} USDT, {lev:g}x izolat)\nStop pe exchange: {fmt(stop)} · risc ~{size*info['mult']*(entry-stop):.2f} USDT")
        return True

    def replace_stop(self, c, old_id, old_price, new_price):
        """Gate permite un singur stop 'inchide pozitia' pe pozitie: anulam vechiul, punem noul.
        Daca noul nu intra, repunem vechiul; daca nici asta nu merge, inchidem pozitia."""
        try:
            return self.gx.place_stop(c, new_price)  # merge direct daca vechiul nu mai exista
        except GateError as e:
            if "EXIST_POSITION_ORDER" not in str(e):
                raise
        try:
            self.gx.cancel_stop(old_id)
        except GateError as e:
            log(f"anulare stop vechi {c}: {e}")
        try:
            return self.gx.place_stop(c, new_price)
        except Exception as e:
            log(f"stop nou {c} refuzat: {e}")
            try:
                return self.gx.place_stop(c, old_price)
            except Exception:
                self.gx.close_position(c)
                raise RuntimeError(f"niciun stop nu a putut fi pus pe {c}; poziția a fost închisă") from None

    def move_stop(self, c, new_stop):
        p = self.st["positions"][c]
        new_stop = round_to(new_stop, self.cinfo(c)["round"])
        if new_stop <= p["stop"]:
            return
        try:
            nid = self.replace_stop(c, p["stop_id"], p["stop"], new_stop)
        except RuntimeError as e:
            tg(f"❗ {e}")
            self.finish(c, "închis: stop imposibil de mutat")
            return
        p["stop"], p["stop_id"] = new_stop, nid
        tg(f"↗️ Stop mutat pe {c}: {fmt(new_stop)}")

    def close(self, c, reason):
        try:
            self.gx.cancel_all_stops(c)
        except GateError as e:
            log(f"anulare stopuri {c}: {e}")
        if int(self.gx.position(c).get("size", 0)) != 0:
            self.gx.close_position(c)
            time.sleep(1.5)
        self.finish(c, reason)

    def finish(self, c, reason):
        p = self.st["positions"].pop(c, None)
        if not p:
            return
        lc = None
        try:
            lc = self.gx.last_close(c)
        except GateError:
            pass
        pnl = float(lc["pnl"]) if lc and lc.get("pnl") is not None else None
        record([c, p["opened"], p["entry"], p["size"], p["stop0"], datetime.now().isoformat(timespec="minutes"), reason, pnl])
        tg(f"{'✅' if (pnl or 0) > 0 else '❌'} IEȘIRE {c} ({reason})\nPnL {('%+.2f' % pnl) if pnl is not None else '?'} USDT · sold {self.budget():.2f}")

    # ---------- bucla ----------
    def reconcile(self):
        for c in list(self.st["positions"]):
            if int(self.gx.position(c).get("size", 0)) == 0:
                try:
                    self.gx.cancel_all_stops(c)
                except GateError:
                    pass
                self.finish(c, "stop atins pe exchange")

    def hourly(self):
        hour = int(time.time() // 3600)
        if self.st.get("last_hour") == hour:
            return
        self.st["last_hour"] = hour
        if not self.available:
            self.available = self.gx.contracts()
        uni, scanned = scan.universe(self.acfg)
        self.st["universe"] = {k: v["tags"] for k, v in uni.items()}
        log(f"scanner: {scanned} analizate, {len(uni)} în listă")
        for c in list(dict.fromkeys(list(uni) + list(self.st["positions"]))):
            try:
                r = check.analyse(c, self.acfg["rules"], "1h")
            except Exception as e:
                log(f"{c}: {e}")
                continue
            if r.get("error"):
                continue
            if c in self.st["positions"]:
                if r["signal"] == "IESIRE":
                    self.close(c, "2 închideri sub MA30")
                else:
                    ref = self.gx.last(c)
                    self.move_stop(c, ref * (r["ma30"] * self.acfg["rules"].get("stop_ma_mult", 0.97) / r["close"]))  # stopul urca odata cu MA30
                continue
            if r["signal"] != "INTRARE" or self.st["paused"] or self.st["halted_today"] or not self.cfg.get("revenire_enabled", True):
                continue
            if c not in self.available:
                log(f"{c}: semnal INTRARE, dar contractul nu există pe {MODE}")
                continue
            if c in self.st["trend"]["positions"]:
                continue
            if len(self.st["positions"]) >= self.cfg["max_open_positions"]:
                tg(f"Semnal {c} ignorat: deja {len(self.st['positions'])} poziții.")
                continue
            self.open_long(c, (r["close"] - r["stop"]) / r["close"], "regula MA30 · scanner: " + (check.TAGS_TXT(uni.get(c, {}).get("tags", [])) or "watchlist"))

    # ---------- regula MA50 zilnica (pozitii 1x, parti egale) ----------
    def trend_cfg(self):
        return self.cfg.get("trend", {})

    def trend_close(self, c, reason):
        try:
            self.gx.cancel_all_stops(c)
        except GateError:
            pass
        if int(self.gx.position(c).get("size", 0)) != 0:
            self.gx.close_position(c, "t-radar-trend-close")
            time.sleep(1.5)
        p = self.st["trend"]["positions"].pop(c, None)
        lc = None
        try:
            lc = self.gx.last_close(c)
        except GateError:
            pass
        pnl = float(lc["pnl"]) if lc and lc.get("pnl") is not None else None
        if p:
            record([c, p["opened"], p["entry"], p["size"], p["stop"], datetime.now().isoformat(timespec="minutes"), "MA50: " + reason, pnl])
        tg(f"📅 MA50 · IEȘIRE {c} ({reason})\nPnL {('%+.2f' % pnl) if pnl is not None else '?'} USDT")

    def trend_open(self, c, alloc):
        info = self.cinfo(c)
        px = self.gx.last(c)
        n = max(info["min"], math.floor(alloc / (info["mult"] * px)))
        cost = n * info["mult"] * px
        if cost > self.budget():
            tg(f"📅 MA50 · {c}: ordinul minim (~{cost:.2f} USDT) depășește bugetul, sar peste.")
            return
        self.gx.set_leverage(c, 1)
        self.gx.market_buy(c, n, "t-radar-trend")
        time.sleep(1.5)
        pos = self.gx.position(c)
        size = int(pos.get("size", 0))
        if size <= 0:
            tg(f"❗ MA50 · ordinul pe {c} nu s-a executat.")
            return
        entry = float(pos.get("entry_price") or px)
        stop = round_to(entry * (1 - self.trend_cfg().get("disaster_stop_pct", 30) / 100), info["round"])
        try:
            sid = self.gx.place_stop(c, stop)
        except Exception as e:
            self.gx.close_position(c)
            tg(f"❗ MA50 · stopul de urgență pe {c} nu a putut fi pus ({e}); poziția a fost închisă.")
            return
        self.st["trend"]["positions"][c] = {"entry": entry, "size": size, "stop": stop, "stop_id": sid, "opened": datetime.now().isoformat(timespec="minutes")}
        tg(f"📅 MA50 · INTRARE {c}\n{size} contr. la {fmt(entry)} (~{cost:.2f} USDT, 1x, fără levier)\nStop de urgență: {fmt(stop)} (−{self.trend_cfg().get('disaster_stop_pct', 30)}%) · ieșirea normală e la închidere sub MA50")

    def daily_trend(self):
        tc = self.trend_cfg()
        if not tc.get("enabled"):
            return
        now = time.time()
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        if self.st["trend"]["day"] == day or now % 86400 < 300:  # asteptam 5 min dupa inchiderea zilei
            return
        coins = [c for c in tc.get("coins", []) if c in self.available]
        alloc = self.budget() / max(1, len(tc.get("coins", [])))
        lines = []
        for c in coins:
            try:
                s = ma50.state(c)
            except Exception as e:
                lines.append(f"{c}: eroare date ({e})")
                continue
            if not s:
                continue
            has = c in self.st["trend"]["positions"]
            if s["above"] and not has:
                if c in self.st["positions"]:
                    lines.append(f"{c}: peste MA50, dar e deja ocupat de altă poziție")
                else:
                    self.trend_open(c, alloc)
            elif not s["above"] and has:
                self.trend_close(c, "închidere sub MA50")
            lines.append(f"{c}: {'peste' if s['above'] else 'sub'} MA50 ({s['dist']:+.1f}%) · {'în poziție' if c in self.st['trend']['positions'] else 'în USDT'}")
        missing = [c for c in tc.get("coins", []) if c not in self.available]
        self.st["trend"]["day"] = day
        tg("📅 MA50 · verificare zilnică\n" + "\n".join(lines) + (f"\nNu există pe {MODE}: {', '.join(missing)}" if missing else ""))

    # ---------- regula MA50 pe SPOT (fara levier, 4 parti egale) ----------
    def spot_equity(self):
        bal = self.gx.spot_balances()
        eq = bal.get("USDT", 0.0)
        for p in self.st["spot"]["held"]:
            base = p.split("_")[0]
            if bal.get(base):
                eq += bal[base] * self.gx.spot_last(p)
        cap = self.trend_cfg().get("spot_budget_usdt")
        return (min(eq, cap) if cap else eq), bal

    def spot_open(self, p, slot):
        bal = self.gx.spot_balances()
        base = p.split("_")[0]
        usdt = min(slot, bal.get("USDT", 0.0) * 0.995)
        info = self.gx.spot_pair(p)
        if usdt < float(info.get("min_quote_amount") or 1):
            tg(f"📅 MA50 spot · {p}: suma ({usdt:.2f} USDT) e sub minimul ordinului, sar peste.")
            return
        before = bal.get(base, 0.0)
        self.gx.spot_market_buy(p, usdt)
        time.sleep(2)
        got = self.gx.spot_balances().get(base, 0.0) - before
        if got <= 0:
            tg(f"❗ MA50 spot · cumpărarea {p} nu s-a executat.")
            return
        px = usdt / got
        self.st["spot"]["held"][p] = {"amount": got, "entry": px, "usdt": usdt, "opened": datetime.now().isoformat(timespec="minutes")}
        tg(f"📅 MA50 spot · 🟢 CUMPĂRAT {base}\n{got:.8g} {base} pentru ~{usdt:.2f} USDT (preț mediu ~{fmt(px)})\nFără levier. Ieșire automată la o închidere zilnică sub MA50.")

    def spot_close(self, p, reason):
        h = self.st["spot"]["held"].get(p)
        base = p.split("_")[0]
        info = self.gx.spot_pair(p)
        avail = self.gx.spot_balances().get(base, 0.0)
        qty = min(avail, h["amount"]) if h else avail
        amt = floor_dec(qty, info.get("amount_precision", 6))
        if float(amt) <= 0 or float(amt) < float(info.get("min_base_amount") or 0):
            self.st["spot"]["held"].pop(p, None)
            tg(f"📅 MA50 spot · {base}: nimic de vândut (sold {avail:.8g}).")
            return
        before = self.gx.spot_balances().get("USDT", 0.0)
        self.gx.spot_market_sell(p, amt)
        time.sleep(2)
        got = self.gx.spot_balances().get("USDT", 0.0) - before
        pnl = got - h["usdt"] if h else None
        self.st["spot"]["held"].pop(p, None)
        record([p, h["opened"] if h else "", h["entry"] if h else "", amt, "", datetime.now().isoformat(timespec="minutes"), "MA50 spot: " + reason, round(pnl, 4) if pnl is not None else ""])
        tg(f"📅 MA50 spot · 🔴 VÂNDUT {base} ({reason})\n{amt} {base} → ~{got:.2f} USDT" + (f" · rezultat {pnl:+.2f} USDT" if pnl is not None else ""))

    def daily_spot(self):
        tc = self.trend_cfg()
        now = time.time()
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        if self.st["trend"]["day"] == day or now % 86400 < 300:
            return
        pairs = self.gx.spot_pairs()
        coins = [c for c in tc.get("coins", []) if c in pairs]
        eq, _ = self.spot_equity()
        slot = eq / max(1, len(tc.get("coins", [])))
        lines = []
        for p in coins:
            try:
                s = ma50.state(p)
            except Exception as e:
                lines.append(f"{p}: eroare date ({e})")
                continue
            if not s:
                continue
            has = p in self.st["spot"]["held"]
            try:
                if s["above"] and not has:
                    self.spot_open(p, slot)
                elif not s["above"] and has:
                    self.spot_close(p, "închidere sub MA50")
            except Exception as e:
                tg(f"❗ MA50 spot · {p}: eroare la ordin ({e})")
            lines.append(f"{p.split('_')[0]}: {'peste' if s['above'] else 'sub'} MA50 ({s['dist']:+.1f}%) · {'deținut' if p in self.st['spot']['held'] else 'USDT'}")
        missing = [c for c in tc.get("coins", []) if c not in pairs]
        self.st["trend"]["day"] = day
        tg("📅 MA50 spot · verificare zilnică · capital ~" + f"{eq:.2f} USDT\n" + "\n".join(lines) + (f"\nNu există pe spot {MODE}: {', '.join(missing)}" if missing else ""))

    def test_spot(self):
        p, base = "BTC_USDT", "BTC"
        try:
            b0 = self.gx.spot_balances()
            if b0.get("USDT", 0) < 6:
                tg(f"🧰 TEST SPOT: ai doar {b0.get('USDT',0):.2f} USDT pe spot ({MODE}).")
                return
            self.gx.spot_market_buy(p, 5, "t-radar-test")
            time.sleep(2)
            got = self.gx.spot_balances().get(base, 0) - b0.get(base, 0)
            assert got > 0, "cumpărarea nu s-a executat"
            info = self.gx.spot_pair(p)
            amt = floor_dec(got, info.get("amount_precision", 6))
            self.gx.spot_market_sell(p, amt, "t-radar-test")
            time.sleep(2)
            b2 = self.gx.spot_balances()
            tg(f"🧰 TEST SPOT REUȘIT ({MODE})\ncumpărat {got:.8g} BTC cu 5 USDT ✔\nvândut {amt} BTC ✔\nUSDT: {b0.get('USDT',0):.2f} → {b2.get('USDT',0):.2f} (diferența = comisioane + spread)")
        except Exception as e:
            tg(f"🧰 TEST SPOT EȘUAT ({MODE}): {e}\nVerifică dacă cheia API are permisiunea Spot Trade.")

    def trend_reconcile(self):
        for c in list(self.st["trend"]["positions"]):
            if int(self.gx.position(c).get("size", 0)) == 0:
                self.st["trend"]["positions"].pop(c, None)
                try:
                    self.gx.cancel_all_stops(c)
                except GateError:
                    pass
                tg(f"📅 MA50 · {c}: poziția nu mai există (stop de urgență atins sau închisă manual).")

    def daily_guard(self):
        today = datetime.now().strftime("%Y-%m-%d")
        if self.st["day"] != today:
            self.st.update(day=today, day_start_equity=self.budget(), halted_today=False)
        start = self.st["day_start_equity"] or 0
        if start and not self.st["halted_today"] and self.budget() <= start * (1 - self.cfg["daily_loss_limit_pct"] / 100):
            self.st["halted_today"] = True
            tg(f"⛔ Limita zilnică de pierdere atinsă. Fără intrări noi până mâine.")

    def command(self, cmd):
        if cmd.startswith("/status"):
            lines = [f"Sold {self.budget():.2f} USDT · {'PAUZĂ' if self.st['paused'] else 'activ'}"]
            for c, p in self.st["positions"].items():
                lines.append(f"{c}: {p['size']} contr. de la {fmt(p['entry'])} · stop {fmt(p['stop'])} · acum {fmt(self.gx.last(c))}")
            for c, p in self.st["trend"]["positions"].items():
                lines.append(f"MA50 · {c}: {p['size']} contr. de la {fmt(p['entry'])} · acum {fmt(self.gx.last(c))}")
            for p, h in self.st["spot"]["held"].items():
                lines.append(f"MA50 spot · {p.split('_')[0]}: {h['amount']:.8g} de la ~{fmt(h['entry'])} · acum {fmt(self.gx.spot_last(p))}")
            if not self.st["positions"] and not self.st["trend"]["positions"] and not self.st["spot"]["held"]:
                lines.append("Nicio poziție deschisă.")
            tg("\n".join(lines))
        elif cmd.startswith("/lista"):
            u = self.st.get("universe", {})
            tg("Urmărite acum:\n" + ("\n".join(f"{k}: {check.TAGS_TXT(v) or 'watchlist'}{'' if k in self.available else ' (nu e pe ' + MODE + ')'}" for k, v in u.items()) or "încă nicio scanare"))
        elif cmd.startswith("/pauza"):
            self.st["paused"] = True
            tg("⏸ Pauză: fără intrări noi. Pozițiile rămân cu stop pe exchange.")
        elif cmd.startswith("/porneste"):
            self.st["paused"] = False
            tg("▶️ Reluat.")
        elif cmd.startswith("/inchide"):
            for c in list(self.st["positions"]):
                self.close(c, "închis manual")
            tg("Toate pozițiile botului au fost închise.")
        elif cmd.startswith("/test_spot"):
            self.test_spot()
        elif cmd.startswith("/test_lista"):
            tg("Cele mai volatile pe " + MODE + " (24h):\n" + "\n".join(f"{c}: {ch:+.1f}%" for c, ch in self.volatile(10)))
        elif cmd.startswith("/test_ordin"):
            parts = cmd.split()
            arg = parts[1].upper() if len(parts) > 1 else "BTC"
            if arg == "VOLATIL":
                top = self.volatile(1)
                c = top[0][0] if top else "BTC_USDT"
            else:
                c = arg if arg.endswith("_USDT") else arg.replace("USDT", "") + "_USDT"
            self.test_order(c)
        elif cmd.startswith("/ajutor") or cmd.startswith("/start"):
            tg("Comenzi: /status · /lista · /pauza · /porneste · /inchide · /ajutor\nTeste: /test_spot · /test_ordin [MONEDA|volatil] · /test_lista (cele mai volatile de pe " + MODE + ")")

    def volatile(self, n):
        rows = []
        for t in self.gx.tickers():
            try:
                if t["contract"].endswith("_USDT") and float(t.get("volume_24h_quote") or 0) > 0:
                    rows.append((t["contract"], float(t.get("change_percentage") or 0)))
            except (KeyError, ValueError):
                continue
        rows.sort(key=lambda r: -abs(r[1]))
        return rows[:n]

    def test_order(self, c="BTC_USDT"):
        steps = []
        if MODE != "testnet":
            tg("/test_ordin merge doar pe testnet.")
            return
        if c not in self.available:
            tg(f"{c} nu există pe {MODE}. Scrie /test_lista ca să vezi ce monede volatile sunt disponibile.")
            return
        if c in self.st["positions"]:
            tg(f"Există deja o poziție {c} a botului; închide-o întâi.")
            return
        try:
            info = self.cinfo(c)
            px = self.gx.last(c)
            cost = info["min"] * info["mult"] * px
            if cost > self.budget() * 3:
                tg(f"Ordinul minim pe {c} costă ~{cost:.2f} USDT, prea mult pentru bugetul de test.")
                return
            steps.append(f"monedă {c}, preț {fmt(px)}, ordin minim ~{cost:.2f} USDT")
            self.gx.set_leverage(c, 3)
            steps.append("levier 3x izolat ✔")
            self.gx.market_buy(c, info["min"])
            time.sleep(1.5)
            pos = self.gx.position(c)
            assert int(pos["size"]) > 0, "poziția nu s-a deschis"
            steps.append(f"cumpărat {pos['size']} contr. la {pos['entry_price']} ✔")
            s1 = self.gx.place_stop(c, round_to(px * 0.97, info["round"]))
            steps.append(f"stop pus la {fmt(px*0.97)} (id {s1}) ✔")
            self.replace_stop(c, s1, round_to(px * 0.97, info["round"]), round_to(px * 0.98, info["round"]))
            n_open = len(self.gx.open_stops(c))
            steps.append(f"stop mutat la {fmt(px*0.98)}, stopuri deschise: {n_open} ✔")
            self.gx.cancel_all_stops(c)
            self.gx.close_position(c)
            time.sleep(1.5)
            assert int(self.gx.position(c).get("size", 0)) == 0, "poziția nu s-a închis"
            steps.append("poziție închisă, stopuri anulate ✔")
            tg("🧰 TEST ORDIN REUȘIT\n" + "\n".join(steps))
        except Exception as e:
            try:
                self.gx.cancel_all_stops(c)
                if int(self.gx.position(c).get("size", 0)) != 0:
                    self.gx.close_position(c)
            except Exception:
                pass
            tg("🧰 TEST EȘUAT\n" + "\n".join(steps) + f"\n❌ {e}")

    def run(self):
        os.makedirs(DATA, exist_ok=True)
        self.available = self.gx.contracts()
        orphans = [p["contract"] for p in self.gx.positions() if p["contract"] not in self.st["positions"]]
        tg(f"Bot de execuție pornit · sold {self.budget():.2f} USDT" + (f"\n⚠️ Poziții pe cont care nu sunt ale botului: {', '.join(orphans)}" if orphans else "") + "\n/ajutor pentru comenzi.")
        while True:
            try:
                msgs, self.st["tg_offset"] = tg_updates(self.st.get("tg_offset", 0))
                for m in msgs:
                    self.command(m)
                self.daily_guard()
                self.reconcile()
                self.trend_reconcile()
                self.hourly()
                if self.trend_cfg().get("market") == "spot":
                    self.daily_spot()
                else:
                    self.daily_trend()
                save(STATE, self.st)
            except Exception:
                log(traceback.format_exc())
            time.sleep(self.cfg.get("loop_seconds", 60))


if __name__ == "__main__":
    Bot().run()
