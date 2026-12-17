"""過去の値動きの取得と保存（バックテスト用）。

bitbank の公開データだけを使う。取れなかった日があれば止まる。作り物で埋めない。
確定した過去の日は保存しておき、次回は取り直さない。
"""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .bitbank import Bitbank, BitbankError, _merge
from .momentum_account import PAIRS
from .signals import MOM_BARS
from .util import D

UTC = timezone.utc


def day_keys(start_ms: int, end_ms: int) -> list[str]:
    """start〜end を含む日付キー（YYYYMMDD）。日付の区切りの違いを吸収するため前後1日を足す。"""
    d = datetime.fromtimestamp(start_ms / 1000, UTC).date() - timedelta(days=1)
    last = datetime.fromtimestamp(end_ms / 1000, UTC).date() + timedelta(days=1)
    out = []
    while d <= last:
        out.append(d.strftime("%Y%m%d"))
        d += timedelta(days=1)
    return out


class Store:
    """銘柄ごとに1ファイル。{"keys": 取得済みで確定したキー, "bars": 足}"""

    def __init__(self, root: str | Path):
        self.root = Path(root)

    def _path(self, pair: str, ctype: str) -> Path:
        return self.root / f"{pair}.{ctype}.json"

    def load(self, pair: str, ctype: str) -> dict:
        p = self._path(pair, ctype)
        if not p.exists():
            return {"keys": [], "bars": []}
        return json.loads(p.read_text(encoding="utf-8"))

    def save(self, pair: str, ctype: str, keys: set, bars: list) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self._path(pair, ctype).write_text(json.dumps({"keys": sorted(keys), "bars": bars}), encoding="utf-8")


_local = threading.local()


def _client(pause: float) -> Bitbank:
    if not hasattr(_local, "c"):
        _local.c = Bitbank(pause=pause)
    return _local.c


def fetch_candles(store: Store, pair: str, ctype: str, keys: list[str], final: set[str],
                  workers: int = 3, pause: float = 0.2, client_factory=_client) -> tuple[list, int]:
    """keys のうち未取得のものを取り、保存する。final に入っているキーだけを「確定済み」として覚える。

    戻り値: (全部の足, 今回取りにいった件数)
    """
    saved = store.load(pair, ctype)
    have, bars = set(saved["keys"]), saved["bars"]
    todo = [k for k in keys if k not in have]

    def one(key):
        try:
            return key, client_factory(pause).candles(pair, ctype, key)
        except BitbankError as e:
            return key, e

    for at in range(0, len(todo), 120):                       # 途中で止まっても、取れた分は残す
        chunks, failed = {}, []
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for key, res in ex.map(one, todo[at:at + 120]):
                if isinstance(res, Exception):
                    failed.append(key)
                else:
                    chunks[key] = res
        error = None
        for key in failed:                                    # 失敗したものは1件ずつもう一度
            k, res = one(key)
            if isinstance(res, Exception):
                error = BitbankError(f"{pair} {ctype} {key} を取得できませんでした: {res}")
                break
            chunks[k] = res
        bars = _merge([bars, *chunks.values()])
        have |= set(chunks) & final
        store.save(pair, ctype, have, bars)
        if error:
            raise error
    return bars, len(todo)


def first_year(start_ms: int) -> int:
    return datetime.fromtimestamp((start_ms - MOM_BARS * D) / 1000, UTC).year


def momentum_daily(client: Bitbank, pair: str, day: int, completed: list) -> list:
    """毎時処理で取得した日足を再利用し、不足する過去年だけを追加する。"""
    if not completed:
        return []
    earliest = datetime.fromtimestamp(completed[0][5] / 1000, UTC).year
    try:
        previous = [client.candles(pair, "1day", str(y)) for y in range(first_year(day), earliest)]
    except (BitbankError, ValueError, KeyError, IndexError, TypeError) as exc:
        print(f"モメンタム用の日足を取得できませんでした {pair} {type(exc).__name__}")
        return []
    return _merge([*previous, completed])


def download(store: Store, cfg: dict, start_ms: int, end_ms: int, now_ms: int, client: Bitbank | None = None,
             workers: int = 3, log=print, client_factory=_client) -> dict:
    """バックテストに必要な日足と1時間足をそろえる。

    戻り値: {"daily": {銘柄: 足}, "hourly": {銘柄: 足}, "notes": [...]}
    常に見る銘柄は全期間。それ以外は、1日の売買代金が基準の半分を超えた日がある銘柄だけ、その前後を取る。
    """
    client = client or Bitbank()
    u = cfg["universe"]
    always = list(u["always"])
    all_pairs = sorted(p for p in client.tickers() if p.endswith("_jpy") and p not in u.get("exclude", []))
    years = range(datetime.fromtimestamp(start_ms / 1000, UTC).year - 1,
                  datetime.fromtimestamp(end_ms / 1000, UTC).year + 1)
    this_year = datetime.fromtimestamp(now_ms / 1000, UTC).year
    daily, hourly, notes = {}, {}, []
    for pair in all_pairs:
        needed = range(first_year(start_ms), years.stop) if pair in PAIRS else years
        final_years = {str(y) for y in needed if y < this_year}
        daily[pair], _ = fetch_candles(store, pair, "1day", [str(y) for y in needed], final_years,
                                       workers=1, client_factory=client_factory)
    log(f"日足: {len(daily)}銘柄")

    final_days = {k for k in day_keys(start_ms - 400 * D, end_ms)
                  if datetime.strptime(k, "%Y%m%d").replace(tzinfo=UTC).timestamp() * 1000 + 3 * D <= now_ms}
    warm, tail = 11 * D, (cfg["baseline"]["max_hold_days"] + 2) * D
    threshold = u["min_turnover_jpy"] * 0.5
    for pair in all_pairs:
        if pair in always:
            lo, hi = start_ms - warm, end_ms
        else:
            hot = [b[5] for b in daily[pair] if start_ms - D <= b[5] < end_ms and b[3] * b[4] >= threshold]
            if not hot:
                continue
            lo, hi = max(min(hot) - warm, start_ms - warm), min(max(hot) + D + tail, end_ms)
        bars, n = fetch_candles(store, pair, "1hour", day_keys(lo, hi), final_days, workers=workers,
                                client_factory=client_factory)
        hourly[pair] = [b for b in bars if lo - D <= b[5] < end_ms]
        log(f"1時間足: {pair} {len(hourly[pair])}本（今回取得 {n}日分）")
    missing = [p for p in always if not hourly.get(p)]
    if missing:
        raise BitbankError(f"常に見る銘柄のデータがありません: {missing}")
    notes.append(f"現在 bitbank に上場している円建て{len(all_pairs)}銘柄が対象。期間中に上場廃止になった銘柄は含まれない。")
    return {"daily": {p: daily[p] for p in hourly}, "hourly": hourly, "notes": notes}
