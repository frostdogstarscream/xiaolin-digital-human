"""Exercise the readiness command against a private loopback server only."""
import asyncio
import json
import platform
from unittest.mock import patch

import websockets
from websockets.legacy.server import serve

import probe_flash_readiness as readiness
import provider
import realtime_models


EXPECTED = {
    'early': ('account', 'open'), 'mid': ('account', 'update'),
    'late': ('account', 'settle'), 'reset': ('unavailable', 'settle'),
    'missing': ('identity', 'update'), 'voice': ('identity', 'update'),
    'model': ('identity', 'update'), 'changed': ('identity', 'settle'),
    'silence': ('timeout', 'update'), 'ok': ('ok', 'verified'),
}


async def attempt(case):
    denied = dict(code='Arrearage', message='private-fixture')
    dials, requests, endings = [], [], []

    async def handle(ws):
        dials.append(1)
        if case == 'early':
            await ws.send(json.dumps(denied))
        else:
            await ws.send(json.dumps(dict(type='session.created')))
            req = json.loads(await asyncio.wait_for(ws.recv(), 2))
            requests.append(req['type'])
            assert req['session']['voice'] == 'fixture' and req['session']['tools'] == []
            if case == 'mid':
                await ws.send(json.dumps(denied))
            elif case != 'silence':
                ack = dict(voice='fixture', model=provider.MODEL)
                if case in ('voice', 'model'):
                    ack[case] = 'different'
                elif case == 'missing':
                    ack.pop('model')
                await ws.send(json.dumps(dict(type='session.updated', session=ack)))
                if case in ('reset', 'late', 'changed'):
                    await asyncio.sleep(.035)
                    if case == 'reset':
                        await ws.close()
                    elif case == 'late':
                        await ws.send(json.dumps(denied))
                    else:
                        ack['voice'] = 'different'
                        await ws.send(json.dumps(dict(type='session.updated', session=ack)))
        async for msg in ws:
            requests.append('unexpected')
        endings.append(1)

    async with serve(handle, '127.0.0.1', 0) as server:
        port = server.sockets[0].getsockname()[1]
        with patch.object(provider, 'URL', f'ws://127.0.0.1:{port}/fixture?model=stub'), \
                patch.object(provider, 'api_key', return_value='offline'), \
                patch.object(realtime_models, 'voice_for', return_value='fixture'), \
                patch.object(readiness, 'DEADLINE', .75):
            row = await readiness.verify('test-fixture')
    assert (row['reason'], row['phase']) == EXPECTED[case], (case, row)
    assert row['released'] and row['ready'] == (case == 'ok')
    assert dials == endings == [1]
    assert requests == ([] if case == 'early' else ['session.update'])
    return dict(case=case, dials=len(dials), updates=len(requests), **row)


async def run():
    order = list(EXPECTED)
    return [await asyncio.wait_for(attempt(k), 4) for k in order + order[::-1]]


def verify():
    return dict(versions=[platform.python_version(), websockets.__version__], trials=asyncio.run(run()))


if __name__ == '__main__':
    print(json.dumps(verify()))
