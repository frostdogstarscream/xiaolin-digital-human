import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import rtc_series_review as review


def packet(n=2):
    return dict(slot='V38',rc=2,data=dict(sample_fault='audio_none',legs=[dict(
        stage='receive',expected='udp',samples=[],connect=dict(first=32),release=dict(closed=True),
        ingress=dict(audio=[],repair=[],video=[[1,20,2,8,n,1]],total=2))]))


def windows(n=18):
    seconds=[dict(second=str(i),freezes=int(i>=8),concealed=48*i,frozen_ms=212 if i>=8 else 0)
             for i in range(n+1)]
    hints=[dict(second=str(i),before=60,after=60,applied=0,eligible=0,receive_gap_ms=1,present_gap_ms=2,
           freezeCount=int(i==8),framesDropped=0,framesDecoded=1,video_lost=0,audio_lost=0,audio_mean='',
           video_mean=45,audio_target=60,video_target=60,audio_minimum='',video_minimum=31)for i in range(1,n+1)]
    summary=dict(cut=4,later_freezes=1,later_frozen_ms=212,duration=n,later_concealed_ms=n-4,applied=0)
    return dict(seconds=seconds,hints=hints),summary


class Review(unittest.TestCase):
    def test_protected_reference_rejects_wrong_archive_and_wrong_table(self):
        with TemporaryDirectory()as temp:
            p=Path(temp)/'statistics.csv'
            p.write_bytes(b'abc\n')
            with self.assertRaises(ValueError):
                review.checked_archive(p,'I')
            with self.assertRaises(ValueError):
                review.checked_table(p)
            with patch.dict(review.TABLES,{p.name:review.sha256(p.read_bytes()).hexdigest()}):
                p.write_bytes(b'abc\r\n')
                review.checked_table(p)

    def test_no_script_or_nonfinite_numeric_values(self):
        data={item[0]:[]for item in review.BATCHES}
        with TemporaryDirectory()as temp:
            p=Path(temp)/'offline.html'
            for obj in ['</script>',float('nan'),float('inf'),'http:','x@y','a&b']:
                with self.assertRaises(ValueError):
                    review.render(data,p,dict(value=obj))
                self.assertFalse(p.exists())
            with self.assertRaises(ValueError):
                review.render({},p,{})
            review.render(data,p,{})
            self.assertNotIn('__AUDITED__',p.read_text(encoding='utf8'))
            with self.assertRaises(FileExistsError):
                review.render(data,p,{})

    def test_slot_boundaries_and_categories(self):
        for val in ['Q01','V2','V８２','V1%']:
            with self.assertRaises(ValueError):
                review.base(dict(slot=val,state='measured'),'V')
        with self.assertRaises(ValueError):
            review.base(dict(slot='V01',state='passed'),'V')
        with self.assertRaises(ValueError):
            review.number('NaN')
        with patch.object(review,'rows',return_value=[dict(slot='V07')]):
            with self.assertRaises(ValueError):
                review.indexed(None,'units',{'V01'})

    def test_cross_check_pre_and_post_boundary(self):
        rows,summary=windows()
        values=review.phase(rows,summary)
        self.assertEqual((len(values),values[7]['conceal'],values[7]['frozen']),(18,1,212))
        self.assertIsNone(values[0]['audio_mean'])
        self.assertIsNone(values[0]['audio_minimum'])
        self.assertEqual(values[0]['video_minimum'],31)
        for args in [dict(later_freezes=0),dict(later_frozen_ms=200),dict(later_concealed_ms=15),dict(applied=1)]:
            with self.assertRaises(ValueError):
                review.phase(rows,dict(summary,**args))
        rows['hints'][-1]['second']='10'
        with self.assertRaises(ValueError):
            review.phase(rows,summary)

    def test_full_length_cannot_use_short_window_set(self):
        data,summary=windows(48)
        self.assertEqual(len(review.phase(data,summary)),48)
        for n in (18,19,47,49):
            with self.assertRaises(ValueError):
                review.phase(data,dict(summary,duration=n))

    def test_recovery_cannot_claim_a_missing_or_unpaired_track(self):
        data,summary=windows(48)
        timeline=review.phase(data,summary)
        for t in timeline:
            t['end']=t['second']*1000
        item=dict(slot='N11',timeline=timeline)
        steps=[dict(second=i,slot='N11',ms=1000*i,verified=0,eligible=int(i>=10),
                    healthy=0,streak=0)for i in range(1,49)]
        point=dict(slot='N11',first_window=10,right_censored=1,end_ok=0,relapsed=0,verified_ms='',
                   final_ms=48000,missing=39,returned_ms=0,final30_freezes=0,final30_concealed=1440,
                   audio_over150=0,video_over150=0)
        review.add_recovery(item,point,steps)
        self.assertEqual(item['recovery']['right_censored'],1)
        for change in [dict(verified_ms=12000),dict(right_censored=0),dict(end_ok=1),dict(final_ms=50000)]:
            with self.assertRaises(ValueError):
                review.add_recovery(item,dict(point,**change),steps)
        for change in [dict(slot='N12'),dict(second=12),dict(ms=101),dict(streak=2),dict(verified=1)]:
            with self.assertRaises(ValueError):
                review.add_recovery(item,point,[dict(steps[0],**change)]+steps[1:])
        with self.assertRaises(ValueError):
            review.add_recovery(item,point,steps[:-1])

    def test_missing_and_duplicate_observations(self):
        for change in ['missing','backwards','counts','reordered']:
            data,total=windows()
            if change=='missing':
                data['seconds'].pop()
            elif change=='backwards':
                data['seconds'][4]['concealed']=2
            elif change=='counts':
                data['hints'][0]['freezeCount']=1
            else:
                data['hints'][5],data['hints'][6]=data['hints'][6],data['hints'][5]
            with self.assertRaises(ValueError):
                review.phase(data,total)

    def test_early_stop_never_gets_a_success_label(self):
        with TemporaryDirectory()as temp:
            d=Path(temp)
            p=d/'V38.json'
            t=dict(state='failed',slot='V38')
            obj=packet()
            p.write_text(json.dumps(obj),encoding='utf8')
            review.attach_stops([t],[d])
            self.assertEqual((t['state'],t['diagnosis'],t['stops'][0]['samples']),('failed','audio_none',0))
            self.assertTrue(t['stops'][0]['released'])
            obj['data']['sample_fault']='secret'
            p.write_text(json.dumps(obj),encoding='utf8')
            review.attach_stops([t],[d])
            self.assertEqual(t['diagnosis'],'unknown')
            for bad in [packet(3),dict(packet(),slot='V19'),dict(packet(),rc=0)]:
                p.write_text(json.dumps(bad),encoding='utf8')
                with self.assertRaises(ValueError):
                    review.attach_stops([t],[d])

    def test_progress_requires_consistent_frame_counts_and_owner(self):
        from rtc_media_progress import WINDOWS
        series=[dict(slot='N13',mode='spaced',group=4,arm='A',status='ok',
                     end=n,callbacks=85,paired=85,coincident=1,wait=15,video=20,
                     receive=5,lead=3,audio=17,grid=1) for n in WINDOWS]
        last=[dict(row,callbacks=84,paired=84)for row in series]
        item=dict(slot='N13',arm='A',mode='spaced',group=4)
        def data(dest,name,lookup):
            return {'N13':series if name=='periods'else last}
        with patch.object(review,'rows',return_value=[item]),patch.object(review,'indexed',side_effect=data), \
             patch('rtc_media_progress.checked_periods'),patch.object(review,'equal_reports'):
            def attach():
                return review.attach_progress([item],[],None,None,Path(__file__).parent)
            attach()
            self.assertEqual(len(item['changes']),7)
            self.assertEqual(item['last'][0]['callbacks'],84)
            for k,v in [('end',4),('arm','B'),('paired',74),('status','other'),('wait',16),('coincident',3)]:
                with self.subTest(k=k),patch.dict(series[0],{k:v}),self.assertRaises(ValueError):
                    attach()

    def test_feedback_summary_uses_only_the_same_message(self):
        measured=dict(slot='S02',state='measured',arm='B',timeline=[{}])
        summary=dict(slot='S02',readings=2,feedback_bytes=981,extra_bytes=415,median_extra=415,peak_bytes=981)
        record=dict(slot='S02',second=1,calls=2,payload=981,extra=415,enabled=1)
        with patch.object(review,'rows',return_value=[summary]),patch.object(review,'indexed',return_value={'S02':[record]}):
            review.attach_meter([measured],None)
            self.assertEqual(measured['timeline'],[dict(payload=981,extra=415)])
            for k,v in [('extra',0),('payload',1),('calls',3),('second',2),('enabled',0)]:
                with self.subTest(k=k),patch.dict(record,{k:v}),self.assertRaises(ValueError):
                    review.attach_meter([measured],None)
            for k in summary.keys()-{'slot'}:
                with self.subTest(k=k),patch.dict(summary,{k:0}),self.assertRaises(ValueError):
                    review.attach_meter([measured],None)

    def test_match_arms_and_reject_incomplete_pairs(self):
        records=[dict(slot=f'Q0{i}',state='measured',group=1,arm=arm)for i,arm in enumerate('ABBA',1)]
        pairs=[dict(first='Q01',last='Q04',state='paired',group=1)]
        self.assertEqual(review.pair_runs(records,pairs),1)
        records[1]['state']='failed'
        with self.assertRaises(ValueError):
            review.pair_runs(records,pairs)
        pairs[0]['state']='excluded'
        self.assertEqual(review.pair_runs(records,pairs),0)
        self.assertTrue(all(not v['paired']for v in records))
        records[1]['arm']='A'
        with self.assertRaises(ValueError):
            review.pair_runs(records,pairs)
        with self.assertRaises(ValueError):
            review.pair_runs(records[:3],pairs)

    def test_keep_receipt_and_presentation_for_the_same_pair(self):
        a=dict(batch='x',slot='A01',callback=2,step=1,present=220,receive=271,
               before=61,after=10,consumed=51)
        b=dict(a,callback=3,present=120,before=161,consumed=151)
        r=review.wait_summary([a,b,dict(a,callback=4,step=2)])
        self.assertEqual([r[k]['events']for k in ('short','long')],[1,1])
        self.assertEqual(r['short']['consumed'],151)
        for data in ([a,b,a],[a,dict(b,before=23)],[a],[a,dict(b,receive=-1)]):
            with self.assertRaises(ValueError):
                review.wait_summary(data)
