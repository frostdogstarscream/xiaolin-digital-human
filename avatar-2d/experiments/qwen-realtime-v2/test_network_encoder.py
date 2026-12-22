"""No GPU, network, real session files or credentials."""
import ast
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

# Load just this definition. Importing the gateway starts GPU dependencies and
# installs the WebRTC codec, neither of which belongs in this mocked unit test.
gw=ModuleType('isolated_network_encoder')
gw.Path=Path
source=Path(__file__).with_name('gateway50.py')
fn=next(n for n in ast.parse(source.read_bytes()).body
        if isinstance(n,ast.FunctionDef) and n.name=='adaptive_nvenc')
exec(compile(ast.Module(body=[fn],type_ignores=[]),str(source),'exec'),vars(gw))


class FakeBase:
    codec=None
    target_bitrate=6000000

    def _encode_frame(self,frame,key):
        yield ('original',key)

    def _split_bitstream(self,data):
        yield data


class CandidateEncoderTests(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        root=patch.object(gw,'Path',return_value=self.root)
        self.addCleanup(root.stop)
        root.start()
        self.marker=self.root/'.validating'
        self.verified=self.root/'verified.json'
        self.activated=self.root/'activated.json'
        self.frame=SimpleNamespace(width=1080,height=1920)
        self.encoder=gw.adaptive_nvenc(FakeBase)

    def test_strict_gate(self):
        for marker,verified,active in [
            (None,True,False),(b'',True,False),(b'network-idr\n',True,False),
            (b'network-idr',False,False),(b'network-idr',True,True)]:
            with self.subTest(marker=marker,verified=verified,active=active):
                for path,content in [(self.marker,marker),(self.verified,b'' if verified else None),
                                     (self.activated,b'' if active else None)]:
                    path.unlink(missing_ok=True)
                    if content is not None:path.write_bytes(content)
                self.assertEqual(list(self.encoder()._encode_frame(self.frame,False)),[('original',False)])

    def test_never_hijack_existing_connection(self):
        self.verified.touch()
        enc=self.encoder()
        list(enc._encode_frame(self.frame,False))
        self.marker.write_bytes(b'network-idr')
        self.assertEqual(list(enc._encode_frame(self.frame,False)),[('original',False)])

    def test_explicit_peak_profiles_and_no_live_switch(self):
        self.verified.touch()
        for rate,buffer in [(1500,240),(1800,288),(2200,352)]:
            self.marker.write_bytes(('network-idr-'+str(rate)).encode())
            enc=self.encoder()
            ctx=SimpleNamespace(encode=lambda f:[b'frame'])
            av=SimpleNamespace(CodecContext=SimpleNamespace(create=lambda *_:ctx),
                video=SimpleNamespace(frame=SimpleNamespace(PictureType=SimpleNamespace(I=1,NONE=0))))
            with patch.dict('sys.modules',{'av':av}):
                self.assertEqual(list(enc._encode_frame(self.frame,False)),[b'frame'])
                self.assertEqual(ctx.bit_rate,rate*1000)
                self.assertEqual(ctx.options['bufsize'],f'{buffer}k')
                self.assertEqual(ctx.options['maxrate'],f'{rate}k')
                self.marker.write_bytes(b'network-idr')
                self.assertEqual(list(enc._encode_frame(self.frame,False)),[('original',True)])
        self.marker.write_bytes(b'network-idr-9999')
        self.assertEqual(list(self.encoder()._encode_frame(self.frame,False)),[('original',False)])

    def test_trial_format_idr_context_and_rollback(self):
        self.verified.touch()
        for activate in (False,True):
            self.activated.unlink(missing_ok=True)
            self.marker.write_bytes(b'network-idr')
            enc=self.encoder()
            ctx=SimpleNamespace(encode=lambda f:[b'frame'])
            av=SimpleNamespace(CodecContext=SimpleNamespace(create=lambda *_:ctx),
                video=SimpleNamespace(frame=SimpleNamespace(PictureType=SimpleNamespace(I=1,NONE=0))))
            with patch.dict('sys.modules',{'av':av}):
                self.assertEqual(list(enc._encode_frame(self.frame,True)),[b'frame'])
                self.assertEqual(self.frame.pict_type,1)
                self.assertEqual((ctx.width,ctx.height,ctx.framerate,ctx.gop_size),(1080,1920,50,50))
                self.assertEqual(ctx.bit_rate,1050000)
                self.assertEqual(ctx.options['forced-idr'],'1')
                self.assertEqual(ctx.options['bufsize'],'210k')
                self.assertEqual(ctx.options['maxrate'],'1050k')
                self.assertEqual(list(enc._encode_frame(self.frame,False)),[b'frame'])
                self.assertEqual(self.frame.pict_type,0)
                if activate:self.activated.touch()
                else:self.marker.unlink()
                self.assertEqual(list(enc._encode_frame(self.frame,False)),[('original',True)])
                self.assertIsNone(enc.codec)
                self.assertEqual(list(enc._encode_frame(self.frame,False)),[('original',False)])

    def test_bounded_profile_recovers_without_reopening_or_suppressing_idr(self):
        self.verified.touch()
        self.marker.write_bytes(b'network-bounded')
        enc=self.encoder()
        ctx=SimpleNamespace(encode=lambda f:[b'encoded'])
        av=SimpleNamespace(CodecContext=SimpleNamespace(create=lambda *_:ctx),
            video=SimpleNamespace(frame=SimpleNamespace(PictureType=SimpleNamespace(I=1,NONE=0))))
        def send(key=False):
            self.assertEqual(list(enc._encode_frame(self.frame,key)),[b'encoded'])
            self.assertEqual(self.frame.pict_type,int(key))
            self.assertIs(enc.codec,ctx)
        with patch.dict('sys.modules',{'av':av}):
            send()
            self.assertEqual((ctx.gop_size,ctx.options['bufsize']),(40,'216k'))
            send(True)
            for _ in range(55):send()
            send(True)
            self.assertEqual(ctx.bit_rate,1800000)
            send(True)
            self.assertEqual(ctx.bit_rate,1650000)
            for _ in range(99):send()
            self.assertEqual(ctx.bit_rate,1650000)
            send()
            self.assertEqual(ctx.bit_rate,1800000)
