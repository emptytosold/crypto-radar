"""Alerta zilnica: regula 'peste MA50' pe lumanari zilnice inchise (Gate.io futures USDT).

Ruleaza dupa inchiderea zilei (00:00 UTC). Trimite pe Telegram un rezumat pentru fiecare moneda:
peste/sub MA50, daca s-a schimbat fata de ieri (INTRA / IESI), distanta fata de MA50 si
pragul exact la care trebuie sa inchida ziua de azi ca sa ramana peste (media ultimelor 49 de inchideri).
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check  # noqa: E402

COINS = os.environ.get("MA50_COINS", "BTC_USDT,ETH_USDT,SOL_USDT,UNI_USDT").split(",")
N = 50


def state(contract):
    raw = check.get("/candlesticks", {"contract": contract, "interval": "1d", "limit": 120})
    raw.sort(key=lambda c: int(c["t"]))
    closed = [c for c in raw if int(c["t"]) + 86400 <= time.time()]
    c = [float(x["c"]) for x in closed]
    if len(c) < N + 1:
        return None
    ma_today = sum(c[-N:]) / N
    ma_prev = sum(c[-N - 1:-1]) / N
    above, was = c[-1] > ma_today, c[-2] > ma_prev
    thr = sum(c[-(N - 1):]) / (N - 1)  # azi trebuie sa inchida peste asta ca sa ramana peste MA50
    return {"close": c[-1], "ma": ma_today, "above": above, "was": was, "thr": thr, "dist": (c[-1] / ma_today - 1) * 100}


def main():
    day = time.strftime("%d.%m.%Y", time.gmtime(time.time() - 86400))
    lines, changes = [], 0
    for cn in COINS:
        try:
            s = state(cn)
        except Exception as e:
            lines.append(f"{cn.replace('_USDT','')}: eroare la date ({e})")
            continue
        if not s:
            lines.append(f"{cn.replace('_USDT','')}: istoric prea scurt")
            continue
        name = cn.replace("_USDT", "")
        if s["above"] and not s["was"]:
            tag, changes = "🟢 INTRĂ (a închis peste MA50)", changes + 1
        elif not s["above"] and s["was"]:
            tag, changes = "🔴 IEȘI (a închis sub MA50)", changes + 1
        elif s["above"]:
            tag = "✅ rămâi (peste MA50)"
        else:
            tag = "⏸ stai în USDT (sub MA50)"
        lines.append(f"{name}: {tag}\n   închidere {check.fmt(s['close'])} · MA50 {check.fmt(s['ma'])} ({s['dist']:+.1f}%) · prag azi {check.fmt(s['thr'])}")
    head = f"📅 Regula MA50 · ziua {day} (zilnic, Gate.io)" + (f" · {changes} schimbări" if changes else " · nicio schimbare")
    msg = head + "\n\n" + "\n".join(lines) + "\n\nPrag azi = la ce preț trebuie să închidă ziua ca să fie peste MA50. Nu e sfat financiar."
    print(msg)
    check.telegram(msg)


if __name__ == "__main__":
    main()
