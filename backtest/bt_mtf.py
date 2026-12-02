"""Se pot anticipa lumanarile de H4/H8 combinand M15, M30, H1, H4?

Date: lumanari de 15m (~100 zile) pentru top 60 monede crypto dupa volum + EVAA (Gate.io futures).
La fiecare ora (pe granita de 15m), se calculeaza din trecut (fara viitor):
  - randamente pe ultimele 1, 2, 4, 8, 16, 32, 96 de lumanari de 15m
  - distanta pretului fata de MA5/10/30/60 pe 15m, 30m, 1h, 4h si panta lor
  - pozitia in lumanarea curenta de H4 si H8: cat a trecut (fractie) si randamentul partial
  - culoarea si marimea ultimelor 3 lumanari H4 inchise; volum relativ
Tinte: randamentul de ACUM pana peste 4h si peste 8h (+ separat: culoarea finala a lumanarii H4 curente).
Modele: regresie logistica si gradient boosting (scikit-learn). Antrenare pe primele 70% din zile, verificare pe ultimele 30%.
Simulare: long/short cand modelul e suficient de sigur (prob >= prag), tinut 4h sau 8h; cost dus-intors 0.65% (monede mici)
si separat 0.15% (BTC/ETH). Rezultat in % pe tranzactie si total, fara compunere.
"""
import json
import math
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bt  # noqa: E402
import bt_year as by  # noqa: E402

DAYS = int(os.environ.get("MTF_DAYS", "100"))
TOPN = 60
MAJORS = {"BTC_USDT", "ETH_USDT"}


def sma(a, n):
    out = np.full(len(a), np.nan)
    if len(a) >= n:
        c = np.cumsum(np.insert(a, 0, 0.0))
        out[n - 1:] = (c[n:] - c[:-n]) / n
    return out


def resample(ts, o, h, l, c, v, secs):
    """lumanari agregate inchise; intoarce (index_15m_de_inchidere, close, ma-uri calculate pe ele)"""
    keys = ts - ts % secs
    out_idx, closes = [], []
    start = 0
    for i in range(1, len(ts) + 1):
        if i == len(ts) or keys[i] != keys[start]:
            if (i - start) == secs // 900:  # bloc complet
                out_idx.append(i - 1)
                closes.append(c[i - 1])
            start = i
    return np.array(out_idx), np.array(closes)


def features(cn, rows):
    ts = np.array([r[0] for r in rows], dtype=np.int64)
    o = np.array([r[1] for r in rows]); h = np.array([r[2] for r in rows]); l = np.array([r[3] for r in rows]); c = np.array([r[4] for r in rows])
    n = len(c)
    if n < 2000:
        return None
    lc = np.log(c)
    F, Y4, Y8, YC, T, MAJ = [], [], [], [], [], []
    tf = {}
    for name, secs in (("30m", 1800), ("1h", 3600), ("4h", 14400)):
        idx, cl = resample(ts, o, h, l, c, None, secs)
        mas = {m: sma(cl, m) for m in (5, 10, 30, 60)}
        tf[name] = (idx, cl, mas)
    ma15 = {m: sma(c, m) for m in (5, 10, 30, 60)}
    # pentru fiecare tf: ultimul bloc inchis la pozitia i
    ptr = {k: 0 for k in tf}
    for i in range(400, n - 33):
        if ts[i] % 3600 != 2700:  # o data pe ora, la inchiderea ultimei lumanari de 15m din ora
            continue
        f = []
        for k in (1, 2, 4, 8, 16, 32, 96):
            f.append(lc[i] - lc[i - k])
        for m in (5, 10, 30, 60):
            f.append(c[i] / ma15[m][i] - 1)
            f.append(ma15[m][i] / ma15[m][i - 4] - 1)
        ok = True
        for name in ("30m", "1h", "4h"):
            idx, cl, mas = tf[name]
            while ptr[name] + 1 < len(idx) and idx[ptr[name] + 1] <= i:
                ptr[name] += 1
            j = ptr[name]
            if idx[j] > i or j < 65:
                ok = False
                break
            for m in (5, 10, 30, 60):
                f.append(c[i] / mas[m][j] - 1)
                f.append(mas[m][j] / mas[m][j - 2] - 1)
        if not ok or not np.all(np.isfinite(f)):
            continue
        # pozitia in lumanarea curenta H4 / H8
        for secs in (14400, 28800):
            start_t = ts[i] - ts[i] % secs
            k0 = i - (ts[i] - start_t) // 900
            elapsed = (ts[i] + 900 - start_t) / secs
            f += [elapsed, lc[i] - np.log(o[k0]) if k0 >= 0 else 0.0]
        # ultimele 3 lumanari H4 inchise
        idx4, cl4, _ = tf["4h"]
        j4 = ptr["4h"]
        for back in range(3):
            a, b = idx4[j4 - back], idx4[j4 - back - 1]
            f.append(np.log(cl4[j4 - back] / cl4[j4 - back - 1]))
        # volatilitate recenta
        f.append(np.std(np.diff(lc[i - 96:i + 1])))
        F.append(f)
        Y4.append(lc[i + 16] - lc[i])
        Y8.append(lc[i + 32] - lc[i])
        # culoarea finala a lumanarii H4 curente vs culoarea partiala
        start_t = ts[i] - ts[i] % 14400
        k0 = i - (ts[i] - start_t) // 900
        kend = k0 + 15
        YC.append((np.sign(c[kend] - o[k0]) if kend < n else 0, np.sign(c[i] - o[k0]), (ts[i] + 900 - start_t) / 14400, lc[kend] - lc[i] if kend < n else 0.0))
        T.append(ts[i])
        MAJ.append(cn in MAJORS)
    return np.array(F), np.array(Y4), np.array(Y8), YC, np.array(T), np.array(MAJ)


