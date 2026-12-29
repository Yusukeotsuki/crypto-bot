"""Check the saved public run summary; optionally check two fresh RPC replays."""
import csv
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
saved = json.loads((HERE/'results.json').read_text())
cases = saved['cases']
with (HERE/'cases.csv').open() as f:
    assert [r['tx'] for r in cases] == [r['tx'] for r in csv.DictReader(f)]
assert len(cases) == 12
assert sum(int(r['net_weth_wei']) > 0 for r in cases) == 1
assert sum(int(r['net_weth_wei']) == 0 for r in cases) == 10
assert [r['flags'] for r in cases if int(r['net_weth_wei']) > 0] == ['burn']
assert sum(saved['summaries'][1]['counts'].values()) == 289
assert saved['summaries'][1]['blocks'] == [76931539,76931550]
print('Fixed sample metadata and signs verified.')
if len(sys.argv) != 1:
    if len(sys.argv) != 3:
        raise SystemExit('Pass both cases.json and dec30.json, in that order')
    fixed, other = (json.loads(Path(p).read_text()) for p in sys.argv[1:])
    assert [fixed['summary'], other['summary']] == saved['summaries']
    assert len(fixed['records']) == len(cases)
    for r, old in zip(fixed['records'],cases):
        for field in ['tx','block','selector','label','flags']:
            assert r[field] == old[field], (old['tx'],field)
        assert r['weth_wei'] == int(old['net_weth_wei'])
        assert r['fee_wei'] == int(old['fee_wei'])
    print('Both RPC summaries and all selected receipts agree.')
