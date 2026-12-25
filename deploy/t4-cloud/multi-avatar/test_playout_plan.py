import unittest
from rtc_trial_dataset import matches_plan


class PlayoutPlan(unittest.TestCase):
    def test_meter_does_not_belong_to_old_runs(self):
        policy=dict(trial='b3',slice_tcp=True)
        plan=dict(build='fixture',mode='ordinary',tx_trace='0',yield_repeats='0',config='b4slice')
        result=dict(variant='b4slice',mode='ordinary',build='fixture',result=dict(transport=policy))
        self.assertTrue(matches_plan(result,plan))
        plan.update(config='b4playout',playout_meter='1')
        result['variant']='b4playout'
        self.assertFalse(matches_plan(result,plan))
        policy['playout_meter']=True
        self.assertTrue(matches_plan(result,plan))
        for incorrect in ('0','','na'):
            self.assertFalse(matches_plan(result,dict(plan,playout_meter=incorrect)))
        policy['playout_meter']=1
        self.assertFalse(matches_plan(result,plan))
        policy['playout_meter']=True
        policy['slice_tcp']=False
        self.assertFalse(matches_plan(result,plan))
        policy['slice_tcp']=True
        del plan['playout_meter']
        self.assertFalse(matches_plan(result,plan))
        plan['config']=result['variant']='b4slice'
        self.assertFalse(matches_plan(result,plan))
