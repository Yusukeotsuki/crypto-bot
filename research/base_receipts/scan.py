"""Base receipt triage, read only. Amounts in wei. No signing or order methods."""
import argparse
import csv
import json
import re
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

WETH = '0x4200000000000000000000000000000000000006'
CBBTC = '0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf'
TRANSFER = '0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef'
REFILL = '0xeb722ef3dbafc24e43f4627f9b306563a93d546865b49eb1e64fbaffdab73d5c'
ZORA = '0x35b5031218696db1dfd903223a47f38e66a1998e14a942a5d60fddaa49a685fc'
BRIDGE = '0x02ae4716b9d5d48db1445814b0ede39f5c28264b'
ZERO = '0x' + '0' * 40
METHODS = {'eth_chainId', 'eth_getBlockByNumber', 'eth_getBlockReceipts',
           'eth_getTransactionReceipt', 'eth_getTransactionByHash'}


def rpc(method, *params):
    if method not in METHODS:
        raise ValueError('read method not allowed')
    body = json.dumps(dict(jsonrpc='2.0', id=1, method=method, params=params)).encode()
    req = urllib.request.Request('https://base-rpc.publicnode.com', body,
                                 {'Content-Type': 'application/json', 'User-Agent': 'base-receipts-research/1.0'})
    for delay in (.4, 1.5, 4):
        time.sleep(delay)
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                obj = json.load(r)
        except urllib.error.HTTPError as exc:
            problem = f'HTTP {exc.code}'
            if exc.code not in (429, 500, 502, 503, 504):
                break
            continue
        except (OSError, ValueError) as exc:
            problem = type(exc).__name__
            continue
        if obj.get('result') is not None:
            return obj['result']
        problem = str(obj.get('error', {}).get('code', 'no result'))
        if problem == '-32601':
            break
    raise RuntimeError(f'{method}: {problem}')


def number(s):
    return int(s, 16) if isinstance(s, str) else int(s)


def costs(receipt):
    # Unknown fee components are not silently turned into a profit.
    fields = ('gasUsed', 'effectiveGasPrice', 'l1Fee')
    if any(receipt.get(k) is None for k in fields):
        return None
    op = receipt.get('operatorFee')
    if op is None and any(number(receipt.get(k) or 0) for k in
                          ('operatorFeeScalar', 'operatorFeeConstant')):
        return None
    return (number(receipt['gasUsed']) * number(receipt['effectiveGasPrice'])
            + number(receipt['l1Fee']) + number(op or 0))


def classify(tx, receipt):
    if (tx['hash'].lower() != receipt['transactionHash'].lower()
            or tx['blockHash'] != receipt['blockHash']):
        raise ValueError('transaction/receipt mismatch')
    src, dst = tx['from'].lower(), (tx['to'] or '').lower()
    delta = Counter()
    flows = Counter()
    flags = set()
    for item in receipt['logs']:
        topics = [v.lower() for v in item['topics']]
        if not topics:
            continue
        if topics[0] == REFILL:
            flags.add('refill')
        if topics[0] == ZORA:
            flags.add('distribution')
        if topics[0] != TRANSFER or len(topics) < 3:
            continue
        a, b = ('0x' + v[-40:] for v in topics[1:3])
        token = item['address'].lower()
        if len(topics) != 3 or len(item['data']) != 66:
            if src in (a, b):
                flags.add('nonstandard_or_nft')
            continue
        amount = number(item['data'])
        if not amount:
            continue
        if a == src and token != WETH:
            flags.add('burn' if b == ZERO else 'other_out')
        if b == src and token != WETH:
            flags.add('other_in')
        if token in (WETH, CBBTC):
            flows[token, a] -= amount
            flows[token, b] += amount
        if token == WETH:
            delta[a] -= amount
            delta[b] += amount
    if dst == BRIDGE:
        flags.add('refill')
    if number(tx['value']):
        flags.add('native_out')
    success = number(receipt['status']) == 1
    fee = costs(receipt)
    if fee is None:
        flags.add('fee_gap')
    # Failed calls cost gas. A displayable excess is never certified as profit.
    proxy = None if fee is None else delta[src] - fee - (number(tx['value']) if success else 0)
    if not success:
        label = 'failed'
    elif flags:
        label = 'review'
    elif proxy is not None and proxy > 0:
        label = 'unclassified'
    else:
        label = 'no_excess'
    return dict(block=number(receipt['blockNumber']), tx=tx['hash'], sender=src,
                target=dst, selector=tx['input'][:10].lower(), label=label,
                flags=','.join(sorted(flags)), weth_wei=delta[src], fee_wei=fee,
                partial_wei=proxy, weth_seen=bool(delta), target_cbbtc_sats=flows[CBBTC, dst])


