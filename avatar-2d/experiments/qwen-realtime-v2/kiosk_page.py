"""Prepare the dedicated display at startup, before opening the HTTP listener."""
import hashlib
import re

_DISPLAY_ONLY = (
    '<style>[data-view]:not([data-view="chat"]),[data-avatar-switch],#mode-fay,'
    '#fay-persona-btn,#fay-mcp-btn,#fay-task-wrap,#fay-modal,#voice-view,'
    '#model-view,#knowledge-view,#logs-view{display:none!important}</style>'
)


def _between(text, start, end):
    if text.count(start) != 1 or text.count(end) != 1:
        raise ValueError("Missing or ambiguous display region " + start)
    head, _, rest = text.partition(start)
    body, sep, tail = rest.partition(end)
    if not sep:
        raise ValueError("Invalid display region " + start)
    return head, body, tail


def render_display(html, script, *, peizong):
    """Make the advertised identity independent of JS, ICE and socket readiness."""
    if peizong:
        before, guide, after = _between(html, '<template id="peizong-guide">', '</template>')
        head, _, tail = _between(before + after, '<!-- display-guide -->', '<!-- /display-guide -->')
        html = head + guide + tail
        version = hashlib.sha256(script).hexdigest()[:12]
        html = html.replace('<html ', '<html data-presenter="peizong" ', 1)
        html, count = re.subn(r'<script src="/demo\.js\?v=[^"]+">', f'<script src="/demo.js?v={version}">', html)
        if count != 1 or 'data-presenter="peizong"' not in html:
            raise ValueError("Missing Peizong display entry point")
        # Keep the title, startup message and hidden shared controls in sync.
        html = html.replace('小霖正在就位，音视频连接中…', '正在连接范总…')
        html = html.replace('小霖小霖', '你好范总').replace('小霖', '范晓晴')
    return html.replace('</head>', _DISPLAY_ONLY + '</head>', 1)
