"""Client minimal Gate.io APIv4 pentru futures USDT (semnatura HMAC-SHA512).

Cheile vin DOAR din variabile de mediu de pe server; nu sunt in cod sau in GitHub.
"""
import hashlib
import math
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request

BASES = {
    "testnet": "https://api-testnet.gateapi.io/api/v4",
    "live": "https://api.gateio.ws/api/v4",
}


class GateError(Exception):
    pass


class Gate:
    def __init__(self, mode, key, secret):
        if mode not in BASES:
            raise ValueError(f"mod necunoscut: {mode}")
        if not key or not secret:
            raise ValueError(f"lipsesc cheile API pentru modul {mode}")
        self.mode, self.base, self.key, self.secret = mode, BASES[mode], key, secret.encode()
        self.prefix = urllib.parse.urlparse(self.base).path  # /api/v4

    def _req(self, method, path, query=None, body=None, signed=True):
        qs = urllib.parse.urlencode(query or {})
        payload = json.dumps(body) if body is not None else ""
        url = self.base + path + (f"?{qs}" if qs else "")
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if signed:
            ts = str(int(time.time()))
            hashed = hashlib.sha512(payload.encode()).hexdigest()
            msg = f"{method}\n{self.prefix}{path}\n{qs}\n{hashed}\n{ts}"
            headers.update({"KEY": self.key, "Timestamp": ts, "SIGN": hmac.new(self.secret, msg.encode(), hashlib.sha512).hexdigest()})
        req = urllib.request.Request(url, data=payload.encode() if body is not None else None, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                txt = r.read()
                return json.loads(txt) if txt else None
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:300]
            raise GateError(f"{method} {path} -> HTTP {e.code}: {detail}") from None

    # --- public ---
    def contract(self, c):
        return self._req("GET", f"/futures/usdt/contracts/{c}", signed=False)

    def contracts(self):
        return {x["name"] for x in self._req("GET", "/futures/usdt/contracts", signed=False)}

    def tickers(self):
        return self._req("GET", "/futures/usdt/tickers", signed=False)

    def last(self, c):
        return float(self._req("GET", "/futures/usdt/tickers", {"contract": c}, signed=False)[0]["last"])

    # --- cont ---
    def account(self):
        return self._req("GET", "/futures/usdt/accounts")

    def position(self, c):
        try:
            return self._req("GET", f"/futures/usdt/positions/{c}")
        except GateError as e:
            if "POSITION_NOT_FOUND" in str(e) or "404" in str(e):
                return {"size": 0}
            raise

    def positions(self):
        return [p for p in self._req("GET", "/futures/usdt/positions") if int(p.get("size", 0)) != 0]

    def set_leverage(self, c, lev):
        # leverage > 0 = marja izolata cu acel levier
        return self._req("POST", f"/futures/usdt/positions/{c}/leverage", {"leverage": str(int(lev))})

    # --- ordine ---
    def market_buy(self, c, contracts, tag="t-radar"):
        return self._req("POST", "/futures/usdt/orders", body={"contract": c, "size": int(contracts), "price": "0", "tif": "ioc", "text": tag})

    def close_position(self, c, tag="t-radar-close"):
        return self._req("POST", "/futures/usdt/orders", body={"contract": c, "size": 0, "price": "0", "tif": "ioc", "close": True, "text": tag})

    def place_stop(self, c, trigger_price):
        """Stop-loss pe exchange pentru o pozitie LONG: cand pretul mark <= trigger, inchide tot la market."""
        body = {
            "initial": {"contract": c, "size": 0, "price": "0", "tif": "ioc", "close": True, "text": "t-radar-sl"},
            "trigger": {"strategy_type": 0, "price_type": 1, "price": str(trigger_price), "rule": 2, "expiration": 0},
            "order_type": "close-long-position",
        }
        return self._req("POST", "/futures/usdt/price_orders", body=body)["id"]

    def open_stops(self, c):
        return self._req("GET", "/futures/usdt/price_orders", {"status": "open", "contract": c})

    def cancel_stop(self, oid):
        return self._req("DELETE", f"/futures/usdt/price_orders/{oid}")

    def cancel_all_stops(self, c):
        return self._req("DELETE", "/futures/usdt/price_orders", {"contract": c})

    def last_close(self, c):
        res = self._req("GET", "/futures/usdt/position_close", {"contract": c, "limit": 1})
        return res[0] if res else None

    # --- spot ---
    def spot_pairs(self):
        return {x["id"] for x in self._req("GET", "/spot/currency_pairs", signed=False) if x.get("trade_status", "tradable") == "tradable"}

    def spot_pair(self, p):
        return self._req("GET", f"/spot/currency_pairs/{p}", signed=False)

    def spot_last(self, p):
        return float(self._req("GET", "/spot/tickers", {"currency_pair": p}, signed=False)[0]["last"])

    def spot_balances(self):
        out = {}
        for a in self._req("GET", "/spot/accounts"):
            out[a["currency"]] = float(a.get("available") or 0) + float(a.get("locked") or 0)
        return out

    def spot_market_buy(self, p, usdt, tag="t-radar-ma50"):
        # la cumparare market, amount = suma in USDT
        return self._req("POST", "/spot/orders", body={"currency_pair": p, "type": "market", "side": "buy", "amount": f"{usdt:.2f}", "time_in_force": "ioc", "text": tag})

    def spot_market_sell(self, p, base_amount_str, tag="t-radar-ma50"):
        # la vanzare market, amount = cantitatea de moneda
        return self._req("POST", "/spot/orders", body={"currency_pair": p, "type": "market", "side": "sell", "amount": base_amount_str, "time_in_force": "ioc", "text": tag})


def round_to(price, step):
    step = float(step)
    if step <= 0:
        return price
    decimals = max(0, len(f"{step:.12f}".rstrip("0").split(".")[1]) if "." in f"{step:.12f}".rstrip("0") else 0)
    return round(round(price / step) * step, decimals)


def floor_dec(x, decimals):
    f = 10 ** int(decimals)
    return f"{math.floor(x * f) / f:.{int(decimals)}f}"
