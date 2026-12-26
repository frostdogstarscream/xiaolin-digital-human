import copy
import unittest

import rtc_notice_audit as audit


def native(pair,ms):
    detail = dict(transports=1,dtls='connected',nominated=True,pair=pair,
                  sent='positive',received='positive',peer='connected',ice='connected',
                  local='udp',remote='udp')
    return dict(detail=detail,issues=[] if pair=='succeeded' else ['pair'],relay='tcp',end=ms)


def sample():
    first = native('in-progress',4951)
    second = native('succeeded',5053)
    return dict(reads=[dict(second,at=4950)],probe=dict(index=0,first=first,second=second,again=5052,
                outcome='confirmed',delta=[3,1,6000,7,3,3,102,102]))


class NoticeRecheck(unittest.TestCase):
    def test_independent_fixed_orders(self):
        orders = audit.lab.plan(True)
        self.assertEqual(''.join(x['policy'] for x in orders),'ABABBABAABBAABABBA')
        self.assertEqual({r['mode'] for r in orders},{'weak'})
        self.assertEqual({r['arm'] for r in orders},{'B'})
        self.assertNotIn('rtc_notice_recheck.cjs',audit.lab.names())
        self.assertEqual(set(audit.lab.names(True))-set(audit.lab.names()),{'rtc_notice_recheck.cjs'})
        for item in orders:
            self.assertIsNone(audit.lab.arguments(item).clip)
        with self.assertRaises(ValueError):
            audit.lab.arguments(dict(orders[0],mode='direct'))
        with self.assertRaises(ValueError):
            list(audit.recheck_groups(audit.lab.plan()))

    def test_credit_requires_independent_success(self):
        item = audit.lab.plan(True)[1]
        row = audit.verify_probe(item,sample())
        self.assertEqual(row['extra_reads'],1)
        self.assertEqual(row['confirmed'],1)
        self.assertEqual(row['logical_cost_ms'],103)
        no = sample()
        no['probe']['second'] = native('in-progress',5053)
        no['probe']['outcome'] = 'unconfirmed'
        no['reads'] = [dict(no['probe']['first'],at=4950,end=5053)]
        del no['probe']['delta']
        row = audit.verify_probe(item,no)
        self.assertEqual(row['extra_reads'],1)
        self.assertEqual(row['confirmed'],0)
        with self.assertRaises(ValueError):
            audit.verify_probe(audit.lab.plan(True)[0],no)

    def test_spurious_proof_and_changed_selection(self):
        item = audit.lab.plan(True)[1]
        for reason in ('short','counter','wrong','timing','late','index','ice','initial'):
            n = copy.deepcopy(sample())
            p = n['probe']
            if reason=='short':
                p['delta'].pop()
            elif reason=='counter':
                p['delta'][-1] = 0
            elif reason=='wrong':
                n['reads'][0] = dict(p['first'],at=4950,end=5053)
            elif reason=='timing':
                p['again'] = 4952
            elif reason=='late':
                p['second']['end'] = n['reads'][0]['end'] = 5131
            elif reason=='index':
                p['index'] = -1
            elif reason=='ice':
                p['second']['detail']['ice'] = 'checking'
            else:
                p['first']['issues'] = []
            with self.subTest(reason=reason),self.assertRaises(ValueError):
                audit.verify_probe(item,n)

    def test_confirmation_does_not_imply_retention(self):
        rows = [dict(item,retained=0,extended=0,native_flags=1,submit_hz=45,concealed_ms=900,
                     extra_reads=int(item['policy']=='B'),confirmed=int(item['policy']=='B'),logical_cost_ms=104)
                for item in audit.lab.plan(True)]
        result = list(audit.recheck_groups(rows))
        self.assertEqual([g['order'] for g in result],['ABBA','BAAB','BAAB','ABBA'])
        self.assertTrue(all(g['b_retained']==0 and g['confirmed']==2 for g in result))
        with self.assertRaises(ValueError):
            list(audit.recheck_groups(rows[:-1]))
