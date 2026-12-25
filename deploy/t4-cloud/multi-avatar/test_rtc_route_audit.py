import copy
import unittest

from rtc_route_audit import SCENARIOS,check,check_votes,blockage,schedule


def session():
    def sample(i):
        n=i*50+1
        return dict(at=1000*i,frames=n,samePair=True,remoteLoop=True,protocol='udp',nominated=True,
                    ice='connected',dtls='connected',state='succeeded',connected=True,status='connected',
                    local='host',relay=None,
                    video=dict(codec='video/H264',received=n,bytes=n*20000,decoded=n,lost=0,
                               dropped=0,frozen=0,width=1080,height=1920),
                    audio=dict(codec='audio/opus',received=n,bytes=n*160,lost=0,concealed=0))
    config=dict(expected='direct',stage='done',blocked=False,tier=0,relay=False,planned=None,
                attempt=0,policy='all',spare=0,elapsed=3220,client_closed=True,
                release=dict(closed=True,checks=1,ms=4),
                connect=dict(first=84,elapsed=96,state='connected'),route='direct',
                peer_loop=True,bound_loop=True,status='connected',checking=0,probes=[],
                rates=dict(rate_start=8000000,rate_open=8000000,rate_codec=8000000,
                           rate_bytes=3500000,rate_encoded=154,rate_errors=0),
                samples=[sample(i) for i in range(4)])
    return dict(scenario='control',full=True,released=True,external=0,scriptErrors=0,
                legs=[config,dict(copy.deepcopy(config),attempt=1)])


class TrialChecks(unittest.TestCase):
    def test_repeat_order(self):
        order=schedule()
        self.assertEqual(len(order),10)
        self.assertEqual(len(set(i['slot'] for i in order)),10)
        self.assertEqual([i['case'] for i in order[:5]],[i['case'] for i in order[9:4:-1]])
        self.assertEqual(set(i['case'] for i in order),set(SCENARIOS))

    def test_connected_media(self):
        rows,probes=check(session(),'control')
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[-1]['fps'],50)
        self.assertFalse(probes)
        for changes in (dict(external=1),dict(released=False),dict(full=False),dict(scriptErrors=1),
                        dict(legs=[]),dict(scenario='restore')):
            with self.assertRaises(ValueError):
                check(dict(session(),**changes),'control')
        for changes in (dict(tier=1),dict(spare=1),dict(planned=0),dict(attempt=1),
                        dict(client_closed=False),dict(bound_loop=False),dict(peer_loop=False)):
            data=session()
            data['legs'][0].update(changes)
            with self.assertRaises(ValueError):
                check(data,'control')

    def test_wrong_or_frozen_evidence(self):
        for changes in (dict(status='failed'),dict(relay='tcp'),dict(connected=False),dict(at=40),
                        dict(remoteLoop=False),dict(samePair=False),dict(frames=0),dict(nominated=False)):
            data=session()
            data['legs'][1]['samples'][2].update(changes)
            with self.assertRaises(ValueError):
                check(data,'control')
        for key,name,bad in [('video','decoded',0),('video','codec','video/VP8'),('video','width',720),
                             ('audio','codec','audio/PCMU'),('audio','received',0),('audio','lost',True)]:
            data=session()
            data['legs'][0]['samples'][-1][key][name]=bad
            with self.assertRaises(ValueError):
                check(data,'control')

    def test_allocating_is_not_media(self):
        entry=SCENARIOS['allocation'][3]
        receipt=dict(connect=dict(state='connecting',first=None,elapsed=5514),sink=dict(attempts=72),
                     turn=dict(allocations=1,permits=1,inbound=72,outbound=0,from_peer_bytes=0,
                               rejected=0,overflow=0))
        self.assertEqual(blockage(receipt,entry)['discarded_checks'],72)
        for bad in [dict(connect=dict(receipt['connect'],first=0)),dict(sink=dict(attempts=0)),
                    dict(turn=dict(receipt['turn'],outbound=1)),dict(samples=[]),
                    dict(connect=dict(receipt['connect'],elapsed=12))]:
            with self.assertRaises(ValueError):
                blockage(dict(receipt,**bad),entry)

    def test_no_vote_after_interrupt_or_one_of_each(self):
        for mode in ['allocation','restore']:
            entry=SCENARIOS[mode][2]
            votes=[]
            for n,label in enumerate(entry.probes):
                direct=label=='direct'
                inactive=label=='busy'
                votes.append(dict(label=label,at=(n+1)*30000,media=0,direct=None if inactive else direct,
                                  udp=None if inactive or direct else True,vote=1 if n==3 else None,
                                  bindings=int(direct),allocations=int(not inactive and not direct)))
            self.assertEqual(check_votes(entry,votes,0),(120000,1))
            for bad in [dict(vote=1),dict(media=1),dict(allocations=0),dict(at=0)]:
                changed=copy.deepcopy(votes)
                changed[2].update(bad)
                with self.assertRaises(ValueError):
                    check_votes(entry,changed,0)

    def test_pinned_or_cooling_down(self):
        none=dict(bindings=0,allocations=0,direct=None,udp=None,vote=None,media=0)
        pin=SCENARIOS['pinned'][0]
        checks=[dict(none,label='direct',at=30000),dict(none,label='relay',at=60000)]
        self.assertEqual(check_votes(pin,checks,0),(60000,None))
        with self.assertRaises(ValueError):
            check_votes(pin,[checks[0],dict(checks[1],vote=0)],0)
        cool=SCENARIOS['binding'][-1]
        self.assertEqual(check_votes(cool,[dict(none,label='cooldown',at=90000)],60000),(90000,None))
