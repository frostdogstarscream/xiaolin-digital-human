import unittest

from rtc_switch_rates import analyze


def fixture():
    run = dict(slot="Z90",run="one",windows="10",status="ok",recovery_issues="",
               released="True",route_ok="1",ice="prflx",relay="")
    peers = [dict(run="one",selected=x,closedMs=t,probe="False") for x,t in
             [("tcp","3000"),("prflx","")]]
    media = [dict(run="one",window=i,route_id=3 if i <= 5 else 1,video_kbps=900 if i >= 6 else 2500,
                  window_ms=1000,sent_frames=50,framesReceived=50,framesDecoded=50,
                  max_frame_bytes=25000,freezeCount=0) for i in range(1,11)]
    return [run], peers, media


class RateTests(unittest.TestCase):
    def test_no_block_straddles_a_transition(self):
        args = fixture()
        states, rates, groups = analyze(*args)
        self.assertEqual(states[0]['evidence'],'split')
        self.assertEqual([r['low_ms'] for r in rates], [0,4000])
        self.assertEqual([r['low_smooth'] for r in rates], [None,1])
        self.assertEqual([(r['first'],r['last']) for r in groups], [(1,4),(5,5),(6,9),(10,10)])
        self.assertEqual(args[2][5]['window'],6)

    def test_exact_route_must_agree_with_events(self):
        runs, events, media = fixture()
        runs[0].update(ice='relay',relay='udp')
        self.assertEqual(analyze(runs,events,media)[0][0]['evidence'],'route_mismatch')
        events[1]['selected']='udp'
        self.assertEqual(analyze(runs,events,media)[0][0]['evidence'],'boundary_missing')
        for w in media[5:]:
            w['route_id']=2
        self.assertEqual(analyze(runs,events,media)[1][1]['route'],2)

    def test_cannot_split_second_tcp_or_steady_tcp(self):
        runs, events, media = fixture()
        events[1]['selected']='tcp'
        self.assertEqual(analyze(runs,events,media)[0][0]['evidence'],'same_route_retry')
        events.pop()
        self.assertEqual(analyze(runs,events,media)[0][0]['evidence'],'no_switch')

    def test_invalid_groups_never_contribute(self):
        for field, invalid in [('window_ms',0), ('max_frame_bytes',None), ('sent_frames',0)]:
            runs, events, media = fixture()
            media[7][field]=invalid
            r=analyze(runs,events,media)[1][1]
            self.assertEqual(r['unknown'],1)
            self.assertIsNone(r['low_ms'])
        for key, value in [('route_id',True), ('route_id',3)]:
            runs, events, media = fixture()
            media[8][key]=value
            self.assertFalse(analyze(runs,events,media)[1])
        for key, value in [('status','failed'),('released','False'),('recovery_issues','missing')]:
            runs, events, media = fixture()
            runs[0][key]=value
            self.assertFalse(analyze(runs,events,media)[1])

    def test_incomplete_or_misbound_media(self):
        for key, val in [('window',1),('window',False),('run','unknown')]:
            args=fixture()
            args[2][8][key]=val
            with self.assertRaises(ValueError):
                analyze(*args)
        runs, events, media = fixture()
        with self.assertRaises(ValueError):
            analyze(runs,events,media[:-1])


if __name__ == '__main__':
    unittest.main()
