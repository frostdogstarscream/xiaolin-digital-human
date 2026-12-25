"""Synthetic evidence for the standby pulse contract. No service access."""
import copy
import unittest
from unittest.mock import patch
from rtc_pulse_audit import CASES,DURING,check,scenario,schedule


def synthetic(name='speech',arm='B'):
    udp=name in ('speech','between','quiet_udp')
    tier=int(udp)
    rounds=2 if arm=='A' or name.startswith('quiet') else 3 if name=='between' else 4
    proposals=[]
    for i in range(1,rounds+1):
        during=i==2 and name in DURING
        after=i==1 and name=='between'
        cancel=arm=='B' and during
        reason='ineligible' if cancel else 'confirmed'
        ack=int(udp and not cancel)
        proposals.append(dict(label='relay' if udp else 'direct',at=i*30000,direct=not udp,udp=None,
            live=True,vote=tier if i==rounds else None,speech=False,media=0,allocations=0,sink=0,
            spent=5 if cancel else 83,frames=0 if cancel else 4,bindings=int(not udp),
            pulse=name if during or after else 'none',phase='answer' if during else 'between' if after else 'none',
            pulseMicros=100 if during or after else 0,
            checks=[dict(tier=tier,ok=not cancel,reason=reason,ms=4 if cancel else 77)],
            turn=dict(allocations=ack,permits=ack,inbound=ack,outbound=ack,from_peer_bytes=ack,
                      bindings=ack,rejected=0,overflow=0)))
    legs=[]
    for i,(route,code) in enumerate([('tcp',2),('udp' if udp else 'direct',tier)]):
        probes=[] if i else proposals
        legs.append(dict(stage='done',expected=route,attempt=2-i,blocked=False,tier=code,relay=bool(code),
            planned=tier if i else None,policy='relay' if code else 'all',spare=0,elapsed=5000,
            client_closed=True,release=dict(closed=True,checks=1,ms=28),connect=dict(elapsed=110),
            probes=probes,samples=[dict(at=n*1000,frames=n*50,video=dict(decoded=n*50),
                                      audio=dict(received=n*51)) for n in range(4+len(probes))]))
    proof=dict(answers=[dict(tier=tier,blocked=False)]*rounds,errors=0,failed=0,pending=0,denied=0,
               late=0,replied=rounds-int(name in DURING and arm=='B'),requests=rounds,started=rounds,
               opened=rounds,completed=rounds,closed=rounds)
    return dict(arm=arm,sockets=1,backend='selector',loopFaults=[],scenario=name,legs=legs,proof=proof,
                full=True,released=True,external=0,scriptErrors=0)


@patch('rtc_route_audit.playback',return_value={})
class Pulses(unittest.TestCase):
    def test_order_cases_and_final_vote(self,playback):
        plan=schedule()
        self.assertEqual(len(plan),48)
        self.assertEqual([p['slot']for p in plan],[f'W{i:02}'for i in range(1,49)])
        self.assertEqual([p['case']for p in plan[::4]],list(CASES)+list(reversed(CASES)))
        self.assertEqual(''.join(p['arm']for p in plan),'ABBA'*12)
        for p in plan:
            name,arm=p['case'],p['arm']
            legs,obs=check(synthetic(name,arm),name,arm)
            self.assertEqual(len(legs),2)
            self.assertEqual(len(obs),len(scenario(name,arm)[0].probes))
            self.assertEqual([o['position']for o in obs if o['vote'] is not None],[len(obs)])
        self.assertEqual(playback.call_count,96)
        for pair in [('quiet','C'),('other','B')]:
            with self.assertRaises(ValueError):
                scenario(*pair)

    def test_cancel_can_race_udp_allocation_but_never_traffic(self,_):
        src=synthetic()
        turn=src['legs'][0]['probes'][1]['turn']
        turn['allocations']=1
        self.assertEqual(check(src,'speech','B')[1][1]['result'],'ineligible')
        for key in ('outbound','inbound','permits','rejected','from_peer_bytes','overflow','allocations'):
            trial=copy.deepcopy(src)
            trial['legs'][0]['probes'][1]['turn'][key]+=1
            with self.assertRaises(ValueError):
                check(trial,'speech','B')

    def test_promotion_or_missing_observation_invalidates_cancel(self,_):
        for bad in (dict(vote=1),dict(phase='none'),dict(pulse='wake'),dict(pulseMicros=75000),
                    dict(at=0),dict(sink=1),dict(media=41),dict(allocations=1),dict(udp=True),
                    dict(live=False),dict(bindings=1),dict(checks=[]),dict(frames=60)):
            trial=synthetic()
            trial['legs'][0]['probes'][1].update(bad)
            with self.assertRaises(ValueError):
                check(trial,'speech','B')
        for bad in (dict(ok=True),dict(ms=88),dict(tier=0),dict(reason='timeout')):
            trial=synthetic()
            trial['legs'][0]['probes'][1]['checks'][0].update(bad)
            with self.assertRaises(ValueError):
                check(trial,'speech','B')

    def test_old_votes_missing_cycles_and_unreleased_proofs(self,_):
        trial=synthetic('between')
        trial['legs'][0]['probes'][1]['vote']=1
        with self.assertRaisesRegex(ValueError,'promotion'):
            check(trial,'between','B')
        for bad in (dict(answers=[]),dict(closed=3),dict(replied=4),dict(denied=1),dict(pending=1)):
            trial=synthetic()
            trial['proof'].update(bad)
            with self.assertRaises(ValueError):
                check(trial,'speech','B')
        trial=synthetic('wake')
        del trial['legs'][0]['probes'][2]
        with self.assertRaisesRegex(ValueError,'cycles'):
            check(trial,'wake','B')

    def test_fixture_and_unexpected_exchange(self,_):
        for bad in (dict(backend='proactor'),dict(loopFaults=[1]),dict(sockets=2),dict(external=1),
                    dict(scriptErrors=1),dict(released=False),dict(arm='A')):
            with self.assertRaises(ValueError):
                check(dict(synthetic(),**bad),'speech','B')
        trial=synthetic('quiet')
        trial['legs'][0]['probes'][0]['pulseMicros']=10
        with self.assertRaises(ValueError):
            check(trial,'quiet','B')
