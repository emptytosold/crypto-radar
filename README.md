# Crypto Radar

Grafic live cu medii mobile si scanner de setup-uri pe Binance Futures. Aplicatie web instalabila pe iPhone (Safari > Partajeaza > Adauga pe ecranul principal).

Date publice Binance Futures. Nu e sfat financiar.

## Semnale Trend (Telegram)

`alerts/trend.py` trimite pe Telegram, mereu pe lumanari inchise (Gate.io futures USDT, monedele cu volum peste 3M USDT/zi):

- MA20 trece peste MA50 pe 4h si pe zilnic, apoi incheierea semnalului, cand MA20 coboara inapoi sub MA50;
- MA20 trece sub MA50 pe zilnic;
- crestere brusca pe 1h: cel putin +8% intr-o ora, cu volum de 3x peste medie.

Monedele din `watchlist` primesc toate incrucisarile, in ambele sensuri, si miscarile bruste de la 5%, in ambele sensuri.
Cu sunet vin doar miscarile bruste si incrucisarile de pe 4h ale monedelor din watchlist; restul ajung fara sunet.
Setarile sunt in `alerts/config.json`, la `trend`.

Ce a urmat dupa aceste semnale in 13 luni, pe toate monedele: `backtest/rezultate/raport_incrucisari.md`.
Ce alerte ar fi venit in ultimele zile: Actions > "Semnale Trend - reluare".

GitHub porneste verificarile programate rar (la cateva ore), asa ca alertele ajung la timp doar de pe server.
Acolo verificarea se face la un minut dupa fiecare ora fixa:

    cd /opt/crypto-radar && git pull && cp deploy/radar-trend.service /etc/systemd/system/ && systemctl daemon-reload && systemctl enable --now radar-trend

Dupa ce porneste pe server, pune `"github": false` la `trend`, in `alerts/config.json`, ca sa nu vina alerte duble.
