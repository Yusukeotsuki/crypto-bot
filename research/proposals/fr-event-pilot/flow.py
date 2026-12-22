"""Exploratory sample size audit. Do not update simulated accounts."""
import pandas as pd
import numpy as np
import run as r

def audit():
    rows=[]
    for c in r.COINS:
        p=r.inputs(c)
        q=p.fr.shift(1).rolling(90).quantile(.9)
        high=(p.fr>q)
        third=(high.rolling(3).sum()==3)&(high.shift(3)==False)&q.shift(3).notna()
        share=p.takerbuy.rolling(3).sum()/p.quote.rolling(3).sum()
        weak=(share<.5)&(share<share.shift(3))
        net=p.open.shift(-6)/p.open.shift(-1)*(1-r.COST[c])/(1+r.COST[c])-1
        for label,(start,end) in dict(pre=('2020-01-01','2021-12-31'),**r.PERIODS).items():
            subset=third.loc[start:end].iloc[:-6]
            last=-10
            for i in np.flatnonzero(subset):
                if i-last<5: continue
                last=i
                date=subset.index[i]
                rows.append(dict(period=label,coin=c,date=str(date.date()),weak=bool(weak[date]),
                                 share=share[date],prev_share=share.shift(3)[date],net5=net[date]))
    t=pd.DataFrame(rows)
    t.to_csv(r.OUT/'flow.csv',index=False)
    print(t.groupby(['period','weak']).net5.agg(['size','mean','median']))

def check_effect():
    x=pd.read_csv(r.OUT/'flow.csv')
    effects=[]
    for part,t in x.groupby('period'):
        months=t.date.str[:7]
        sums=t.groupby([months,'weak']).net5.agg(['size','sum']).unstack(fill_value=0)
        idx=np.random.default_rng(20261222).integers(len(sums),size=(10000,len(sums)))
        def means(flag):
            n=sums['size'][flag].values[idx].sum(axis=1)
            return sums['sum'][flag].values[idx].sum(axis=1)/np.where(n==0,np.nan,n)
        v=means(True)-means(False)
        lo,hi=np.nanquantile(v,[.025,.975])
        effects.append(dict(period=part,weak_n=int(t.weak.sum()),other_n=int((~t.weak).sum()),
                            weak=t[t.weak].net5.mean(),other=t[~t.weak].net5.mean(),
                            lo=lo,hi=hi,months=len(sums),valid=np.isfinite(v).sum()))
    print(pd.DataFrame(effects))
    pd.DataFrame(effects).to_csv(r.OUT/'flow_summary.csv',index=False)
    # Suppress only the third day's buy signal on weak flow.
    perf=[]
    for label,(a,b) in r.PERIODS.items():
        tracks=[]
        changed=0
        for c in r.COINS:
            d=r.features(r.inputs(c))
            share=d.takerbuy.rolling(3).sum()/d.quote.rolling(3).sum()
            high=d.fr>d.fr.shift(1).rolling(90).quantile(.9)
            skip=(high.rolling(3).sum()==3)&(~high.shift(3,fill_value=False))&(share<.5)&(share<share.shift(3))
            changed+=int((skip & (d.base==1)).loc[a:b].sum())
            w=(d.base*(~skip)).rolling(5).mean().shift(1)
            tracks.append(r.simulate(d.loc[a:b],w.loc[a:b],r.COST[c]))
        mix=sum(tracks)/3
        mix.weight=mix.invested/mix.pre_nav
        mix.trades=sum(track.trades for track in tracks)
        perf.append(dict(period=label,changed=changed,**r.metrics(mix)))
    print(perf)
    pd.DataFrame(perf).to_csv(r.OUT/'flow_strategy.csv',index=False)

if __name__=="__main__":
    audit()
    check_effect()