def summarize(rows):
    groups = defaultdict(list)
    for r in rows:
        groups[r['target'], r['selector']].append(r)
    ranking = []
    for (target, method), items in groups.items():
        hits = [r for r in items if r['label'] == 'unclassified']
        if not hits:
            continue
        # Include failures and no-payment calls, not just WETH hits.
        complete = all(r['fee_wei'] is not None and r['label'] != 'review' for r in items)
        total = sum(r['partial_wei'] for r in items) if complete else None
        best = max(hits, key=lambda r: r['partial_wei'])
        counts = Counter(r['sender'] for r in hits)
        per_sender = Counter()
        if complete:
            for r in items:
                per_sender[r['sender']] += r['partial_wei']
        repeated = sum(n >= 2 and per_sender[s] > 0 for s, n in counts.items())
        ranking.append(dict(target=target, selector=method, calls=len(items),
                            positive_calls=len(hits), senders=len(counts),
                            failed=sum(r['label'] == 'failed' for r in items),
                            repeat_positive_senders=repeated if complete else None,
                            partial_wei=total, best_tx=best['tx'],
                            without_best_wei=total-best['partial_wei'] if complete else None,
                            double_fee_wei=total-sum(r['fee_wei'] for r in items) if complete else None,
                            route='repeat' if repeated >= 2 else 'single_or_incomplete'))
    return sorted(ranking, key=lambda r: -r['positive_calls'])


def collect(start, count):
    if not 1 <= count <= 100:
        raise ValueError('choose 1..100 blocks per request')
    last = number(rpc('eth_getBlockByNumber', 'finalized', False)['number'])
    if start is None:
        start = last - count + 1
    if start < 0 or start + count - 1 > last:
        raise ValueError('outside finalized blocks')
    parent = None
    for n in range(start, start + count):
        block = rpc('eth_getBlockByNumber', hex(n), True)
        if number(block['number']) != n or (parent and block['parentHash'] != parent):
            raise ValueError('non-contiguous range')
        parent = block['hash']
        recs = rpc('eth_getBlockReceipts', hex(n))
        by_hash = {r['transactionHash']: r for r in recs}
        txs = block['transactions']
        if len(by_hash) != len(recs) or len(txs) != len(recs):
            raise ValueError('incomplete receipts')
        for tx in txs:
            if tx['blockHash'] != parent:
                raise ValueError('wrong block')
            if number(tx.get('type', '0x0')) != 126:
                yield classify(tx, by_hash[tx['hash']])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--start', type=int)
    ap.add_argument('--count', type=int, default=12)
    ap.add_argument('--cases', action='store_true')
    ap.add_argument('--out', type=Path, required=True)
    opts = ap.parse_args()
    if number(rpc('eth_chainId')) != 8453:
        raise ValueError('not Base')
    if opts.cases:
        with Path(__file__).with_name('cases.csv').open() as f:
            hashes = [r['tx'] for r in csv.DictReader(f)]
        rows = []
        for h in hashes:
            if not re.fullmatch(r'0x[0-9a-f]{64}', h):
                raise ValueError('bad hash')
            tx = rpc('eth_getTransactionByHash', h)
            if tx['hash'] != h:
                raise ValueError('unexpected tx')
            rows.append(classify(tx, rpc('eth_getTransactionReceipt', h)))
    else:
        rows = list(collect(opts.start, opts.count))
    if not rows or len(set(r['tx'] for r in rows)) != len(rows):
        raise ValueError('empty or duplicate sample')
    report = dict(blocks=[min(r['block'] for r in rows), max(r['block'] for r in rows)],
                  sample='selected' if opts.cases else 'consecutive',
                  counts=Counter(r['label'] for r in rows),
                  weth_calls=sum(r['weth_seen'] for r in rows), groups=summarize(rows))
    print(json.dumps(report, sort_keys=True))
    if opts.cases:
        for r in rows:
            print(r['tx'], r['block'], r['selector'], r['label'], r['flags'], r['weth_wei'], r['fee_wei'])
    opts.out.write_text(json.dumps(dict(summary=report, records=rows), indent=2)+'\n')


if __name__ == '__main__':
    main()
