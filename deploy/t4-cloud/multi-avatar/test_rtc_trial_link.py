import unittest

from rtc_trial_link import Downlink
from rtc_trial_trace import frame_rows, incidents, media_delta, network_summary, selected_relay


class TrialLinkTests(unittest.TestCase):
    def test_proxy_close_preserves_unobserved_fields_and_first_termination(self):
        from rtc_trial_link import WireStats
        wire=WireStats(19492,'weak',True,True)
        self.assertIsNone(wire.snapshot(0)['last_read_ms'])
        wire.received(wire.start+.02)
        wire.received(wire.start+.32)
        wire.finish('downlink_eof',wire.start+5)
        wire.finish('cancelled',wire.start+6)
        sample=wire.snapshot(0)
        self.assertEqual(sample['stop_reason'],'downlink_eof')
        self.assertEqual(sample['flow_ms'],5000)
        self.assertEqual(sample['last_read_ms'],320)
        self.assertEqual(sample['max_read_gap_ms'],300)
    def test_match_repair_meter_and_guard_independently(self):
        from rtc_trial_dataset import matches_plan
        for variant,on in [('b4rtt', True),('b4observe',False)]:
            slot=dict(build='abc',mode='calibrated',tx_trace='0',yield_repeats=str(int(on)),
                      config=variant,repair_meter='1')
            policy=dict(trial='b3',slice_tcp=True,yield_repeats=on,repair_meter=True)
            attempt=dict(variant=variant,mode='calibrated',build='abc',result=dict(transport=policy))
            self.assertTrue(matches_plan(attempt,slot))
            self.assertFalse(matches_plan(attempt,dict(slot,repair_meter='0')))
            for changes in (dict(yield_repeats=not on),dict(repair_meter=False),dict(slice_tcp=False)):
                bad = dict(attempt, result=dict(transport={**policy, **changes}))
                self.assertFalse(matches_plan(bad,slot))

    def test_no_hidden_change_of_trial_or_buffer_from_locked_manifest(self):
        from rtc_trial_dataset import matches_plan
        slot=dict(build='abc',mode='calibrated',tx_trace='0',yield_repeats='0',config='b4slice')
        fields=dict(variant='b4slice',mode='calibrated',build='abc')
        def record(**transport):
            return dict(fields,result=dict(transport=transport))
        self.assertTrue(matches_plan(record(trial='b3',slice_tcp=True),slot))
        for bad in [record(),record(trial='stable',slice_tcp=True),record(trial='b3'),
                    record(trial='b3',slice_tcp=True,tcp_buffer='hold'),
                    record(trial='b3',slice_tcp=True,trace_sends=True)]:
            self.assertFalse(matches_plan(bad,slot))
        self.assertFalse(matches_plan(record(trial='b3',slice_tcp=True),dict(slot,config='b3')))
        small=record(trial='b3',slice_tcp=True,small_tcp=True)
        self.assertFalse(matches_plan(small,slot))
        small['variant']='b4small'
        expected=dict(slot,config='b4small')
        self.assertTrue(matches_plan(small,expected))
        small['result']['transport']['small_tcp']=False
        self.assertFalse(matches_plan(small,expected))

    def test_failed_later_wake_is_distinct_from_intro_and_trace_overflow(self):
        from rtc_trial_dataset import fields_for
        awake=dict(countAtCheck=3,doneMs=700,checkedMs=1230)
        path=dict(route='prflx',protocol='udp',peerPort=10347)
        result=dict(probe=dict(wakeTrace=[awake,dict(awake,countAtCheck=0)]),samePeer=True,
                    sameRoute=True,routeSample=path,**path)
        attempt=dict(build='d',variant='A',mode='extended',bench='f',utc='0',entry=6445,route=[12,12],
                     nic={'WLAN':100000},stats=dict(live_idle=True,trial_idle=True,model='flash'),result=result)
        slot=dict(slot='S',arm='A',block='extra',model='flash',build='d',mode='extended',
                  tx_trace='na',yield_repeats='na')
        row=lambda:fields_for(attempt,slot,{},[],'WLAN')
        self.assertEqual(row()['status'],'incomplete')
        result['probe']['wakeTrace'][1]=awake
        self.assertEqual(row()['wake_checks'],2)
        self.assertEqual(row()['status'],'ok')
        result['frameOverflow']=3
        self.assertEqual(row()['status'],'timing_review')

    def test_independent_close_and_active_flow_evidence(self):
        from rtc_trial_dataset import link_evidence
        flow=dict(port=19492,profile='weak',shaped=True,timer='credit16-v1',read=98000,
                  written=97000,drained=90000,closed=True,elapsed_ms=8010,blocks=81,
                  pauses=1,hold_ms=33,drain_ms=1,longest_hold_ms=10,longest_drain_ms=0.3)
        record=dict(mode='calibrated',wires=[flow])
        self.assertEqual(link_evidence(record)['timer'],'credit16-v1')
        self.assertEqual(link_evidence(record)['link_drained'],90000)
        self.assertEqual(link_evidence(dict(record,mode='weak'))['timer'],'mismatch')
        self.assertEqual(link_evidence(dict(record,wires=[flow,flow]))['timer'],'ambiguous')
        self.assertEqual(link_evidence(dict(record,wires=[])),{})

    def test_route_snapshot_does_not_replace_the_complete_route(self):
        from rtc_trial_dataset import path_evidence
        trial=dict(mode='calibrated',route=[12,12],nic={'WLAN':1000000})
        sample=dict(route='relay',relay='tcp',protocol='udp',peerPort=10347)
        final=dict(sample,samePeer=True,sameRoute=True)
        self.assertTrue(path_evidence(trial,final,sample,'WLAN')['route_ok'])
        for item in [dict(sample,relay='udp'),dict(sample,peerPort=10348),{}]:
            self.assertFalse(path_evidence(trial,final,item,'WLAN')['route_ok'])
        self.assertFalse(path_evidence(trial,{},sample,'WLAN')['route_ok'])
        self.assertFalse(path_evidence(trial,final,sample,'Other')['route_ok'])
        self.assertFalse(path_evidence(dict(trial,route=[12,13]),final,sample,'WLAN')['route_ok'])

    def test_unresolved_candidates_and_changed_switches_fail(self):
        from rtc_trial_dataset import matches_plan
        slot=dict(build='b',mode='calibrated',tx_trace='0',yield_repeats='1')
        data=dict(variant='b4yield',mode='calibrated',build='b')
        self.assertTrue(matches_plan(data,slot))
        self.assertFalse(matches_plan(dict(data,variant='b3'),slot))
        self.assertFalse(matches_plan(dict(data,result={'transport':{'trial':'b3'}}),slot))
        self.assertFalse(matches_plan(dict(data,build='FROZEN_B'),dict(slot,build='FROZEN_B')))

    def test_fixed_deadlines_rate_and_no_catchup_burst(self):
        profile = Downlink(0)
        self.assertEqual(profile.schedule(0, 75000), .1)
        self.assertEqual(profile.schedule(.01, 75000), .2)
        self.assertAlmostEqual(profile.schedule(6, 75000), 6.4)
        self.assertAlmostEqual(profile.schedule(6.1, 75000), 6.5)
        self.assertAlmostEqual(profile.schedule(21, 75000), 21.4)
        self.assertEqual(profile.pauses, 2)
        self.assertEqual(profile.size, 375000)
        for opts in [dict(period=0), dict(stall=-1), dict(mbps=0)]:
            with self.assertRaises(ValueError):
                Downlink(0, **opts)

    def test_profile_components_and_matching_composite(self):
        rate, stall, both = (Downlink.for_profile(0, name)
                             for name in ('rate_only', 'stall_only', 'weak'))
        for now in (0., 5., 6., 7., 12.):
            delay = .30 if now in (6., 12.) else 0.
            self.assertAlmostEqual(stall.schedule(now, 75000), now + delay)
            self.assertAlmostEqual(rate.schedule(now, 75000), now + .1)
            self.assertAlmostEqual(both.schedule(now, 75000), now + delay + .1)
        self.assertEqual([rate.pauses, stall.pauses, both.pauses], [0, 2, 2])
        with self.assertRaises(ValueError):
            Downlink.for_profile(0, 'other')

    def test_timer_credit_never_prepays_bytes_or_erases_a_stall(self):
        link = Downlink(0)
        self.assertAlmostEqual(link.schedule(0,7500), .010)
        self.assertAlmostEqual(link.schedule(.017,7500,timer_credit=.007), .020)
        self.assertAlmostEqual(link.schedule(.04,7500,timer_credit=5.), .034)
        self.assertAlmostEqual(link.schedule(.6,7500), .61)
        self.assertAlmostEqual(link.schedule(6.,7500,timer_credit=.016), 6.31)
        self.assertEqual(link.pauses, 1)

    def test_receiver_skips_and_peer_change_are_not_loss(self):
        frames = list(frame_rows([[1, 10, 4, 2, 12], [4, 50, 44, 2, 54],
                                   [1, 700, None, 5, 709], [2, 720, None, 7, 725]]))
        self.assertEqual(frames[1]['skipped'], 2)
        self.assertEqual(frames[1]['receive_gap_ms'], 40)
        self.assertNotIn('present_gap_ms', frames[2])
        self.assertNotIn('receive_gap_ms', frames[3])

    def test_queue_selection_requires_matching_session_port_and_time(self):
        samples = [dict(key=k, ms=t, udp={'10012':[2048, 7], '10013':[90, 42]})
                   for k in ['x','y'] for t in (100, 400, 600)]
        rows = selected_relay(samples, 'x', 10012, 200, 500)
        self.assertEqual(rows, [dict(ms=400, relay_rx_bytes=2048, kernel_drops=7)])
        self.assertFalse(selected_relay(samples, 'x', None, 0, 700))
        self.assertIsNone(network_summary([], [])['kernel_drops_peak'])
        self.assertEqual(network_summary([], rows)['kernel_drops_peak'], 7)

    def test_overlapping_log_retains_each_window_once(self):
        self.assertEqual(media_delta([1,2,3], [1,2]), [3])
        self.assertEqual(media_delta([2,3,4], [1,2,3]), [4])
        with self.assertRaises(ValueError):
            media_delta([8,9], [1,2,3])

    def test_send_incidents_keep_transport_errors_separate(self):
        rows = list(incidents([dict(tx_audio_completed=50, tx_video_pending=1),
                               dict(tx_video_gaps=3, tx_audio_errors=1, tx_rtx_late=1)]))
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['reasons'],'tx_audio_errors|tx_video_gaps|tx_rtx_late')

    def test_archived_windows_keep_original_index_and_recompute_reasons(self):
        rows = list(incidents([dict(window=27, reasons='old', tx_audio_errors=1)]))
        self.assertEqual(rows, [dict(window=27, reasons='tx_audio_errors', tx_audio_errors=1)])

    def test_separate_frames_from_network_and_audio_faults(self):
        rows = list(incidents([dict(framesDecoded=50),dict(freezeCount=1, audio_lost=1),
                               dict(receive_gap_ms=150, framesDecoded=0)]))
        self.assertEqual(rows[0]['window'], 2)
        self.assertEqual(rows[0]['reasons'], 'freezeCount|audio_lost')
        self.assertEqual(rows[1]['reasons'], 'decode_stall|reception')

    def test_socket_samples_exclude_old_or_ambiguous_tcp_flows(self):
        from rtc_trial_sampler import TurnSampler, tcp_counters, udp_counters
        from unittest.mock import patch
        raw = '0 1400 x:6478 y:9999 ino:1234 sk:a\n  cubic rtt:45.3/1 bytes_sent:9000 notsent:10'
        self.assertEqual(tcp_counters(raw),
                         {'1234':dict(queue=1400,rtt=45.3,bytes_sent=9000,notsent=10)})
        data='header\na 0000:2711 ip 07 0000:0900 00 99 4\nb 0000:2712 ip 07 0000:0400 00 99 0'
        self.assertEqual(udp_counters(data,10001,10001), {10001:[2304,4]})
        with patch.object(TurnSampler, 'connections') as get, patch('pathlib.Path.read_text', return_value=data):
            get.side_effect = [{'old':{}}, {'old':{},'new':{'queue':90}},
                               {'new':{},'other':{}}, {'new':{}}]
            sampler=TurnSampler(6478,10000,10049)
            self.assertEqual(sampler.sample(4)['tcp']['queue'],90)
            self.assertNotIn('tcp',sampler.sample(5))
            self.assertEqual(sampler.sample(9)['tcp']['since'],4)

    def test_tcp_attribution_requires_new_single_growing_flow_and_matching_bytes(self):
        from rtc_trial_trace import attributed_flow
        from rtc_trial_sampler import tcp_counters
        raw=('0 44 host:6478 peer:80 ino:88 sk:a\n  cubic rtt:2/1 bytes_acked:1496\n'
             '  13  30300 host:6478 peer:81 ino:89 sk:b\n  cubic rtt:4/1 bytes_acked:870000')
        parsed=tcp_counters(raw)
        self.assertEqual(parsed['89']['queue'],30300)
        self.assertEqual(parsed['88']['bytes_acked'],1496)
        rows=[dict(ms=i*200,tcp=dict(flow=1,since=20,bytes_acked=i*200000)) for i in range(5)]
        wires=[dict(read=820000,closed=True)]
        matched,why=attributed_flow(rows,wires)
        self.assertEqual((len(matched),why),(5,'consistent'))
        empty=dict(ms=-20,tcp=dict(flow=1,since=20))
        self.assertEqual(attributed_flow([empty]+rows,wires),(matched,why))
        self.assertFalse(attributed_flow(rows[:2]+[empty]+rows[2:],wires)[0])
        self.assertFalse(attributed_flow([dict(ms=-20,tcp=dict(empty['tcp'],bytes_sent=200))]+rows,wires)[0])
        self.assertFalse(attributed_flow([empty]+rows[:3],wires)[0])
        for update in ({'flow':2},{'bytes_acked':2},{'bytes_acked':5000000}):
            mixed=rows[:-1]+[dict(ms=800,tcp=dict(rows[-1]['tcp'],**update))]
            self.assertFalse(attributed_flow(mixed,wires)[0])
        self.assertFalse(attributed_flow(rows+[dict(ambiguous=True)],wires)[0])
        self.assertFalse(attributed_flow(rows,wires*2)[0])
        self.assertFalse(attributed_flow(rows,[dict(read=5000000,closed=True)])[0])
        self.assertFalse(attributed_flow(rows,[dict(read=820000,closed=False)])[0])
        self.assertFalse(attributed_flow(rows[:1],wires)[0])

    def test_turn_interleaving_partial_frames_padding_and_rollover(self):
        from rtc_trial_sequences import TurnFrames
        reader = TurnFrames()

        def frame(seq, ssrc):
            return (bytes.fromhex('4001000d8060') + seq.to_bytes(2,'big') + bytes(4) +
                    ssrc.to_bytes(4,'big') + b'x' + bytes(3))

        wire = (bytes(20) + frame(65535, 7) + frame(0, 7) + frame(2, 7) +
                frame(32, 19) + frame(1, 7) + frame(3, 7) +
                bytes.fromhex('4001000c80c8') + bytes(10))
        for i in range(0, len(wire), 3):
            reader.feed(wire[i:i+3])
        self.assertEqual(reader.other, 2)
        self.assertEqual(reader.snapshot(), [
            dict(packets=5,missing=1,late=1,size=65),
            dict(packets=1,missing=0,late=0,size=13)])
        with self.assertRaises(ValueError):
            reader.feed(bytes.fromhex('ff000000'))


class TimerTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_bytes_cancel_and_rebind_loopback(self):
        import asyncio
        import socket
        from rtc_trial_link import serve_link, link_options
        done = asyncio.Event()

        async def origin(reader, writer):
            try:
                writer.write(b'x' * 40001)
                await writer.drain()
                await reader.read()
            finally:
                writer.close()
                done.set()

        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        ready, links = asyncio.Event(), []
        opts = link_options('calibrated')
        self.assertEqual(opts.pop('local_port'), 19492)
        async with await asyncio.start_server(origin,'127.0.0.1',0) as upstream:
            proxy = asyncio.create_task(serve_link('127.0.0.1',upstream.sockets[0].getsockname()[1],
                port,ready,links,measure=True,**opts))
            try:
                await asyncio.wait_for(ready.wait(), 3)
                reader, writer = await asyncio.open_connection('127.0.0.1',port)
                self.assertEqual(await asyncio.wait_for(reader.readexactly(40001), 3), b'x'*40001)
            finally:
                proxy.cancel()
                await asyncio.gather(proxy,return_exceptions=True)
            await asyncio.wait_for(done.wait(), 3)
            self.assertEqual(await asyncio.wait_for(reader.read(),3), b'')
            writer.close()
            await writer.wait_closed()
        async with await asyncio.start_server(origin,'127.0.0.1',port):
            row = links[0].wire.snapshot(0)
            self.assertTrue(row['closed'])
            self.assertIn(row['stop_reason'],('downlink_eof','uplink_eof','uplink_eof+downlink_eof','cancelled'))
            self.assertGreaterEqual(row['flow_ms'],row['last_read_ms'])
            self.assertEqual(row['timer'],'credit16-v1')
            self.assertEqual([row[k] for k in ('read','written','drained')],[40001]*3)
            self.assertGreater(row['blocks'],1)

    def test_link_modes_are_separate_and_unrecognized_modes_fail(self):
        from rtc_trial_link import link_options, LINK_MODES
        self.assertEqual(len({x[0] for x in LINK_MODES.values()}), len(LINK_MODES))
        self.assertEqual(link_options('weak'), dict(local_port=19485,profile='weak',calibrated=False,shape=True))
        self.assertEqual(link_options('calibrated_rate')['profile'],'rate_only')
        self.assertFalse(link_options('tcp_probe')['shape'])
        with self.assertRaises(ValueError):
            link_options('unknown')

    def test_reports_exclude_unattributed_tcp_and_keep_socket_specific_udp(self):
        from rtc_trial_dataset import link_samples
        relay = [dict(ms=300,relay_rx_bytes=43,kernel_drops=0)]
        tcp = [dict(ms=300,queue=124,bytes_sent=20000,notsent=52)]
        for why in (None,'multiple_candidates','missing_ack','unexpected'):
            t,u,summary = link_samples(dict(tcp_reason=why,tcp=tcp,attributed_tcp=tcp,relay_samples=relay))
            self.assertFalse(t)
            self.assertEqual(u,relay)
            self.assertIsNone(summary['tcp_queue_peak'])
            self.assertEqual(summary['kernel_drops_peak'],0)
            self.assertEqual(summary['relay_rx_peak'],43)
        t,u,summary = link_samples(dict(tcp_reason='consistent',attributed_tcp=tcp,tcp=[]))
        self.assertEqual(t,tcp)
        self.assertEqual(summary['tcp_queue_peak'],124)
        self.assertIsNone(summary['kernel_drops_peak'])

    async def test_small_blocks_carry_only_unused_wait_credit(self):
        from rtc_trial_link import wait_until
        from unittest.mock import patch
        link = Downlink(0)
        due = link.schedule(0,3750)
        with patch('rtc_trial_link.time.perf_counter',side_effect=[0.,.015]):
            credit = await wait_until(due, 0.)
        self.assertAlmostEqual(credit, .010)
        for target in (.010,.015,.020):
            due = link.schedule(.015,3750,timer_credit=credit)
            self.assertAlmostEqual(due,target)
            if target < .020:
                credit = await wait_until(due,.015)
        self.assertAlmostEqual(link.schedule(1.,3750),1.005)
