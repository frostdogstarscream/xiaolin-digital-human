"""Additional speaker continuation probes, using no remote model or WebRTC."""
import asyncio
from pathlib import Path
import sys
import time

sys.path.insert(0,'/formal/avatar-2d/experiments/qwen-realtime-v2')
from adaptive_endpoint import AdaptiveEndpoint
import compare_realtime as reference


async def run():
    root = Path('/formal')
    assert not (root/'activated.json').exists() and (root/'verified.json').is_file()
    reference.HERE = root/'validation-logs/endpoint/extra'
    for gap in (440,840):
        for i in range(0,12,2):
            # Both fixtures retain up to 100ms of leading audio.
            pcm = reference.fixture(i) + bytes(gap*32) + reference.fixture(i+1)
            gate = AdaptiveEndpoint()
            start = time.monotonic()
            for offset in range(0,len(pcm)+32*1600,1280):
                await asyncio.sleep(max(0,start+(offset+1280)/32000-time.monotonic()))
                gate.feed(pcm[offset:offset+1280].ljust(1280,b'\x00'),True)
                if gate.done or (gate.pause >= 600 and gate.decision.get('endpoint_path') != 'hold'):
                    break
            result=gate.stopped()
            print('CHECK',i,gap,(offset+1280-len(pcm))//32,
                  *[result.get(k,'-') for k in ('endpoint_path','endpoint_asr_ms',
                                               'endpoint_wait_ms','endpoint_resumes','endpoint_holds')],flush=True)


if __name__=='__main__':
    asyncio.run(run())
