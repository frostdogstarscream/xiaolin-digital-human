import asyncio
import copy
import json
import unittest

from rtc_trial_pressure import PressureConnector, PressureReader, LIMITS, MAX_POINTS
from rtc_pressure_summary import validate, add_pressure
from rtc_trial_sequences import TurnFrames


def packet(number):
    # Synthetic header with an opaque payload. No media input or output.
    body=b'\x80\x61'+number.to_bytes(2,'big')+bytes(4)+b'ABCD'+b'private'*176
    return b'\x40\x01'+len(body).to_bytes(2,'big')+body


class Pause:
    def __init__(self):
        self.calls=[]

    def pause_reading(self):
        self.calls.append(1)

    def resume_reading(self):
        self.calls.append(0)


class ReceiverPressure(unittest.IsolatedAsyncioTestCase):
    async def sample(self,limit):
        now=[11.]
        reader=PressureReader(limit,clock=lambda:now[0])
        transport=Pause()
        reader.set_transport(transport)
        data=b''.join(packet(i) for i in range(125) if i!=40)
        reader.feed_data(data[:64])
        now[0]+=.2
        reader.feed_data(data[64:])
        now[0]+=.3
        reader.feed_eof()
        after=TurnFrames()
        copied=bytearray()
        while block:=await reader.read(16384):
            after.feed(block)
            copied.extend(block)
        self.assertEqual(data,copied)
        self.assertEqual(transport.calls,[1,0] if limit==LIMITS[0] else [])
        report=reader.report()
        self.assertNotIn('private',json.dumps(report))
        self.assertNotIn('ABCD',json.dumps(report))
        self.assertEqual(report['stopped_ms'],300 if limit==LIMITS[0] else 0)
        self.assertEqual(report['first_gap_ms'],200)
        self.assertEqual(report['missing'],1)
        return report,dict(read=len(copied)),after.snapshot(),limit

    async def test_separate_read_limit_from_stream_loss(self):
        for limit in LIMITS:
            summary,points=validate(*await self.sample(limit))
            self.assertEqual(summary['reader_stops'],int(limit==LIMITS[0]))
            self.assertEqual(summary['reader_missing'],1)
            self.assertEqual(points[-1]['missing'],1)

    async def test_reject_inconsistent_histories(self):
        report,wire,streams,limit=await self.sample(LIMITS[0])
        for key,value in [('invalid',1),('limit',524288),('readout',0),('missing',2),('high',1),
                          ('stops',2),('overflow',1),('pending',1),('first_gap_ms',None)]:
            with self.assertRaises(ValueError):
                validate(dict(report,**{key:value}),wire,streams,limit)
        for index in (0,1,2,3,4,5,7):
            changed=copy.deepcopy(report)
            changed['points'][-1][index]=-1
            with self.assertRaises(ValueError):
                validate(changed,wire,streams,limit)

    async def test_retain_failed_diagnostic_records_and_only_export_numbers(self):
        report,wire,streams,limit=await self.sample(LIMITS[0])
        slot=dict(mode='calibrated',config='b4slice',reader_limit=str(limit),reader_probe='abc',arm='A')
        attempt=dict(variant='b4slice',pressure=[dict(report,secret='private')],reader_probe='abc',
                     wires=[wire],streams=[streams])
        row=dict(status='ok')
        tables={}
        add_pressure(tables,row,attempt,slot,'trial')
        self.assertEqual(row['reader_verified'],1)
        self.assertTrue(tables['pressure'])
        self.assertNotIn('private',json.dumps([row,tables]))
        for overrides in (dict(reader_probe='different'),dict(pressure=[None]),dict(pressure=[]),
                          dict(variant='b4start'),dict(wires=[wire,wire])):
            bad=dict(status='review')
            add_pressure({},bad,dict(attempt,**overrides),slot,'trial')
            self.assertEqual((bad['status'],bad['reader_verified']),('review',0))
        add_pressure({},row,attempt,dict(slot,arm='B'),'trial')
        self.assertEqual(row['status'],'pressure_review')

    async def test_no_flow_reuse_or_watermark_changes_midstream(self):
        connector=PressureConnector()
        for limit in (True,'524288',0,2**20):
            with self.assertRaises(ValueError):
                connector.select(limit)
        async def echo(source,dest):
            dest.write(await source.readexactly(1))
            await dest.drain()
            dest.close()
            await dest.wait_closed()
        server=await asyncio.start_server(echo,'127.0.0.1',0)
        async with server:
            port=server.sockets[0].getsockname()[1]
            connector.select(LIMITS[0])
            reader,writer=await connector('127.0.0.1',port)
            connector.select(LIMITS[1])
            writer.write(b'a')
            await writer.drain()
            self.assertEqual(await asyncio.wait_for(reader.read(16384),2),b'a')
            writer.close()
            await writer.wait_closed()
            self.assertEqual(reader.report()['limit'],LIMITS[0])

    async def test_pending_stop_and_overflow(self):
        reader=PressureReader(65536)
        reader.set_transport(Pause())
        reader.feed_data(bytes(160000))
        for i in range(MAX_POINTS+1):
            reader.sample(0.,True)
        report=reader.report()
        self.assertEqual(report['pending'],1)
        self.assertEqual(report['stopped_ms'],0)
        self.assertEqual(len(report['points']),MAX_POINTS)
        self.assertGreater(report['overflow'],0)

    async def test_unchanged_bytes_through_the_calibrated_proxy(self):
        import socket
        from rtc_trial_link import serve_link
        source=b''.join(packet(i) for i in range(220) if i!=16)
        finished=asyncio.Event()

        async def origin(reader,writer):
            try:
                writer.write(source)
                await writer.drain()
                await reader.read(1)
            finally:
                writer.close()
                finished.set()

        for limit in LIMITS:
            finished.clear()
            with socket.socket() as probe:
                probe.bind(('127.0.0.1',0))
                port=probe.getsockname()[1]
            connector=PressureConnector()
            connector.select(limit)
            ready,links=asyncio.Event(),[]
            async with await asyncio.start_server(origin,'127.0.0.1',0) as upstream:
                task=asyncio.create_task(serve_link('127.0.0.1',upstream.sockets[0].getsockname()[1],
                    port,ready,links,measure=True,calibrated=True,connector=connector))
                try:
                    await asyncio.wait_for(ready.wait(),3)
                    reader,writer=await asyncio.open_connection('127.0.0.1',port)
                    result=await asyncio.wait_for(reader.readexactly(len(source)),3)
                    self.assertEqual(result,source)
                    writer.close()
                    await writer.wait_closed()
                    await asyncio.wait_for(finished.wait(),3)
                finally:
                    task.cancel()
                    await asyncio.gather(task,return_exceptions=True)
            link,=links
            self.assertTrue(link.wire.closed)
            parsed=TurnFrames()
            parsed.feed(result)
            summary,points=validate(link.pressure,link.wire.snapshot(link.pauses),parsed.snapshot(),limit)
            self.assertEqual(summary['reader_limit'],limit)
            self.assertEqual(points[-1]['missing'],1)
