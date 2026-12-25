"""Private Windows loop for offline WebRTC workers. Never change the machine policy."""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import subprocess
import sys

LIMIT=8*1024*1024


def run_isolated(job,result):
    """Retain faults as failures. Only this newly created loop runs the lab."""
    if not sys.platform.startswith('win'):
        raise RuntimeError('Windows lab required')
    result['backend']='selector'
    faults=result['loopFaults']=[]
    def fault(loop,context):
        # Numeric diagnostics only. No request, URL or exception strings.
        e=context.get('exception')
        if len(faults)<8:
            faults.append(dict(os_error=isinstance(e,OSError),code=getattr(e,'winerror',None)))
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        loop=runner.get_loop()
        loop.set_exception_handler(fault)
        runner.run(job)
    if faults:
        raise RuntimeError('Loop errors during fixture teardown')


SAMPLE_FAILURES=frozenset({
    'peer','stats','transport','pair','local','remote',
    'audio_none','video_none','audio_many','video_many',
    'disconnected','closed','crash','evaluate',
})


class SampleFailed(RuntimeError):
    def __init__(self,code):
        self.code=code if isinstance(code,str) and code in SAMPLE_FAILURES else 'unknown'
        super().__init__('Receiver observation failed')


def sample_error(message):
    """Never serialize child strings, identifiers or arbitrary fields."""
    if type(message) is dict and message.get('error')=='sample' and set(message)=={'error','code'}:
        raise SampleFailed(message['code'])
    raise RuntimeError('Browser lab error')


class PipeBrowser:
    """Selector loops on Windows do not support asyncio subprocess pipes.

    The single outstanding control command runs on a worker thread. The browser,
    relay and all media are still real. No simulated timers or backoff changes.
    """
    def __init__(self,child):
        self.child=child
        self.busy=False

    def _exchange(self,record):
        self.child.stdin.write(record)
        self.child.stdin.flush()
        line=self.child.stdout.readline(LIMIT+1)
        if not line or len(line)>LIMIT or not line.endswith(b'\n'):
            raise RuntimeError('Invalid lab frame')
        value=json.loads(line)
        if type(value) is not dict or 'error' in value:
            sample_error(value)
        return value

    async def request(self,packet):
        if self.busy:
            raise RuntimeError('Overlapping control request')
        record=(json.dumps(packet,allow_nan=False)+'\n').encode()
        if len(record)>LIMIT:
            raise ValueError('Command too large')
        self.busy=True
        try:
            return await asyncio.wait_for(asyncio.to_thread(self._exchange,record),25)
        except SampleFailed:
            # Node has sent its terminal receipt and is closing Edge. Let the
            # browser context wait for that bounded teardown before killing it.
            raise
        except BaseException:
            if self.child.poll() is None:
                self.child.kill()
            raise
        finally:
            self.busy=False


@asynccontextmanager
async def browser(driver,env):
    path=Path(driver).resolve()
    if (path.parent!=Path(__file__).resolve().parent or path.suffix!='.cjs' or
            path.name not in {'rtc_ice_lab.cjs','rtc_pulse_lab.cjs','rtc_path_lab.cjs','rtc_route_lab.cjs'}):
        raise ValueError('Expected a local WebRTC lab driver')
    child=subprocess.Popen(['node',str(path)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL,env=env,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    try:
        yield PipeBrowser(child)
    finally:
        try:
            child.stdin.close()
            await asyncio.to_thread(child.wait,10)
        except (subprocess.TimeoutExpired,BrokenPipeError):
            if child.poll() is None:
                child.kill()
            await asyncio.to_thread(child.wait,5)
            raise RuntimeError('Browser cleanup failed') from None
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
            child.stdout.close()
    if child.returncode:
        raise RuntimeError('Browser driver failed')
