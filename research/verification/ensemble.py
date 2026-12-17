"""オフライン検証。python -m research.verification.ensemble [--derivatives]
初回は公開履歴を hist/ 以下に取得する。運用中のファイルや判断には一切触れない。
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import time
from collections import defaultdict
from datetime import date
from pathlib import Path
from statistics import fmean
from math import isfinite
from zipfile import ZipFile

import requests

from cbot import ensemble, momentum
from cbot.util import D

H = D // 24
EPOCH = date(1970, 1, 1)
FIVE = ("BTC", "XRP", "ETH", "SOL", "DOGE")
FILTERS = ("funding", "oi", "either", "both")


def ms(day):
    return (date.fromisoformat(day) - EPOCH).days * D


def cached(path, url):
    if not path.exists():
        path.parent.mkdir(exist_ok=True, parents=True)
        for attempt in range(3):
            try:
                res = requests.get(url, timeout=40)
                res.raise_for_status()
                path.write_bytes(res.content)
                break
            except requests.RequestException:
                if attempt == 2:
                    raise
                time.sleep(2 ** attempt)
        time.sleep(.25)
    return path.read_bytes()


def spot(root, symbol, start, end):
    pair = symbol.lower() + "_jpy"
    rows = []
    for year in range(2023 if symbol in ("BTC","ETH") else 2024, 2027):
        url = f"https://public.bitbank.cc/{pair}/candlestick/1day/{year}"
        raw = json.loads(cached(root / "cache" / f"{pair}-{year}.json", url))
        bars = raw if isinstance(raw,list) else raw["data"]["candlestick"][0]["ohlcv"]
        rows.extend([float(o),float(h),float(l),float(c),float(v),int(t)]
                    for o,h,l,c,v,t in bars if start-459*D <= int(t) < end)
    if [r[5] for r in rows] != list(range(start-459*D,end,D)):
        raise ValueError(f"{pair} 不連続な日足")
    if any(not isfinite(r[j]) or r[j] <= 0 for r in rows for j in (0, 3)):
        raise ValueError("価格異常")
    return rows


def funding(root, symbol):
    # Binance USD-M 無期限。実際の精算時刻を UTC 日付で集計。
    values = defaultdict(list)
    for year in range(2024,2027):
        for month in range(1,12 if year==2026 else 13):
            key = f"{symbol}USDT-fundingRate-{year}-{month:02d}.zip"
            url = f"https://data.binance.vision/data/futures/um/monthly/fundingRate/{symbol}USDT/{key}"
            with ZipFile(io.BytesIO(cached(root/key,url))) as z:
                for row in csv.DictReader(z.read(key[:-4]+".csv").decode().splitlines()):
                    ts = int(row["calc_time"])
                    if int(row["funding_interval_hours"]) != 8:
                        raise ValueError("精算間隔の変更あり")
                    values[ts//D*D].append((ts,float(row["last_funding_rate"])))
    if any(sorted(t % D // (8*H) for t,_ in v) != [0,1,2] for v in values.values()):
        raise ValueError("精算時刻の欠損または重複")
    return {d:sum(x for _,x in v) for d,v in values.items()}


def interest(root, symbol):
    # OKX 無期限、ドル建て評価額ではなく通貨数量の列を使う。
    data = {}
    for i in range(11):
        end = ms("2026-12-16") - i*97*D
        url = ("https://www.okx.com/api/v5/rubik/stat/contracts/open-interest-history"
               f"?instId={symbol}-USDT-SWAP&period=1D&end={end}")
        rows = json.loads(cached(root/f"{symbol}page{end}.json",url))["data"]
        for ts,_,coins,_ in rows:
            data[int(ts)] = float(coins)
    return data


def flags(t, rates, oi):
    """t日の始値の前に判明したデータだけ。OIは日付ラベルから32時間を空ける。"""
    def hot(series):
        if not all(map(isfinite,series)):
            raise ValueError("指標異常")
        return series[-1] > 0 and series[-1] > sorted(series[:-1])[80]
    days = range(t-90*D,t+D,D)
    f = hot([rates[d-D] for d in days])
    stamps = [d-32*H for d in days]
    o = hot([oi[u]/oi[u-7*D]-1 for u in stamps])
    return dict(funding=f,oi=o,either=f or o,both=f and o)


def evaluate(root, symbols, start, end, use_filters=False, mult=1):
    nav = defaultdict(list)
    flagged = defaultdict(list)
    for symbol in symbols:
        bars = spot(root,symbol,start,end)
        closes = [r[3] for r in bars]
        models = {n:momentum.tranche_weights(momentum.momentum_on(closes,n)) for n in (28,56,90)}
        blend = [None]*458 + [sum(round(w[i]*5) for w in models.values())/15
                              for i in range(458,len(bars))]
        weights = {"hold":[1.]*len(bars),"m28":models[28],"blend":blend}
        for i in (458,len(bars)//2+229,len(bars)-2):
            if ensemble.judge(bars[:i+1])["weight"] != blend[i]:
                raise AssertionError("日次判定が不一致")
        if use_filters:
            rates = funding(root/"archive",symbol)
            oi = interest(root/"archive",symbol)
            for name in FILTERS:
                weights[name] = blend.copy()
            for i in range(459,len(bars)):
                marks = flags(bars[i][5],rates,oi)
                for name,hit in marks.items():
                    if hit:
                        weights[name][i-1] *= .5
                    if blend[i-1]>0:
                        flagged[name].append((hit,bars[i][3]/bars[i][0]-1))
        cost = (.0015 if symbol=="BTC" else .0017)*mult
        for name,w in weights.items():
            equity = momentum.simulate(bars,w,cost,459)["equity"]
            if symbol=="BTC" and name=="hold":
                nav["BTC_hold"].append(equity)
            nav[name].append(equity)
    results = {name:momentum.metrics([fmean(x) for x in zip(*series)]) for name,series in nav.items()}
    # 銘柄日。複数の銘柄が同じ日に下がっても独立試行とは見なさない。
    for name,sample in flagged.items():
        for hit,key in [(True,"hot"),(False,"other")]:
            changes=[x for mark,x in sample if mark==hit]
            results[name][key]={"days":len(changes),"falls_5pct":sum(x<=-.05 for x in changes)}
    return results


def run(root, extra):
    results = {"five":evaluate(root,FIVE,ms("2026-03-01"),ms("2026-12-17"))}
    if extra:
        for name,start,end,mult in [
            ("all","2024-05-01","2026-12-01",1),
            ("early","2024-05-01","2026-01-01",1),
            ("late","2026-01-01","2026-12-01",1),
            ("double_cost","2024-05-01","2026-12-01",2),
        ]:
            results[name] = evaluate(root,("BTC","ETH"),ms(start),ms(end),True,mult)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache",type=Path,default=Path("hist/ensemble"))
    parser.add_argument("--derivatives",action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(args.cache,args.derivatives),indent=2,allow_nan=False))
