"""Check figures transcribed from the explorer. This is not an RPC replay."""
import csv
from pathlib import Path

HERE = Path(__file__).parent
with (HERE/'cases.csv').open() as f:
    cases = {r['case']:r['tx'] for r in csv.DictReader(f) if r['case']!='unreviewed'}

# Blockscout / Token transfers. Each number is in the stated token's smallest unit.
def check():
    split = (21074067781272, 8429627112509, 421481355625, 3793332200630)
    assert sum(split) == 33718508450036
    print(cases['zora_distribution'], 'WETH wei', sum(split), 'share %',
          [round(100*x/sum(split),4) for x in split], 'trade referral wei', 0)
    gross = 191678459381939 + 184246522521695
    assert gross == 375924981903634
    print(cases['lp_redeem'], 'WETH wei before LP cost', gross, 'fee wei',
          5854896881538, 'excluded due to LP burn')
    for key, borrowed, pool_a, pool_b, repaid, to_manager, gas in [
        ('lp_manager_65',4147038,2164294,1982809,4147038,65,11152385342859),
        ('lp_manager_239',14514914,928034,13587119,14514914,239,14332357058900),
    ]:
        assert pool_a+pool_b-repaid == to_manager and borrowed == repaid
        print(cases[key], 'cbBTC sats to LPManager',to_manager,
              'remaining from repurchase',pool_a+pool_b-repaid-to_manager,
              'sender ETH change in wei',-gas)
    print('Combined cbBTC sats to LPManager:',65+239,
          'Combined gas wei:',11152385342859+14332357058900)

if __name__=='__main__':
    check()