def load(cn):
    try:
        return cn, bt.candles(cn, "15m", 900, DAYS)
    except Exception:
        return cn, None


def main():
    contracts = {c["name"] for c in by.get("/contracts", {}) if (c.get("contract_type") or "") == "" and c.get("status") == "trading" and not c.get("in_delisting")}
    tick = sorted((t for t in by.get("/tickers", {}) if t["contract"] in contracts), key=lambda t: -float(t.get("volume_24h_quote") or 0))
    coins = [t["contract"] for t in tick[:TOPN]] + (["EVAA_USDT"] if "EVAA_USDT" in contracts else [])
    coins = list(dict.fromkeys(coins))
    data = {}
    with ThreadPoolExecutor(max_workers=4) as ex:
        for cn, rows in ex.map(load, coins):
            if rows:
                data[cn] = rows
    allF, allY4, allY8, allYC, allT, allM = [], [], [], [], [], []
    for cn, rows in data.items():
        r = features(cn, rows)
        if r is None or len(r[0]) == 0:
            continue
        F, Y4, Y8, YC, T, M = r
        allF.append(F); allY4.append(Y4); allY8.append(Y8); allYC += YC; allT.append(T); allM.append(M)
    F = np.vstack(allF); Y4 = np.concatenate(allY4); Y8 = np.concatenate(allY8); T = np.concatenate(allT); M = np.concatenate(allM)
    split = np.quantile(T, 0.7)
    tr, te = T < split, T >= split
    f = lambda t: time.strftime("%Y-%m-%d", time.gmtime(int(t)))
    lines = [f"# Predicție pe mai multe intervale (M15/M30/H1/H4/H8) · {len(data)} monede · {F.shape[0]} momente · {F.shape[1]} trăsături", "",
             f"Antrenare {f(T.min())}–{f(split)} · verificare (nevăzută) {f(split)}–{f(T.max())}.", ""]

    # 0) culoarea H4 la jumatatea lumanarii
    yc = np.array(allYC)
    lines += ["## 0) Culoarea lumânării H4 ghicită „pe drum”", "", "| moment în lumânare | culoarea finală = culoarea de acum | mișcare medie de acum până la închidere, în direcția culorii de acum |", "|---|---|---|"]
    for lo_, hi_ in ((0.24, 0.26), (0.49, 0.51), (0.74, 0.76)):
        sel = (yc[:, 2] > lo_) & (yc[:, 2] < hi_) & (yc[:, 1] != 0) & (yc[:, 0] != 0)
        same = np.mean(yc[sel, 0] == yc[sel, 1]) * 100
        rest = np.mean(yc[sel, 1] * yc[sel, 3]) * 100
        lines.append(f"| după {int(round(hi_*4))}h din 4h | {same:.0f}% | {rest:+.3f}% |")
    lines += ["", "Culoarea se „ghicește” des pentru că o parte din lumânare s-a petrecut deja; contează doar coloana a treia (ce urmează).", ""]

    sc = StandardScaler().fit(F[tr])
    Xtr, Xte = sc.transform(F[tr]), sc.transform(F[te])
    lines += ["## 1) Predicția mișcării următoare (pe perioada de verificare)", "",
              "| model | orizont | acuratețe direcție | prag | tranzacții | medie brută/tranz. | netă (0,65%) | netă (0,15%, doar BTC/ETH) |", "|---|---|---|---|---|---|---|---|"]
    for hz, Y in (("4h", Y4), ("8h", Y8)):
        ytr = (Y[tr] > 0).astype(int)
        for mname, model in (("logistică", LogisticRegression(max_iter=2000, C=0.1)), ("gradient boosting", HistGradientBoostingClassifier(max_iter=200, learning_rate=0.05, max_depth=4, l2_regularization=1.0))):
            model.fit(Xtr, ytr)
            p = model.predict_proba(Xte)[:, 1]
            acc = np.mean((p > 0.5) == (Y[te] > 0)) * 100
            for thr in (0.55, 0.6, 0.65):
                side = np.where(p >= thr, 1, np.where(p <= 1 - thr, -1, 0))
                sel = side != 0
                if sel.sum() == 0:
                    lines.append(f"| {mname} | {hz} | {acc:.1f}% | {thr} | 0 | – | – | – |")
                    continue
                gross = side[sel] * (np.exp(Y[te][sel]) - 1) * 100
                selm = sel & M[te]
                grossm = side[selm] * (np.exp(Y[te][selm]) - 1) * 100 if selm.sum() else np.array([0.0])
                lines.append(f"| {mname} | {hz} | {acc:.1f}% | {thr} | {int(sel.sum())} | {gross.mean():+.3f}% | {gross.mean()-0.65:+.3f}% | {(grossm.mean()-0.15):+.3f}% ({int(selm.sum())} tr) |")
            print(lines[-1], flush=True)
    base4 = np.mean(Y4[te] > 0) * 100
    lines += ["", f"Referință: în perioada de verificare, prețul a crescut în următoarele 4h în {base4:.1f}% din cazuri (o predicție „mereu în sus/jos” ar avea atâta).",
              "Ca să fie folosibil, media netă trebuie să fie clar pozitivă, nu doar acuratețea peste 50%."]
    os.makedirs(os.path.join(HERE, "rezultate"), exist_ok=True)
    with open(os.path.join(HERE, "rezultate", "raport_mtf.md"), "w") as fh:
        fh.write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
