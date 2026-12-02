# Predicție pe mai multe intervale (M15/M30/H1/H4/H8) · 60 monede · 126296 momente · 47 trăsături

Antrenare 2026-09-04–2026-11-05 · verificare (nevăzută) 2026-11-05–2026-12-01.

## 0) Culoarea lumânării H4 ghicită „pe drum”

| moment în lumânare | culoarea finală = culoarea de acum | mișcare medie de acum până la închidere, în direcția culorii de acum |
|---|---|---|
| după 1h din 4h | 67% | +0.026% |
| după 2h din 4h | 75% | +0.022% |
| după 3h din 4h | 84% | +0.031% |

Culoarea se „ghicește” des pentru că o parte din lumânare s-a petrecut deja; contează doar coloana a treia (ce urmează).

## 1) Predicția mișcării următoare (pe perioada de verificare)

| model | orizont | acuratețe direcție | prag | tranzacții | medie brută/tranz. | netă (0,65%) | netă (0,15%, doar BTC/ETH) |
|---|---|---|---|---|---|---|---|
| logistică | 4h | 54.7% | 0.55 | 4833 | +0.099% | -0.551% | +0.759% (6 tr) |
| logistică | 4h | 54.7% | 0.6 | 1945 | +0.323% | -0.327% | -0.150% (0 tr) |
| logistică | 4h | 54.7% | 0.65 | 980 | +1.142% | +0.492% | -0.150% (0 tr) |
| gradient boosting | 4h | 52.8% | 0.55 | 15620 | +0.026% | -0.624% | +0.094% (360 tr) |
| gradient boosting | 4h | 52.8% | 0.6 | 4262 | -0.039% | -0.689% | +0.221% (70 tr) |
| gradient boosting | 4h | 52.8% | 0.65 | 1116 | -0.392% | -1.042% | +0.568% (22 tr) |
| logistică | 8h | 54.8% | 0.55 | 7049 | +0.434% | -0.216% | +0.563% (21 tr) |
| logistică | 8h | 54.8% | 0.6 | 2589 | +1.176% | +0.526% | -0.150% (0 tr) |
| logistică | 8h | 54.8% | 0.65 | 1469 | +1.477% | +0.827% | -0.150% (0 tr) |
| gradient boosting | 8h | 54.4% | 0.55 | 19096 | +0.038% | -0.612% | +0.252% (603 tr) |
| gradient boosting | 8h | 54.4% | 0.6 | 6627 | -0.102% | -0.752% | +0.098% (178 tr) |
| gradient boosting | 8h | 54.4% | 0.65 | 2136 | -0.299% | -0.949% | +0.964% (13 tr) |

Referință: în perioada de verificare, prețul a crescut în următoarele 4h în 45.1% din cazuri (o predicție „mereu în sus/jos” ar avea atâta).
Ca să fie folosibil, media netă trebuie să fie clar pozitivă, nu doar acuratețea peste 50%.
