"""Read-only historical research, Python 3.10+, numpy, pandas."""
from pathlib import Path
import numpy as np
import pandas as pd

ROOT=Path(__file__).parent
OUT=ROOT/'results'
COINS=['BTC','ETH','SOL']
PERIODS={'early':('2022-01-01','2023-12-31'),'late':('2024-01-01','2026-03-14')}
COST={'BTC':.0015,'ETH':.0017,'SOL':.0017}
def read(name):
    d=pd.read_csv(ROOT/'data'/f'{name}.csv')
    t=pd.to_datetime(d.ms,unit='ms')
    d.index=t.dt.round('min')
    assert (t-d.index).abs().max()<pd.Timedelta(seconds=1)
    assert d.index.is_unique and d.index.is_monotonic_increasing
    return d

def inputs(c):
    p=read(c).loc[:'2026-03-14']
    assert p.index.to_series().diff().dropna().eq(pd.Timedelta(days=1)).all()
    assert (p[['open','close','quote']]>0).all().all()
    r=read(c+'0').rate
    assert r.notna().all() and r.index.to_series().diff().dropna().dt.total_seconds().isin([7200,14400,28800]).all()
    if c!='SOL':
        ref=read(c+'1').rate
        assert len(ref)==3501 and (r.reindex(ref.index)==ref).all()
    # only whole UTC dates
    if r.index[0].hour!=0: r=r[r.index>=r.index[0].ceil('D')]
    p['fr']=r.resample('D').sum(min_count=1)
    return p

def features(p):
    p=p.copy()
    q=p.fr.shift(1).rolling(90).quantile(.9)
    hi=(p.fr>q)
    p['first']=hi & (hi.shift().rolling(7).sum()==0) & q.shift(7).notna()
    p['late']=hi.rolling(3).sum()==3
    p['normal']=(hi.rolling(8).sum()==0)&q.shift(7).notna()
    m=p.close.pct_change(28)
    p['base']=m.rolling(365).apply(lambda x: float(x[-1]>=np.partition(x,243)[243]),raw=True)
    p['hold']=1.
    slow=[p.base]
    for days in (56,90):
        ret=p.close.pct_change(days)
        slow.append(ret.rolling(365).apply(lambda x: float(x[-1]>=np.partition(x,243)[243]),raw=True))
    p['ensemble']=sum(slow)/3
    p['only']=p.base*p['first']
    p['exclude']=p.base*(~p.late)
    p['m20']=p.close.pct_change(20)
    p['vol']=p.close.pct_change().rolling(20).std()
    p['turn']=np.log(p.quote/p.quote.shift().rolling(20).mean())
    for h in (1,3,10): p[str(h)]=p.open.shift(-h-1)/p.open.shift(-1)-1
    return p

def events(d,c,label):
    # Offline matching. Distances never use the outcome.
    cols=['m20','vol','turn']+(['btc20'] if c!='BTC' else [])
    valid=d.iloc[:-11]
    x=valid[cols].to_numpy()
    x=(x-x.mean(0))/x.std(0)
    assert np.isfinite(x).all()
    for kind in ['first','late']:
        last=-100
        for i in np.flatnonzero(valid[kind]):
            if i-last<10: continue
            last=i
            ids=np.flatnonzero(valid.normal & (abs(np.arange(len(valid))-i)>10))
            dist=np.linalg.norm(x[ids]-x[i],axis=1)
            sel=np.argsort(dist)[:3]
            ctrl=ids[sel]
            assert len(ctrl)==3
            row=dict(period=label,coin=c,kind=kind,date=str(d.index[i].date()),fr=d.fr.iloc[i],
                     distance=dist[sel].mean(),controls=' '.join(str(t.date()) for t in valid.index[ctrl]))
            for col in cols:
                row[col]=x[i,cols.index(col)]-x[ctrl,cols.index(col)].mean()
            for h in ['1','3','10']:
                row['r'+h]=valid[h].iloc[i]
                row['control'+h]=valid[h].iloc[ctrl].mean()
                row['diff'+h]=row['r'+h]-row['control'+h]
            yield row

