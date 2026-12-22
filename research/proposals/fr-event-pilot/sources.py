"""Fetch public archives or verify existing snapshots. No accounts or orders."""
import hashlib
from io import BytesIO
import json
from pathlib import Path
from urllib.request import urlopen
import pandas as pd

ROOT=Path(__file__).parent
HASH=json.loads((ROOT/'hashes.json').read_text())
SPOT='https://raw.githubusercontent.com/finom/static-klines/900d01f2d22c53f52cd2b19098e4177971648e85/.klines-cache/'
FR={
    'BTC0':'6ca19296c32dc3beabc5016dfec52e38/raw/45cecbc145b039076f5ad743d3f19e184580b0aa',
    'BTC1':'dd035f817408d6914f0590b97d4dfe81/raw',
    'ETH0':'aac0618144872881c9f0ed0b08303224/raw/b1e216fcbee503fb67deb27fb409c3b67ad121ca',
    'ETH1':'9463b3c973ad901e69c92f9a80743e88/raw/b0de4c49856d45dda524d704c23a3ff7cdf29afd',
    'SOL0':'06adf7f9545e3211798b14af2adf9955/raw',
}

def fetch(url):
    with urlopen(url,timeout=45) as response:
        return response.read()

def load(key):
    if key in FR:
        buf=fetch('https://gist.githubusercontent.com/vadim-isakov/'+FR[key])
        t=pd.read_csv(BytesIO(buf),float_precision='round_trip',encoding='utf-8-sig')
        t=t[['fundingTime','fundingRate']].copy()
        t.columns=['ms','rate']
        cutoff=1773331200000 if key.endswith('1') else 1773561600000
        return t[t.ms<=cutoff]
    rows=[]
    for year in range(2020 if key=='SOL' else 2018,2027,2):
        for row in json.loads(fetch(f'{SPOT}{key}USDT/1d/{year}-01-01.json')):
            if row[0]<=1797811200000:
                rows.append([row[0],*[float(row[i]) for i in (1,4,7,10)]])
    return pd.DataFrame(rows,columns=['ms','open','close','quote','takerbuy'])

def verify(key,t):
    data=t.to_csv(index=False,float_format='%.10f',lineterminator='\n').encode()
    if hashlib.sha256(data).hexdigest()!=HASH[key]:
        raise ValueError(f'{key}: data mismatch. Stop and review archive revisions.')

def prepare():
    path=ROOT/'data'
    path.mkdir(exist_ok=True)
    for key in HASH:
        p=path/f'{key}.csv'
        t=pd.read_csv(p,float_precision='round_trip') if p.exists() else load(key)
        verify(key,t)
        if not p.exists(): t.to_csv(p,index=False)
        print(key,len(t),'verified')

if __name__=='__main__': prepare()
