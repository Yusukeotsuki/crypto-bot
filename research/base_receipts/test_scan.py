import csv
import re
import unittest
from pathlib import Path
from unittest.mock import patch

import scan

A, B, C = ['0x'+n*40 for n in '123']


def transfer(src, dst, amount, token=scan.WETH):
    def topic(a):
        return '0x'+a[2:].zfill(64)
    return {'address': token, 'topics': [scan.TRANSFER, topic(src), topic(dst)],
            'data': '0x'+format(amount, '064x')}


def call(k=1, sender=A, logs=(), failed=False, value=0):
    tx = {'hash': hex(k), 'blockHash': 'block', 'from': sender,
          'to': C, 'input': '0x01020304', 'value': hex(value)}
    r = {'transactionHash': hex(k), 'blockHash': 'block', 'blockNumber': '0x11',
         'logs': logs, 'status': int(not failed), 'gasUsed': 2,
         'effectiveGasPrice': 3, 'l1Fee': '0x4'}
    return scan.classify(tx, r)


class TestScan(unittest.TestCase):
    def test_stranger(self):
        self.assertEqual(call(logs=[transfer(C, B, 200)])['partial_wei'], -10)

    def test_redeem(self):
        rows = [transfer(C, A, 40), transfer(A, scan.ZERO, 1, B)]
        self.assertEqual(call(logs=rows)['flags'], 'burn')
        self.assertEqual(call(logs=rows)['label'], 'review')

    def test_refill_and_distribution(self):
        for sig in (scan.REFILL, scan.ZORA):
            self.assertEqual(call(logs=[{'topics':[sig]},transfer(C,A,999)])['label'], 'review')

    def test_negative_and_missing(self):
        self.assertEqual(call(logs=[transfer(C,A,20),transfer(A,C,15)])['partial_wei'], -5)
        self.assertIsNone(scan.costs({'gasUsed': 1,'effectiveGasPrice': 1}))
        self.assertEqual(call(logs=[transfer(C,A,20)],value=1)['label'], 'review')

    def test_groups(self):
        sample = [call(k,s,[transfer(C,s,20)]) for k,s in enumerate((A,A,B,B),1)]
        self.assertEqual(scan.summarize(sample)[0]['route'], 'repeat')
        sample += [call(5,A,failed=True),call(6,A,failed=True)]
        group = scan.summarize(sample)[0]
        self.assertEqual(group['repeat_positive_senders'],1)
        self.assertEqual(group['without_best_wei'],10)
        self.assertEqual(group['double_fee_wei'],-40)
        self.assertEqual(scan.summarize(sample[:1])[0]['route'],'single_or_incomplete')
        self.assertIsNone(scan.summarize(sample+[call(7,A,value=1)])[0]['partial_wei'])

    def test_incomplete_block(self):
        with patch.object(scan,'rpc',side_effect=[{'number':17},
                {'number':17,'hash':'block','transactions':[{}]},[]]):
            with self.assertRaises(ValueError):
                list(scan.collect(17,1))

    def test_cases(self):
        with Path(__file__).with_name('cases.csv').open() as f:
            hashes = [r['tx'] for r in csv.DictReader(f)]
        self.assertEqual(len(set(hashes)),12)
        self.assertTrue(all(re.fullmatch('0x[0-9a-f]{64}', h) for h in hashes))

    def test_read_only(self):
        with self.assertRaises(ValueError):
            scan.rpc('unsupported')


if __name__ == '__main__':
    unittest.main()
