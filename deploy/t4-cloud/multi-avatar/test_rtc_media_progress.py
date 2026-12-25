"""Use a synthetic 20 ms source clock, never a live peer."""
from pathlib import Path
import tempfile
import unittest

import rtc_media_progress as progress


def raw():
    frames=[]
    joined=[]
    arrivals=[]
    for n in range(6):
        stamp=110+n*20
        frames.append([n+1,stamp-5,stamp,stamp-15,1,stamp])
        joined.append(dict(frame=n+1,presentation_ms=stamp-5,video_unit=n,
                            display_target_ms=stamp,audio_before=n,audio_after=n+1,
                            audio_span_ms=20,clock_difference_ms=5,reason=''))
        arrivals.append([20000*n,200])
    return dict(frames=frames,joined=joined,arrivals=arrivals)


def counters():
    at=[n*1000 for n in range(49)]
    def sample(i):
        early=i<150
        receive,wait,lead=(220,100,60) if early else (240,150,30)
        return dict(time=i*20+10,grid=-20 if early else -10,receive=receive,wait=wait,
                    video=receive+wait,lead=lead,audio=receive+wait-lead)
    return [sample(i)for i in range(2400)],at


class TestMediaProgress(unittest.TestCase):
    def test_same_unit_and_display_support(self):
        data=raw()
        paired=progress.series(data)
        self.assertEqual(len(paired),6)
        self.assertTrue(all((x['grid'],x['receive'],x['wait'],x['video'],x['audio'],x['lead'])
                            ==(0,95,15,110,105,5)for x in paired))
        for fault in (dict(frame=0),dict(presentation_ms=1),dict(display_target_ms=3),
                dict(video_unit=0),dict(video_unit=7),dict(reason='no_bracket'),
                dict(audio_span_ms=90),dict(audio_after=8),dict(clock_difference_ms=-1)):
            trial=raw()
            trial['joined'][2].update(fault)
            with self.subTest(fault=fault),self.assertRaises(ValueError):
                progress.series(trial)

    def test_no_substitution_for_missing_pairs(self):
        data=raw()
        data['frames'][0][3]=None
        data['joined'][1].update(reason='no_video_source',clock_difference_ms=None)
        data['joined'][2].update(reason='wide_bracket',clock_difference_ms=None)
        data['frames'][2][3]=None
        series=progress.series(data)
        self.assertEqual([x['cause']for x in series[:3]],['missing_receive','missing_clock','both_missing'])
        self.assertTrue(all('video'not in x and 'lead'not in x for x in series[:3]))

    def test_reject_disordered_timeline(self):
        for key in ('frames','joined','arrivals'):
            data=raw()
            data[key].reverse()
            with self.subTest(key=key),self.assertRaises(ValueError):
                progress.series(data)
        data=raw()
        data['frames'][1][2]=109
        data['joined'][1]['display_target_ms']=109
        with self.assertRaises(ValueError):
            progress.series(data)

    def test_subtract_within_stream_before_comparing_tracks(self):
        points,at=counters()
        changes=progress.periods(points,at)
        self.assertEqual([r['end']for r in changes],[3,18,24,30,36,42,48])
        self.assertEqual([changes[0][k]for k in progress.VALUES],[0]*6)
        self.assertEqual([changes[-1][k]for k in progress.VALUES],[10,20,50,70,100,-30])
        points[2300]['audio']=0
        with self.assertRaisesRegex(ValueError,'progress'):
            progress.periods(points,at)

    def test_count_source_callbacks_or_last_per_display_in_same_window(self):
        points,at=counters()
        points[49]['time']=1000
        points[50]['time']=points[51]['time']=1100
        points[149]['time']=3000
        points[50].update(wait=200,video=420,audio=360)
        a=progress.periods(points,at)
        b=progress.periods(points,at,last_only=True)
        self.assertEqual([a[0]['paired'],b[0]['paired'],a[0]['coincident']],[100,99,1])
        self.assertEqual((a[-1]['video'],b[-1]['video']),(69,70))

    def test_sparse_periods_remain_missing(self):
        points,at=counters()
        for i in range(50,60):
            points[i]['cause']='missing_receive'
        self.assertEqual(progress.periods(points,at)[0]['status'],'ok')
        points[60]['cause']='missing_clock'
        block=progress.periods(points,at)
        self.assertEqual([x['status']for x in block],['sparse']+['no_reference']*6)
        self.assertTrue(all('video'not in r for r in block))
        points,at=counters()
        del points[-26:]
        self.assertEqual(progress.periods(points,at)[-1]['status'],'sparse')
        at[-1]=at[-2]
        with self.assertRaises(ValueError):
            progress.periods(points,at)

    def test_incomplete_group_has_no_success_median(self):
        data=[]
        for mode in ('clean','once','cluster','spaced'):
            for arm in 'AB':
                for j in range(4):
                    for n in progress.WINDOWS:
                        data.append(dict(slot=mode+arm+str(j),arm=arm,mode=mode,end=n,
                            status='ok',callbacks=100,paired=100,**dict.fromkeys(progress.VALUES,0)))
        data[-1]['status']='sparse'
        rows=progress.grouped(data)
        self.assertEqual(rows[-1]['measured'],7)
        self.assertNotIn('video',rows[-1])
        with self.assertRaises(ValueError):
            progress.grouped(data[:-1])

    def test_no_unrecognized_file_or_overwrite(self):
        with tempfile.TemporaryDirectory()as temp:
            folder=Path(temp)
            source=folder/'other.zip'
            source.write_bytes(b'other')
            with self.assertRaisesRegex(ValueError,'unknown measurements'):
                progress.progress(folder,source,folder/'out')
            self.assertFalse((folder/'out').exists())
            with self.assertRaisesRegex(ValueError,'new output'):
                progress.progress(folder,source,folder)
