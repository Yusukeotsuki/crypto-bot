"""Diagnostics added after the main comparison. Not tradable filters."""
import pandas as pd
import numpy as np
import run as r

def analyze():
    data=pd.read_csv(r.OUT/'daily.csv')
    rows=[]
    for label,(a,b) in r.PERIODS.items():
        m=data[data.period==label].set_index('date')
        ref=m[m.rule=='base']
        for name in ['only','exclude']:
            z=m[m.rule==name]
            target=z.weight.mean()
            lo,hi=0.,1.
            assert target<=ref.weight.mean()
            for _ in range(60):
                f=(lo+hi)/2
                exposure=(f*ref.invested/(1-f+f*ref.pre_nav)).mean()
                if exposure>target: hi=f
                else: lo=f
            assert abs(target-exposure)<1e-9
            rows.append(dict(period=label,rule=name,mean_exposure=target,
                             active_sleeve=f,matched_base=f*(ref.nav.iloc[-1]-1),actual=z.nav.iloc[-1]-1))
    print(pd.DataFrame(rows).round(5))
    pd.DataFrame(rows).to_csv(r.OUT/'exposure.csv',index=False)
    # Same 5-day holding time, momentum-on days only. One independent
    # hypothetical bet per signal; these are not stitched into a portfolio.
    rows=[]
    for c in r.COINS:
        d=r.features(r.inputs(c))
        for label,(a,b) in r.PERIODS.items():
            z=d.loc[a:b].iloc[:-6].copy()
            z['net5']=d.open.shift(-6)/d.open.shift(-1)*(1-r.COST[c])/(1+r.COST[c])-1
            for k in ['first','late','normal']:
                t=z[(z.base==1)&z[k]]
                rows.append(dict(coin=c,period=label,kind=k,n=len(t),mean=t.net5.mean(),median=t.net5.median()))
    print(pd.DataFrame(rows).round(4))
    pd.DataFrame(rows).to_csv(r.OUT/'conditional.csv',index=False)

def test_inputs_and_causality():
    for c in r.COINS:
        p=r.inputs(c)
        d=r.features(p)
        for stop in ['2023-01-01','2024-03-20','2025-08-23']:
            cols=['first','late','normal','base','only','exclude','ensemble']
            pd.testing.assert_frame_equal(d.loc[:stop,cols],r.features(p.loc[:stop])[cols])
        for i in range(510,len(p),23):
            prices=p.close.to_numpy()
            flags=[]
            for h in (28,56,90):
                ret=[prices[j]/prices[j-h]-1 for j in range(i-364,i+1)]
                flags.append(ret[-1]>=sorted(ret)[243])
            assert d.base.iloc[i]==flags[0]
            assert abs(d.ensemble.iloc[i]-sum(flags)/3)<1e-10
        assert not (d['first']&d.late).any()
        assert not d.loc['2022-01-01':,'fr'].isna().any()
        for period,(a,b) in r.PERIODS.items():
            z=d.loc[a:b]
            path=r.simulate(z,np.ones(len(z)),r.COST[c])
            expected=z.close.iloc[-1]/z.open.iloc[0]*(1-r.COST[c])/(1+r.COST[c])
            assert abs(expected-path.nav.iloc[-1])<1e-10
    e=pd.read_csv(r.OUT/'events.csv')
    for (period,c,k),z in e.groupby(['period','coin','kind']):
        dates=pd.to_datetime(z.date)
        assert (dates.diff().dropna().dt.days>=10).all()
        assert (dates+pd.Timedelta(days=11)).max()<=pd.Timestamp(r.PERIODS[period][1])
    print("Data, causality, momentum, holding costs and event spacing OK")
if __name__=='__main__':
    test_inputs_and_causality()
    analyze()