def summary(z):
    m=z.groupby(z.date.str[:7]).diff10.agg(['sum','size'])
    j=np.random.default_rng(20261222).integers(0,len(m),(10000,len(m)))
    v=m['sum'].values[j].sum(1)/m['size'].values[j].sum(1)
    low,high=np.quantile(v,[.025,.975])
    other=z[z.date.str[:7]!=m['sum'].idxmax()]
    return dict(n=len(z),months=len(m),avg=z.r10.mean(),median=z.r10.median(),win=(z.r10>0).mean(),
                ctrl=z.control10.mean(),delta=z.diff10.mean(),low=low,high=high,
                ex_best=other.diff10.mean(),d1=z.diff1.mean(),d3=z.diff3.mean(),distance=z.distance.mean())

def simulate(d,w,cost):
    cash,units=1.,0.
    path=[]
    for o,close,goal in zip(d.open,d.close,w):
        v=cash+units*o
        cur=units*o/v
        diff=0.
        if abs(cur-goal)>.05 or (goal==0 and units>0):
            diff=min(goal*v-units*o,cash/(1+cost))
            units=max(0,units+diff/o)
            cash=cash-diff-abs(diff)*cost
        assert cash>=-1e-9 and 0<=goal<=1
        path.append([cash+units*close,units*o/v,abs(diff)*cost,int(abs(diff)>1e-10),units*o,v])
    path[-1][0]-=units*d.close.iloc[-1]*cost
    path[-1][2]+=units*d.close.iloc[-1]*cost
    path[-1][3]+=int(units>1e-10)
    return pd.DataFrame(path,index=d.index,columns=['nav','weight','paid','trades','invested','pre_nav'])

def metrics(y):
    v=np.r_[1.,y.nav]
    r=v[1:]/v[:-1]-1
    return dict(total=v[-1]-1,cagr=v[-1]**(365/len(y))-1,drawdown=(v/np.maximum.accumulate(v)-1).min(),
                exposure=y.weight.mean(),sharpe=r.mean()/r.std()*np.sqrt(365) if r.std()>0 else 0,
                cost_over_initial=y.paid.sum(),trades=int(y.trades.sum()))

def main():
    from sources import prepare
    prepare()
    OUT.mkdir(exist_ok=True)
    pp={c:features(inputs(c)) for c in COINS}
    ev=[]; results=[]; paths=[]
    for label,(start,end) in PERIODS.items():
        for c,p in pp.items():
            p['btc20']=pp['BTC'].m20
            d=p.loc[start:end]
            assert len(d)==len(pd.date_range(start,end)) and not d[['base','fr']].isna().any().any()
            ev.extend(events(d,c,label))
        for scenario,factor,lag in [('standard',1,1),('double',2,1),('delay',1,2)]:
            for rule in ['hold','ensemble','base','only','exclude']:
                tracks=[]
                for c,p in pp.items():
                    d=p.loc[start:end]
                    w=p[rule].rolling(5).mean().shift(lag).loc[start:end]
                    y=simulate(d,w,COST[c]*factor)
                    results.append(dict(period=label,scenario=scenario,rule=rule,coin=c,**metrics(y)))
                    tracks.append(y)
                mix=sum(tracks)/len(tracks)
                mix.trades=sum(t.trades for t in tracks)
                mix.weight=mix.invested/mix.pre_nav
                results.append(dict(period=label,scenario=scenario,rule=rule,coin='mix',**metrics(mix)))
                if scenario=='standard': paths.append(mix.assign(period=label,rule=rule))
    e=pd.DataFrame(ev)
    e.to_csv(OUT/'events.csv',index=False)
    rows=[]
    for (period,kind),z in e.groupby(['period','kind']):
        for c in COINS+['mix']:
            rows.append(dict(period=period,kind=kind,coin=c,**summary(z if c=='mix' else z[z.coin==c])))
    pd.DataFrame(rows).to_csv(OUT/'matched.csv',index=False)
    pd.DataFrame(results).to_csv(OUT/'strategies.csv',index=False)
    pd.concat(paths).to_csv(OUT/'daily.csv',index_label='date')
    print(pd.DataFrame(rows).round(4).to_string(index=False))
    print(pd.DataFrame(results).query("coin=='mix'").round(4).to_string(index=False))
if __name__=='__main__': main()
