import copy
import unittest

from rtc_ice_audit import observation,probes,schedule,verify


def sample(step):
    k,retire=step['kind'],step['retire']
    event=dict(step,closed=True,tier=1 if k=='udp' else 2,stage='done',relay=not retire)
    event['trace']=dict(success=not retire,reason='empty' if retire else 'ok',local=2,gathering=3,
          first=None if retire else 42,ms=102,completed=102,lines=int(not retire),
          allocated=int(not retire),relay=int(not retire),host=0,other=0,end=0,overflow=0,
          errors=[[101,701]] if retire else [])
    for name in ('udp','tcp'):
        active=name==k
        got=int(active and not retire)
        event[name]=dict(requests=got*2,responses=got*2,allocations=got,
              accepts=int(active and name=='tcp'),retired=int(active and retire),
              rejected=0,overflow=0,inbound=0,outbound=0)
    return event


class IceTrials(unittest.TestCase):
    def test_all_registered_positions(self):
        plan=schedule()
        self.assertEqual(len(plan),12)
        self.assertEqual(sum(x['case']=='media' for x in plan),4)
        self.assertEqual(len({x['slot'] for x in plan}),12)
        a,b=probes(False),probes(True)
        self.assertEqual(len(a),36)
        self.assertEqual([(x['kind'],x['retire']) for x in a],
                         [(x['kind'],x['retire']) for x in reversed(b)])
        for items in (a,b):
            self.assertEqual(sum(x['retire'] for x in items),4)
            self.assertEqual(sum(x['kind']=='udp' for x in items),8)
            for i,step in enumerate(items):
                if step['retire']:
                    self.assertFalse(items[i+1]['retire'])
                    self.assertEqual(items[i+1]['kind'],'tcp')

    def test_independent_receipts_for_retired_listener(self):
        src=sample(probes(False)[4])
        self.assertEqual(observation(src,'tcp',True)['state'],'retired')
        for key,new in (('requests',1),('allocations',1),('accepts',0),('retired',0),('inbound',1)):
            other=copy.deepcopy(src)
            other['tcp'][key]=new
            with self.assertRaises(ValueError):
                observation(other,'tcp',True)

    def test_absent_candidate_is_independent_of_error_code(self):
        src=sample(probes(False)[4])
        src['tcp']['retired']=0
        for changes,stage in [({'accepts':0},'before_accept'),({'accepts':1},'before_allocate'),
                              ({'requests':1},'during_allocate'),({'allocations':1},'after_allocate')]:
            src['tcp'].update(changes)
            self.assertEqual(observation(src,'tcp',False)['state'],stage)
        src['trace']['errors']=[]
        self.assertEqual(observation(src,'tcp',False)['state'],'after_allocate')

    def test_require_real_candidate_and_allocation(self):
        src=sample(probes(False)[0])
        self.assertEqual(observation(src,'tcp',False)['state'],'candidate')
        for updates in (dict(first=None),dict(overflow=1),dict(host=1),dict(lines=0),dict(relay=0),
                        dict(success=1),dict(errors=[[1234,701]]),dict(local=-1)):
            other=copy.deepcopy(src)
            other['trace'].update(updates)
            with self.assertRaises(ValueError):
                observation(other,'tcp',False)
        for key in ('requests','allocations','accepts','responses'):
            bad=copy.deepcopy(src)
            bad['tcp'][key]=0
            with self.assertRaises(ValueError):
                observation(bad,'tcp',False)

    def test_no_cross_connection_or_skipped_event(self):
        data=dict(scenario='normal',mode='normal',steps=[sample(t) for t in probes(False)],
                  scriptErrors=0,external=0,released=True)
        events,media=verify(data,'normal')
        self.assertFalse(media)
        self.assertEqual(len(events),36)
        for changes in [dict(external=1),dict(released=False),dict(scriptErrors=1),
                        dict(steps=data['steps'][:-1]),dict(steps=data['steps'][::-1])]:
            with self.assertRaises(ValueError):
                verify(dict(data,**changes),'normal')
