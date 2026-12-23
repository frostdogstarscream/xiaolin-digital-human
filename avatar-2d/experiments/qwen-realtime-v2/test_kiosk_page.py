"""Check the initial HTML without starting an avatar or relying on a working socket."""
import hashlib
from pathlib import Path
import unittest

from kiosk_page import render_display


class DisplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (Path(__file__).parent / "index.html").read_text("utf-8")

    def test_identity_and_prompts_arrive_before_javascript(self):
        html = render_display(self.html, b"display", peizong=True)
        self.assertIn('<html data-presenter="peizong"', html)
        self.assertNotIn('小霖', html)
        self.assertNotIn('<template', html)
        for key in ('holo-samples','holo-role-badge','holo-wake-word','boot-retry'):
            self.assertEqual(html.count(f'id="{key}"'), 1, key)
        for expected in ('范晓晴 · 劳模创新示例馆', '你好范总', '示例馆是哪年成立的？',
                         '示例馆有多少展项？', '示例馆问题30？', '正在连接范总'):
            self.assertIn(expected, html)

    def test_changed_browser_code_gets_its_own_url(self):
        for payload in (b"first", b"second"):
            html = render_display(self.html, payload, peizong=True)
            self.assertIn('/demo.js?v=' + hashlib.sha256(payload).hexdigest()[:12], html)
            self.assertEqual(html.count('<script src='), 1)

    def test_other_display_keeps_its_default_role(self):
        html = render_display(self.html, b"first", peizong=False)
        self.assertIn('<html lang="zh-CN">', html)
        self.assertIn('小霖 · 全息语音交互', html)
        self.assertIn('#voice-view', html)
        self.assertNotIn('范晓晴 · 劳模创新示例馆', html.split('<template')[0])

    def test_incomplete_deployment_does_not_serve_the_wrong_guide(self):
        for marker in ('<!-- display-guide -->', '<template id="peizong-guide">', '/demo.js?v='):
            with self.subTest(marker=marker), self.assertRaises(ValueError):
                render_display(self.html.replace(marker, ''), b"first", peizong=True)
