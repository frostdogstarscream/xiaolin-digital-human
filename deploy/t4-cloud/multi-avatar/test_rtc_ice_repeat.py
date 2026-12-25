import copy
import unittest
from rtc_ice_repeat_audit import design,eligible,schedule,verify
from test_rtc_ice_audit import sample


def example(retire):
    r=sample(dict(kind='tcp',retire=retire))
    r['trace']['categories']=['connect'] if retire else []
    return r


def batch(mode):
    steps=design(mode)
    for e in steps:
        kind=e['condition']
        retry=kind!='natural'
        e.update(band=118,attempts=[example(retry)],wait=(1500 if mode[-1]=='A' else 375) if retry else 0,
                 same=True if retry else None,late=False)
        if retry:
            e['attempts'].append(example(kind=='continual'))
    return dict(scenario=mode,arm=mode[-1],scriptErrors=0,external=0,released=True,steps=steps)


class Repeat(unittest.TestCase):
    def test_three_abba_sets_and_independent_controls(self):
        self.assertEqual(''.join(p['arm'] for p in schedule()),'ABBA'*3)
        for mode in {p['case'] for p in schedule()}:
            rows=verify(batch(mode),mode)
            self.assertEqual(len(rows),68)
            self.assertEqual(sum(r['state']=='candidate' for r in rows),62)

    def test_supplement_needs_private_loop_and_zero_faults(self):
        old=batch('forward-B')
        for invalid in (old,dict(old,backend='selector'),dict(old,backend='default',loopFaults=[]),
                        dict(old,backend='selector',loopFaults=[{'code':10054}])):
            with self.assertRaises(ValueError):
                verify(invalid,'forward-B',selector=True)
        self.assertEqual(verify(old,'forward-B'),verify(dict(old,backend='selector',loopFaults=[]),
                                                       'forward-B',selector=True))

    def test_no_retry_when_unconfirmed_busy_or_forbidden(self):
        obs=example(True)
        self.assertTrue(eligible(obs))
        self.assertFalse(eligible(example(False)))
        for changes in [dict(errors=[[88,486]]),dict(categories=['quota']),dict(categories=['auth']),
                        dict(categories=['policy']),dict(categories=['address']),dict(categories=['unknown']),
                        dict(overflow=1),dict(completed=None),dict(first=41),dict(lines=1)]:
            clone=copy.deepcopy(obs)
            clone['trace'].update(changes)
            self.assertFalse(eligible(clone))
        for k in ('requests','allocations','rejected','accepts'):
            other=copy.deepcopy(obs)
            other['tcp'][k]+=1
            self.assertFalse(eligible(other))
        self.assertFalse(eligible(dict(obs,closed=False)))
        self.assertFalse(eligible(dict(obs,tier=1)))

    def test_do_not_mask_first_failure(self):
        group=batch('forward-A')
        broken=example(True)
        broken['tcp'].update(accepts=0,retired=0)
        group['steps'][0].update(attempts=[broken,example(False)],wait=1500,same=True)
        first,second=verify(group,'forward-A')[:2]
        self.assertEqual((first['state'],second['state']),('before_accept','candidate'))
        self.assertEqual((first['attempt'],second['attempt']),(1,2))

    def test_attempt_limit_changed_target_and_late_counter(self):
        for invalid in (dict(same=False),dict(wait=0),dict(late=True),
                        dict(attempts=[example(True)]*3),dict(attempts=[example(False),example(False)])):
            value=batch('forward-A')
            value['steps'][5].update(invalid)
            with self.assertRaises(ValueError):
                verify(value,'forward-A')
        value=batch('forward-A')
        value['steps'][5].update(late=True,same=None,attempts=[example(True)])
        check=verify(value,'forward-A')[5]
        self.assertEqual((check['retry'],check['late']),(0,1))
