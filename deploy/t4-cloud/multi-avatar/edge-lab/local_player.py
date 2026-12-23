"""Local-only launcher for a downloaded Xiaolin sample. No credentials required."""
import argparse
import base64
import hashlib
import json
import shutil
from pathlib import Path
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler

HERE = Path(__file__).resolve().parent
DATA = HERE.parents[3]/'output/edge-patch-lab'
SITE = DATA/'site'


def prepare():
    import av
    import cv2
    import numpy as np
    meta = json.loads((DATA/'meta.json').read_text())
    src = DATA/'base.mkv'
    if hashlib.sha256(src.read_bytes()).hexdigest() != meta['sha256']:
        raise ValueError("Asset transfer mismatch")
    dest = SITE/meta['version']
    dest.mkdir(parents=True, exist_ok=True)
    with av.open(str(src)) as stream:
        n = 0
        for frame in stream.decode(video=0):
            bgr = frame.to_ndarray(format='bgr24')
            if hashlib.sha256(bgr).hexdigest() != meta['hashes'][n]:
                raise ValueError(f"Pose mismatch at {n}")
            out = dest/f'{n}.png'
            ok, encoded = cv2.imencode('.png', bgr, [cv2.IMWRITE_PNG_COMPRESSION, 1])
            out.write_bytes(encoded.tobytes())
            if not ok or not np.array_equal(cv2.imdecode(np.fromfile(out, np.uint8), 1), bgr):
                raise IOError(out)
            n += 1
    if n != len(meta['hashes']) or n != meta['count']:
        raise ValueError('Incomplete base')
    (SITE/'clip.json').write_text(json.dumps({k:meta[k] for k in ['version','fps','count','avatar','clip']}))
    print(f'Verified {n} lossless local frames', meta['version'][:12], flush=True)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kw):
        super().__init__(*args, directory=str(SITE), **kw)

    def log_message(self, *args):
        pass

    def end_headers(self):
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        self.send_header('X-Frame-Options', 'DENY')
        super().end_headers()


def portable():
    """Make a folder that Chrome can open via file:// without a local server."""
    clip = json.loads((SITE/'clip.json').read_text())
    turns = {}
    for q in (0, 1, 12, 21):
        data = (SITE/f'turn{q}.bin').read_bytes()
        n = int.from_bytes(data[:4], 'little')
        if json.loads(data[4:4+n])['version'] != clip['version']:
            raise ValueError('Regenerate saved turns for this clip')
        turns[q] = base64.b64encode(data).decode('ascii')
    package = DATA/'offline'
    package.mkdir(exist_ok=True)
    shutil.copytree(SITE/clip['version'],package/clip['version'],dirs_exist_ok=True)
    html = (HERE/'index.html').read_text(encoding='utf-8')
    html = html.replace('在线测试</button>', '下一段</button>')
    html = html.replace('在线测试需要隔离服务，使用固定录音，不开启麦克风。', '点击下一段切换测试内容。本页不使用网络和麦克风。')
    html = html.replace('<script src="player.js">','<script src="samples.js"></script><script src="player.js">')
    (package/'index.html').write_text(html, encoding='utf-8')
    (package/'samples.js').write_text('window.offlineClip='+json.dumps(clip)+';window.savedTurns='+json.dumps(turns)+';',encoding='ascii')
    shutil.copyfile(HERE/'player.js', package/'player.js')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--prepare', action='store_true')
    parser.add_argument('--portable', action='store_true')
    parser.add_argument('--serve', action='store_true')
    args = parser.parse_args()
    if args.prepare:
        prepare()
    if args.portable:
        portable()
    if args.serve:
        if not (SITE/'clip.json').is_file():
            parser.error("Prepare the local clip first")
        for file in ('index.html','player.js'):
            shutil.copyfile(HERE/file, SITE/file)
        print('http://127.0.0.1:18780/', flush=True)
        ThreadingHTTPServer(('127.0.0.1', 18780), Handler).serve_forever()

