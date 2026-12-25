import unittest

from rtc_relay_audit import CASES, inspect_trace, measure_handoff
from rtc_trial_dataset import matches_plan


def trace(case='recover'):
    def media(tier, ms, selected='', close=None):
        r = dict(tier=tier, probe=False, ms=ms)
        if selected:
            r.update(readyMs=ms+200, frameMs=ms+400, selected=selected, port=10347)
        else:
            r.update(injected=True)
        if close is not None:
            r['closedMs']=close
        return r

    rows = [media(1,100,close=200),media(2,1800,close=1802),
            media(3,5000,'tcp',None if case=='stay' else 65200)]
    for ms in (35000,65000):
        def candidate(tier, **values):
            return dict(tier=tier,probe=True,waiting=True,idleClose=True,**values)
        if case=='direct':
            rows.append(candidate(1,ms=ms,reflexiveMs=ms+20,closedMs=ms+25))
        else:
            rows.append(candidate(1,ms=ms,noStun=True,closedMs=ms+10))
            if case!='stay':
                rows.append(candidate(2,ms=ms+11,allocatedMs=ms+80,closedMs=ms+100))

    if case=='recover':
        rows.append(media(2,67000,'udp'))
    elif case=='rollback':
        rows.extend([media(2,67000,close=67001),media(3,70400,'tcp')])
    elif case=='direct':
        rows.append(media(1,67100,'prflx'))
    rows[2 if case=='stay' else -1]['questionsMs']=90450
    return rows


class Routes(unittest.TestCase):
    def test_receipt_order_and_frame_cost(self):
        for case in ('recover','direct','rollback'):
            events=trace(case)
            events[2].update(wsNextMs=66700,lastCallback=65180,lastPresent=65173)
            events[-1].update(firstCallback=events[-1]['frameMs'],firstPresent=events[-1]['frameMs']-7)
            self.assertEqual(measure_handoff(events,False)['handoff_issue'],'')
            events[2].update(wsNextMs=65300,confirmed=True,releaseMs=65199,ackMs=65298,requestCount=1)
            row=measure_handoff(events,True)
            self.assertEqual((row['handoff_issue'],row['ack_ms'],row['retry_ms']),('',99,100))
            self.assertEqual(row['presentation_gap_ms'],events[-1]['frameMs']-65180)
            self.assertTrue(measure_handoff(events,False)['handoff_issue'])
            for k,v in [('wsNextMs',65297),('ackMs',65200-1),('requestCount',2),
                        ('confirmed',False),('releaseMs',65201),('lastCallback',65203)]:
                broken=events[:]
                broken[2]={**events[2],k:v}
                self.assertTrue(measure_handoff(broken,True)['handoff_issue'])
            events[-1]['ackMs']=90000
            self.assertTrue(measure_handoff(events,True)['handoff_issue'])

    def test_receipt_fallback_is_not_an_accelerated_cutover(self):
        events=trace()
        events[2].update(wsNextMs=66700,lastCallback=65180,lastPresent=65173,
                         requestCount=1,confirmed=True,releaseMs=65199,ackMs=66700)
        events[-1].update(firstCallback=67400,firstPresent=67394)
        self.assertEqual(measure_handoff(events,True)['handoff_issue'],'no_early_retry')
        for e in ([],None,trace('stay'),events[:-1]):
            self.assertTrue(measure_handoff(e,True)['handoff_issue'])

    def test_confirmation_policy_and_observation_bound_to_assignment(self):
        for enabled in (True,False):
            p=dict(config='b4confirm' if enabled else 'b4upgrade',mode='relay',build='abc',
                   tx_trace='0',yield_repeats='0',slice_tcp='1',relay_recovery='1',
                   standby_release=str(int(enabled)))
            settings=dict(trial='b3',slice_tcp=True,relay_recovery=True,standby_release=enabled)
            w=dict(mode='relay',variant=p['config'],build=p['build'],result=dict(transport=settings))
            self.assertTrue(matches_plan(w,p))
            settings['standby_release']=not enabled
            self.assertFalse(matches_plan(w,p))
            self.assertFalse(matches_plan(w,{**p,'standby_release':str(int(not enabled))}))

    def test_stuck_stats_and_later_guarded_reads_are_independently_verified(self):
        for case in ('guarded','stuck'):
            rows=trace('recover') if case=='guarded' else trace('stay')[:3]
            tcp=rows[2]
            tcp.update(statsHeldMs=12500,heldIdle=True,afterHeldMs=22500)
            if case=='guarded':
                tcp.update(statsNextMs=14501,statsLater=50)
            r=inspect_trace(rows,case)
            self.assertEqual(r['issues'],'')
            self.assertEqual(r['video_after_ms'],10000)
            for change in (dict(statsNextMs=13000),dict(statsLater=2),dict(heldIdle=False),
                           dict(statsHeldMs=1500),dict(afterHeldMs=None)):
                with self.subTest(case=case,changed=change):
                    rows[2]=dict(tcp,**change)
                    self.assertTrue(inspect_trace(rows,case)['issues'])
    def test_same_interval_and_distinct_routes(self):
        for case, (variant,mode,route) in CASES.items():
            with self.subTest(case=case):
                row = inspect_trace(trace(case),case)
                self.assertEqual(row['issues'],'')
                self.assertEqual(row['final_route'],route)
                self.assertEqual(row['wait_ms'],85050)
                self.assertEqual(row['spacing_ms'],30000)
                self.assertEqual(row['votes'],0 if case=='stay' else 2)
                self.assertEqual(row['recovery_ms'],
                                 dict(stay=None,recover=2200,rollback=5600,direct=2300)[case])

    def test_reject_stale_unverified_or_misordered_evidence(self):
        for i,k,v in [(0,'closedMs',1901),(2,'frameMs',3000),(2,'closedMs',65100-1),
                      (3,'noStun',False),(3,'waiting',False),(4,'idleClose',False),
                      (6,'allocatedMs',None),(6,'closedMs',65999),(6,'readyMs',1),
                      (-1,'selected','tcp'),(-1,'port',80),(-1,'questionsMs',96000),
                      (-1,'frameMs',None),(-1,'closedMs',100000),(-1,'tier',True)]:
            with self.subTest(change=(i,k,v)):
                items=trace()
                items[i][k]=v
                self.assertTrue(inspect_trace(items,'recover')['issues'])

    def test_no_cherry_picking_last_peer(self):
        for values in (None,[],[False],trace()[:3],trace()[1:],trace('rollback')):
            self.assertTrue(inspect_trace(values,'recover')['issues'])
        with self.assertRaises(ValueError):
            inspect_trace([], 'unsupported')

    def test_verifies_enabled_flag_on_both_arms(self):
        for enabled in (False,True):
            plan=dict(config='b4upgrade' if enabled else 'b4slice',mode='relay',build='test',
                      tx_trace='0',yield_repeats='0',slice_tcp='1',relay_recovery=str(int(enabled)))
            settings=dict(trial='b3',slice_tcp=True,relay_recovery=enabled)
            entry=dict(mode='relay',variant=plan['config'],build='test',result=dict(transport=settings))
            self.assertTrue(matches_plan(entry,plan))
            settings['relay_recovery']=not enabled
            self.assertFalse(matches_plan(entry,plan))
            self.assertFalse(matches_plan(entry,{**plan,'relay_recovery':str(int(not enabled))}))


if __name__=='__main__':
    unittest.main()
