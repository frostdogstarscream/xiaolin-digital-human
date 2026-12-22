"""Candidate-host driver for compare_idle_routes.cjs. Does not change the active service.
Run under python3 -B with the verified candidate's deployment module on sys.path.
The browser opens four RTC connections, all using the same route. --voice allows
synthetic validation audio in compare_browser.cjs; no model connection otherwise.
"""
import argparse
import json
import signal
import sys
import time
from pathlib import Path
import urllib.request

import release_guard as guard


def stop(*_):
    raise InterruptedError('Validation driver interrupted')


def verification_marker(mode, voice, comparison):
    if comparison not in ('original','1500','1800','2200','endpoint-1800','bounded'):
        raise ValueError('Unsupported network comparison')
    if comparison=='bounded':
        return b'network-idr-1800' if mode=='A' else b'network-bounded'
    if comparison=='endpoint-1800':
        if not voice:
            raise ValueError('Endpoint test requires synthetic validation audio')
        return b'network-idr-1800'
    if comparison!='original':
        return b'network-idr' if mode=='A' else ('network-idr-'+comparison).encode('ascii')
    if mode=='B':
        return b'network-idr'
    return b'network-voice' if voice else None


def run(release_id, voice=False, comparison='original'):
    if not __debug__:
        raise RuntimeError('Validation requires asserts')
    for sig in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, stop)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with guard.locked():
        record = guard.read(guard.RECORD)
        assert record['port'] == 8775 and record['release_id'] == release_id
        assert record.get('xiaolin_only') and guard.active()[1] != 8775
        guard.candidate(record)
        guard.verify_report(record)
        root = Path(record['release'])
        assert guard.read(root/'verified.json') == record
        marker = root/'.validating'

        def state():
            assert not (root/'activated.json').exists()
            with opener.open('http://127.0.0.1:8775/api/health', timeout=4) as r:
                h = json.load(r)
            assert h['release_id'] == release_id and h['status'] == 'ready'
            assert not h.get('wake_listening')
            if not voice or h['rtc_state']=='absent':
                assert not h['provider_connected']
            return h['rtc_state']

        assert state() == 'absent' and not marker.exists()
        print('READY',flush=True)
        for index, mode in enumerate('ABBA'):
            assert state() == 'absent' and not marker.exists()
            owned = False
            try:
                preset = verification_marker(mode, voice, comparison)
                if preset is not None:
                    with marker.open('xb') as f:
                        owned = True
                        f.write(preset)
                started = time.monotonic()
                seen = False
                connected = False
                while time.monotonic() - started < (150 if index == 0 else 95):
                    status = state()
                    if status == 'absent' and seen:
                        break
                    seen |= status != 'absent'
                    connected |= status == 'connected'
                    time.sleep(.35)
                else:
                    raise TimeoutError('No completed test connection')
                assert connected
                print('PHASE', index, mode, preset, 'ended', flush=True)
            finally:
                if owned:
                    marker.unlink(missing_ok=True)
        print('FINAL', state(), 'marker', marker.exists(), flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('release_id')
    parser.add_argument('--voice',action='store_true')
    parser.add_argument('--comparison',choices=['original','1500','1800','2200','endpoint-1800','bounded'],default='original')
    args = parser.parse_args()
    run(args.release_id, args.voice, args.comparison)
