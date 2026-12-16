"""bitbank の公開データ（口座もAPIキーも不要）を取得する。取れなかったものを作り物で埋めない。"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import requests

from .util import D, JST

PUBLIC = "https://public.bitbank.cc"


class BitbankError(RuntimeError):
    pass


class Bitbank:
    def __init__(self, pause: float = 0.12, session=None):
        self.s = session or requests.Session()
        self.s.headers.update({"User-Agent": "crypto-bot-paper/0.1"})
        self.pause = pause

    def _get(self, path: str, allow_missing: bool = False):
        last = ""
        for attempt in range(3):
            try:
                r = self.s.get(PUBLIC + path, timeout=15)
            except requests.RequestException as e:
                last = type(e).__name__
                time.sleep(1.5 * (attempt + 1))
                continue
            time.sleep(self.pause)
            if r.status_code == 200:
                body = r.json()
                if body.get("success") == 1:
                    return body["data"]
                last = f"code {body.get('data', {}).get('code')}"
                if allow_missing:
                    return None
                break
            if r.status_code == 404 and allow_missing:
                return None
            last = f"HTTP {r.status_code}"
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(1.5 * (attempt + 1))
                continue
            break
        raise BitbankError(f"bitbank {path}: {last}")

    def tickers(self) -> dict[str, dict]:
        out = {}
        for t in self._get("/tickers_jpy"):
            try:
                out[t["pair"]] = {"bid": float(t["buy"]), "ask": float(t["sell"]), "last": float(t["last"]),
                                  "vol": float(t["vol"]), "ts": int(t["timestamp"])}
            except (TypeError, ValueError, KeyError):
                continue                       # 値のない銘柄は使わない
        return out

    def candles(self, pair: str, ctype: str, key: str) -> list[list]:
        data = self._get(f"/{pair}/candlestick/{ctype}/{key}", allow_missing=True)
        if not data:
            return []
        rows = data["candlestick"][0]["ohlcv"]
        return [[float(o), float(h), float(l), float(c), float(v), int(ts)] for o, h, l, c, v, ts in rows]

    def depth(self, pair: str) -> dict:
        d = self._get(f"/{pair}/depth")
        return {"asks": [[float(p), float(q)] for p, q in d["asks"]],
                "bids": [[float(p), float(q)] for p, q in d["bids"]]}

    # ---- まとめて取る ----
    def hourly(self, pair: str, now_ms: int, days: int = 9) -> list[list]:
        now = datetime.fromtimestamp(now_ms / 1000, timezone.utc)
        keys = {(now - timedelta(days=i)).strftime("%Y%m%d") for i in range(days)}
        keys.add(now.astimezone(JST).strftime("%Y%m%d"))     # 日付の区切りがどちらの時刻でも拾えるように
        return _merge(self.candles(pair, "1hour", k) for k in sorted(keys))

    def daily(self, pair: str, now_ms: int, min_bars: int = 90) -> list[list]:
        year = datetime.fromtimestamp(now_ms / 1000, timezone.utc).year
        bars = self.candles(pair, "1day", str(year))
        if len(bars) < min_bars:
            bars = _merge([self.candles(pair, "1day", str(year - 1)), bars])
        return _merge([bars])


def _merge(chunks) -> list[list]:
    seen = {}
    for chunk in chunks:
        for bar in chunk:
            seen[bar[5]] = bar
    return [seen[k] for k in sorted(seen)]


def select_universe(tickers: dict, cfg: dict) -> list[str]:
    """常に見る銘柄に、売買代金の多い銘柄を足す。"""
    u = cfg["universe"]
    exclude = set(u.get("exclude", []))
    pairs = [p for p in u["always"] if p in tickers and p not in exclude]
    rest = sorted(((t["last"] * t["vol"], p) for p, t in tickers.items()
                   if p not in pairs and p not in exclude), reverse=True)
    for turnover, p in rest:
        if len(pairs) >= u["max_pairs"] or turnover < u["min_turnover_jpy"]:
            break
        pairs.append(p)
    return pairs


def fetch_market(client: Bitbank, cfg: dict, now_ms: int, extra: tuple = ()) -> dict:
    """戻り値: {"tickers": {...}, "pairs": [...], "raw": {pair: {"daily":..., "hourly":..., "depth":...}}}

    extra には保有中の銘柄を渡す。売買が細って候補から外れても、損切りの判定は続ける。
    """
    tickers = client.tickers()
    pairs = select_universe(tickers, cfg)
    pairs += [p for p in extra if p in tickers and p not in pairs]
    raw = {}
    for p in pairs:
        raw[p] = {"daily": client.daily(p, now_ms), "hourly": client.hourly(p, now_ms),
                  "depth": client.depth(p)}
    return {"tickers": tickers, "pairs": pairs, "raw": raw, "fetched_ms": now_ms}
