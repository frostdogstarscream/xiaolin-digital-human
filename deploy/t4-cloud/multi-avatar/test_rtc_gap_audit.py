import copy
import unittest
from rtc_gap_audit import check_queue,delay,expect,schedule,windows


def sample(**kw):
    row=dict(window_ms=1000,framesDecoded=48,route_id=2,audio_lost=0,video_lost=0,
             receive_gap_ms=271,present_gap_ms=213,audio_buffer_ms=166,video_buffer_ms=57,
             freezeCount=1,framesDropped=0,rtt_ms=30)
    return dict(row,**kw)


def snap(n):
    def track(ms):
        return dict(jitterBufferEmittedCount=n*50,jitterBufferDelay=ms*n*.05,
                    jitterBufferTargetDelay=60*n*.05,jitterBufferMinimumDelay=30*n*.05,
                    packetsLost=0,framesDecoded=48*n,framesDropped=0,freezeCount=n)
    return dict(at=n*1000,video=track(57),audio=track(166),
        gap=dict(arm='B',schedule='once',before=60,after=120 if n else 60,
                 row=sample(playout_target_ms=120) if n else None))


class Evidence(unittest.TestCase):
    def test_order(self):
        plan=schedule()
        self.assertEqual([p['slot'] for p in plan],[f'U{i+1:02}' for i in range(32)])
        self.assertEqual(''.join(p['arm']for p in plan),'ABBA'*8)
        self.assertEqual([p['mode']for p in plan],list(reversed([p['mode']for p in plan])))

    def test_eligibility_is_not_application(self):
        self.assertEqual(expect(sample(),60,0,0,'A'),(90,1,0,True,False))
        self.assertEqual(expect(sample(),60,0,0,'B'),(120,1,0,True,True))
        self.assertEqual(expect(sample(),90,1,0,'B'),(120,2,0,True,False))
        self.assertEqual(expect(sample(audio_lost=1),60,0,0,'B'),(90,1,0,False,False))
        self.assertEqual(expect(sample(framesDecoded=0),60,1,0,'B'),(60,0,0,False,False))
        quiet=sample(receive_gap_ms=20,present_gap_ms=32,freezeCount=0)
        self.assertEqual(expect(quiet,120,0,5,'B'),(60,0,6,False,False))

    def test_measured_values_must_match_the_decision(self):
        frames=[snap(0),snap(1)]
        plan=dict(slot='test',mode='once',arm='B')
        report=windows(dict(samples=frames),plan)
        self.assertEqual(report[0]['applied'],1)
        for bad in (dict(after=90),dict(before=90),dict(arm='A'),dict(schedule='cluster'),
                    dict(row=sample(playout_target_ms=120,audio_buffer_ms=140))):
            f=copy.deepcopy(frames)
            f[1]['gap'].update(bad)
            with self.assertRaises(ValueError):
                windows(dict(samples=f),plan)
        self.assertIsNone(delay(frames[0]['audio'],frames[0]['audio'],'jitterBufferDelay'))
        with self.assertRaises(ValueError):
            delay(frames[1]['audio'],frames[0]['audio'],'jitterBufferDelay')

    def test_holds_and_drains_are_complete(self):
        record=dict(at=3180,first=3190,flushed=3430,done=3500,held=212,drained=212,peak=211200,
                    batches=10,max_batch=24000)
        def exercise(change):
            shape=dict(pending=0,events=[dict(record,**change)],seen=3200,delivered=3200)
            return check_queue(dict(holds=shape,turn=dict(outbound=3200)),'once')
        self.assertEqual(exercise({}),[record])
        for bad in (dict(first=0),dict(flushed=3429),dict(done=3800),dict(drained=211),
                    dict(held=0),dict(max_batch=24001),dict(peak=2_000_001)):
            with self.assertRaises(ValueError):
                exercise(bad)
