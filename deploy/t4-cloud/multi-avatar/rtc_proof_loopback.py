"""Check candidate verification on real loopback ICE, DTLS and SCTP with no model or media."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
GW = HERE.parents[2] / 'avatar-2d/experiments/qwen-realtime-v2'
sys.path.insert(0, str(GW))
from rtc_path_proof import StandbyProof


def cases(reselection=False):
    for tier in (0, 1):
        for refresh in (False, True):
            yield tier, 'natural', refresh
        for mode in ('transient', 'clock', 'bytes', 'alias', 'type'):
            yield tier, mode, True
        yield tier, 'transient', False
        if reselection:
            yield tier, 'serial', True
            yield tier, 'missing', True


def verify(row):
    reads = row['reads']
    if row['closed'] != 1 or row['requests'] != 1 or row['done'] != 1 or row['blocked']:
        return 'scope'
    if not 1 <= len(reads) <= 4 or not all(r['active'] for r in reads):
        return 'connectivity'
    if row['mode'] in ('serial', 'missing') and (
            not row['refresh'] or len(reads) != 2 or reads[0].get('modified') is not False
            or reads[1].get('modified') is not True):
        return 'selection'
    if row['mode'] not in ('serial', 'missing') and any(r.get('modified') for r in reads):
        return 'unexpected selection change'
    if row['mode'] == 'natural':
        # A first-only miss is an observed outcome, never silently counted as a switch.
        expected = len(reads) > 0 and reads[-1]['nativeOK']
        if row['refresh'] and not expected:
            return 'unresolved'
    elif row['mode'] == 'transient':
        expected = row['refresh']
    else:
        expected = False
    if row['ok'] is not expected or row['reason'] != ('confirmed' if expected else 'unverified'):
        return 'decision'
    if row['mode'] != 'natural' and row['refresh']:
        if len(reads) < 2 or (not expected and len(reads) != 2):
            return 'reread'
        if not expected and not reads[1]['nativeOK']:
            return 'ambiguous'
    if not row['refresh'] and len(reads) != 1:
        return 'unexpected retry'
    return ''


async def exchange(process, tier, mode, refresh):
    from rtc_lab_turn import LabTurn, LOOP

    def send(payload):
        process.stdin.write((json.dumps(payload)+'\n').encode())
        process.stdin.flush()

    async def take():
        raw = await asyncio.wait_for(asyncio.to_thread(process.stdout.readline), 8)
        if not raw or len(raw) > 65536:
            raise ValueError('missing browser result')
        return json.loads(raw)

    async with LabTurn('udp') as turn:
        async def emit(kind, *, ticket, sdp):
            if tier:
                turn.allow(sdp)
            send(dict(type=kind, ticket=ticket, sdp=sdp))

        live = True
        proof = StandbyProof(LOOP, lambda: live, asyncio.create_task, emit)
        try:
            send(dict(server=turn.settings() if tier else None, mode=mode, refresh=refresh))
            msg = (await take())['packet']
            if msg['tier'] != tier or not proof.accept(msg):
                raise ValueError('request')
            result = await take()
            receipt = result['receipt']
            if receipt != dict(type='route_done', ticket=msg['ticket']):
                raise ValueError('completion')
            proof.accept(receipt)
            await proof.task
            row = result['row']
            row.update(tier=tier, mode=mode, refresh=refresh)
        finally:
            live = False
            if proof.task is not None:
                await proof.task
        counts = proof.counts
        row.update(allocations=turn.counts['allocations'], received=turn.counts['inbound'],
                   sent=turn.counts['outbound'], retired=counts['closed'])
        row['issue'] = verify(row)
        if (counts['closed'] != 1 or counts['opened'] != 1 or counts['failed']
                or counts['denied'] or counts['started'] != 1 or counts['replied'] != 1
                or turn.counts['rejected'] or turn.counts['overflow']
                or row['allocations'] != tier or bool(row['received']) != bool(tier)
                or bool(row['sent']) != bool(tier)):
            row['issue'] = 'transport'
        return row


async def run(driver, source, jobs):
    from rtc_lab_turn import LOOP
    import aiortc  # Load the native media dependencies before the 2500 ms deadline.
    env = dict(os.environ)
    cache = Path.home()/'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules'
    if (cache/'playwright').is_dir():
        env['NODE_PATH'] = str(cache)
    with subprocess.Popen(['node', '-e', driver], env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)) as process:
        try:
            process.stdin.write((json.dumps({'source':source})+'\n').encode())
            process.stdin.flush()
            header = await asyncio.wait_for(asyncio.to_thread(process.stdout.readline), 15)
            result = dict(version=json.loads(header)['version'], rows=[],
                          aiortc=aiortc.__version__)
            with patch('aioice.ice.get_host_addresses',return_value=[LOOP]):
                for job in jobs:
                    result['rows'].append(await exchange(process,*job))
            process.stdin.write(b'{"end":true}\n')
            process.stdin.flush()
            if await asyncio.to_thread(process.wait, 10):
                raise ValueError('browser')
            return result
        finally:
            if process.poll() is None:
                process.kill()


if __name__ == '__main__':
    print(json.dumps(asyncio.run(run(Path(__file__).with_suffix('.cjs').read_text('utf8'),
                                     (GW/'rtc_path_proof.js').read_text('utf8'), cases()))))
