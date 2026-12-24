import unittest
from rtc_encoder_rates import summarize
from compare_rtc_trials import verify_switch

BASE = dict(rate_bound=1,rate_start=8000000,rate_open=8000000,rate_feedback_us=11,
            rate_applied_us=12,rate_requested=100000,rate_accepted=500000,
            rate_first_us=13,rate_encoded_us=4000,rate_input=500000,rate_output=500000,
            rate_codec=500000,rate_payload=20480,rate_first_rtp=21200,rate_encoded=58,
            rate_bytes=81000,rate_updates=4,rate_low=56,rate_current=500000,
            rate_target=555000,rate_errors=0,
            rate_floor_us=13,rate_floor_request=100000,rate_floor_applied=500000,
            rate_floor_frame=0)


class RateAudit(unittest.TestCase):
    def test_differentiate_order(self):
        for t,expected in ((0,'before'),(1,'concurrent'),(3988,'concurrent'),(3989,'concurrent'),(3990,'after')):
            row = dict(BASE, rate_feedback_us=11+t, rate_applied_us=12+t, rate_floor_us=13+t)
            summary = summarize([row,row],True)
            self.assertEqual(summary['feedback_order'],expected)
            self.assertEqual(summary['first_encode_us'],3987)
        none = {k:v for k,v in BASE.items() if not k.startswith('rate_floor')
                and k not in ('rate_feedback_us','rate_applied_us','rate_requested','rate_accepted')}
        self.assertEqual(summarize([dict(none,rate_updates=0)],True)['feedback_order'],'none')
        self.assertEqual(summarize([dict(none,rate_updates=0), BASE],True)['meter_result'],'feedback')
        late=dict(BASE,rate_feedback_us=6000,rate_applied_us=6001,rate_floor_us=6002)
        self.assertEqual(summarize([dict(none,rate_updates=0),late],True)['feedback_order'],'after')

    def test_counter_resets_invalid_values_and_mismatches(self):
        for key,value in [('rate_first_rtp',20480),('rate_first_us',13.5),('rate_open',6000000),
                          ('rate_low',59),('rate_updates',3),('rate_requested',90000),
                          ('rate_encoded',55),('rate_errors',1),('rate_payload',0),
                          ('rate_floor_frame',82),('rate_applied_us',10),('rate_bytes',False)]:
            with self.subTest(field=key):
                outcome=summarize([BASE,{**BASE,key:value}],True)
                self.assertNotEqual(outcome['meter_result'],'observed')
        for key in ('rate_first_rtp','rate_accepted','rate_current','rate_floor_request'):
            alt = BASE.copy()
            del alt[key]
            self.assertNotEqual(summarize([alt],True)['meter_result'],'observed')

    def test_control_and_missing_samples(self):
        self.assertEqual(summarize([{'video_kbps':0}],False)['meter_result'],'off')
        self.assertEqual(summarize([BASE],False)['meter_result'],'unexpected')
        self.assertEqual(summarize([],True)['meter_result'],'missing')
        self.assertEqual(summarize([{},BASE],True)['meter_result'],'missing')
        self.assertEqual(summarize([dict(BASE,rate_bound=0)],True)['meter_result'],'missing')

    def test_strict_switch(self):
        control=dict(config='b4slice',meter_result='off',run='c',slice_enabled='True',small_enabled='False',
                     pause_enabled='False',pause_vad='600',pause_kiosk='True',pause_barge='False',
                     margin_enabled='False')
        verify_switch(control,'rates',False)
        candidate = dict(control,config='b4rates')
        candidate.update({k:str(v)for k,v in summarize([BASE],True).items()})
        verify_switch(candidate,'rates',True)
        for field in ('meter_result','rate_open','rate_first_rtp','rate_payload'):
            row=candidate.copy()
            del row[field]
            with self.assertRaises(ValueError):
                verify_switch(row,'rates',True)
