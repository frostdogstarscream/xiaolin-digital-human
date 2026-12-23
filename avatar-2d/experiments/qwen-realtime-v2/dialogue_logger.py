"""Persistent dual-write dialogue & error logger (SQLite + daily redacted JSONL)."""
from datetime import datetime, timedelta
import contextlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
import traceback
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LOGGER = logging.getLogger('qwen')

_SK_RE = re.compile(r'sk-[A-Za-z0-9_-]{10,}')
_BEARER_RE = re.compile(r'Bearer\s+[A-Za-z0-9._-]+', re.IGNORECASE)

TERMINAL_STATUSES = frozenset({'completed', 'interrupted_voice', 'interrupted_manual', 'failed',
    'superseded', 'provider_cancelled', 'empty_response', 'idle_sleep', 'stopped', 'disconnected'})
_TURN_COLUMNS = frozenset({'user_text', 'assistant_text', 'status', 'level', 'error_code', 'error_message', 'mode', 'model', 'source'})
_FILTER_CLAUSES = {
    'all': '',
    'error': "WHERE level IN ('error', 'warn') OR status = 'failed'",
    'interrupted': "WHERE status IN ('interrupted_voice', 'interrupted_manual')",
    'turn': "WHERE kind = 'turn'",
}


def redact_secrets(value, extra_secrets=()):
    """Recursively mask API keys, Bearer tokens, and caller-supplied secrets."""
    if isinstance(value, str):
        out = value
        secrets = sorted({str(s) for s in extra_secrets if isinstance(s, str) and s}, key=len, reverse=True)
        for secret in secrets:
            out = out.replace(secret, '[redacted]')
        out = _BEARER_RE.sub('Bearer [redacted]', out)
        out = _SK_RE.sub('[redacted]', out)
        return out
    if isinstance(value, dict):
        return {redact_secrets(str(k), extra_secrets): redact_secrets(v, extra_secrets) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_secrets(item, extra_secrets) for item in value]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return redact_secrets(str(value), extra_secrets)


class DialogueLogger:
    """Thread-safe dialogue lifecycle & error log store backed by WAL SQLite and daily JSONL."""

    def __init__(self, directory=None, max_rows=2000, keep_days=14, extra_secrets=()):
        base = directory or os.environ.get('QWEN_STATE_DIR', str(ROOT / 'runtime/qwen-realtime-v2'))
        self.directory = Path(base)
        self.db_path = self.directory / 'dialogue_logs.sqlite3'
        self.log_dir = self.directory / 'logs'
        self.max_rows = max(1, int(max_rows))
        self.keep_days = max(1, int(keep_days))
        self.extra_secrets = tuple(s for s in extra_secrets if s)
        self._lock = threading.Lock()
        self._write_count = 0
        self._last_cleanup_day = None
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self._db() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS entries(
                    id TEXT PRIMARY KEY,
                    created REAL,
                    updated REAL,
                    kind TEXT,
                    level TEXT,
                    status TEXT,
                    mode TEXT,
                    model TEXT,
                    session_id TEXT,
                    turn_id TEXT,
                    stage TEXT,
                    source TEXT,
                    user_text TEXT,
                    assistant_text TEXT,
                    error_code TEXT,
                    error_message TEXT,
                    detail_json TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_entries_created ON entries(created DESC);
                CREATE INDEX IF NOT EXISTS idx_entries_level_status ON entries(level, status);
                CREATE INDEX IF NOT EXISTS idx_entries_turn_id ON entries(turn_id);
            ''')
        self._cleanup_old_jsonl()

    @contextlib.contextmanager
    def _db(self):
        db = sqlite3.connect(self.db_path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def _redact(self, value):
        return redact_secrets(value, self.extra_secrets)

    def _cleanup_old_jsonl(self):
        today = datetime.now().strftime('%Y-%m-%d')
        if self._last_cleanup_day == today:
            return
        self._last_cleanup_day = today
        cutoff_dt = datetime.now() - timedelta(days=self.keep_days)
        cutoff_ts = time.time() - self.keep_days * 86400
        try:
            for path in self.log_dir.glob('*.jsonl'):
                name = path.name
                stale = False
                if name.startswith('dialogue-') and len(name) == len('dialogue-YYYY-MM-DD.jsonl'):
                    try:
                        file_dt = datetime.strptime(name[9:19], '%Y-%m-%d')
                        stale = file_dt < cutoff_dt.replace(hour=0, minute=0, second=0, microsecond=0)
                    except ValueError:
                        stale = path.stat().st_mtime < cutoff_ts
                else:
                    stale = path.stat().st_mtime < cutoff_ts
                if stale:
                    path.unlink(missing_ok=True)
        except Exception as exc:
            LOGGER.warning('DialogueLogger cleanup skipped: %s', exc)

    def _append_jsonl(self, row_dict):
        self._cleanup_old_jsonl()
        today = datetime.now().strftime('%Y-%m-%d')
        target = self.log_dir / f'dialogue-{today}.jsonl'
        payload = self._redact(row_dict)
        with target.open('a', encoding='utf-8') as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + '\n')

    def _prune_unlocked(self, db):
        self._write_count += 1
        if self._write_count % 50 == 0:
            db.execute(
                'DELETE FROM entries WHERE id NOT IN (SELECT id FROM entries ORDER BY created DESC LIMIT ?)',
                (self.max_rows,),
            )

    @staticmethod
    def _parse_detail(detail_json):
        try:
            parsed = json.loads(detail_json or '{}')
            return parsed if isinstance(parsed, dict) else {'raw': parsed}
        except Exception:
            return {}

    @classmethod
    def _row_to_dict(cls, row):
        data = dict(row)
        detail = cls._parse_detail(data.pop('detail_json', '{}'))
        detail.pop('logged_jsonl', None)
        data['detail'] = detail
        return data

    def start_turn(self, turn_id, session_id='', mode='', model='', source='voice', user_text='', **detail):
        """Record the start of a dialogue turn with status='running'."""
        if not turn_id:
            return
        now = time.time()
        clean_detail = self._redact(detail or {})
        try:
            with self._lock, self._db() as db:
                db.execute(
                    'INSERT OR REPLACE INTO entries VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (
                        f'turn_{turn_id}',
                        now,
                        now,
                        'turn',
                        'info',
                        'running',
                        self._redact(str(mode or '')),
                        self._redact(str(model or '')),
                        self._redact(str(session_id or '')),
                        self._redact(str(turn_id)),
                        'turn',
                        self._redact(str(source or 'voice')),
                        self._redact(str(user_text or '')),
                        '',
                        '',
                        '',
                        json.dumps(clean_detail, ensure_ascii=False),
                    ),
                )
                self._prune_unlocked(db)
        except Exception as exc:
            if getattr(self, 'raise_write_errors', False):
                raise
            LOGGER.warning('DialogueLogger.start_turn skipped: %s', exc)

    def _update_turn_unlocked(self, db, turn_id, fields):
        entry_id = f'turn_{turn_id}'
        row = db.execute('SELECT * FROM entries WHERE id=?', (entry_id,)).fetchone()
        if not row:
            return None
        current = dict(row)
        fields = dict(fields)
        if current.get('status') in TERMINAL_STATUSES and fields.get('status') in TERMINAL_STATUSES:
            # A delayed ASR transcript may enrich a row, but another cleanup
            # cannot rewrite the terminal reason already emitted to JSONL.
            fields={k:v for k,v in fields.items() if k=='user_text'}
            if not fields:return None
        merged_detail = self._parse_detail(current.get('detail_json'))
        extra_detail = {}
        incoming_detail = fields.get('detail')
        if isinstance(incoming_detail, dict):
            extra_detail.update(incoming_detail)
        for k, v in fields.items():
            if k not in _TURN_COLUMNS and k != 'detail' and v is not None:
                extra_detail[k] = v
        if extra_detail:
            merged_detail.update(self._redact(extra_detail))

        for col in _TURN_COLUMNS:
            val = fields.get(col)
            if val is not None:
                current[col] = self._redact(str(val))
        current['updated'] = time.time()

        should_jsonl = current.get('status') in TERMINAL_STATUSES and not merged_detail.get('logged_jsonl')
        if should_jsonl:
            merged_detail['logged_jsonl'] = True
        current['detail_json'] = json.dumps(merged_detail, ensure_ascii=False)

        db.execute(
            '''UPDATE entries SET updated=?, level=?, status=?, mode=?, model=?, source=?,
               user_text=?, assistant_text=?, error_code=?, error_message=?, detail_json=? WHERE id=?''',
            (
                current['updated'],
                current['level'],
                current['status'],
                current['mode'],
                current['model'],
                current['source'],
                current['user_text'],
                current['assistant_text'],
                current['error_code'],
                current['error_message'],
                current['detail_json'],
                entry_id,
            ),
        )
        if should_jsonl:
            return self._row_to_dict(current)
        return None

    def update_turn(self, turn_id, **fields):
        """Update fields & shallow-merge detail on an existing turn; emit JSONL once on terminal transition."""
        if not turn_id:
            return
        jsonl_row = None
        try:
            with self._lock, self._db() as db:
                jsonl_row = self._update_turn_unlocked(db, turn_id, fields)
            if jsonl_row is not None:
                self._append_jsonl(jsonl_row)
        except Exception as exc:
            if getattr(self, 'raise_write_errors', False):
                raise
            LOGGER.warning('DialogueLogger.update_turn skipped: %s', exc)

    def log_event(
        self,
        stage,
        message,
        level='error',
        kind=None,
        error_code='',
        session_id='',
        turn_id='',
        mode='',
        model='',
        exc=None,
        **detail,
    ):
        """Persist an error/warn/system event to SQLite & daily JSONL; fail active running turn on error."""
        now = time.time()
        resolved_kind = kind or ('error' if level == 'error' else ('warn' if level == 'warn' else 'system'))
        clean_detail = dict(detail or {})
        if exc is not None:
            clean_detail['exception_type'] = type(exc).__name__
            clean_detail['traceback'] = ''.join(
                traceback.format_exception(type(exc), exc, exc.__traceback__)[-3:]
            )
        clean_detail = self._redact(clean_detail)
        resolved_code = self._redact(str(error_code or (type(exc).__name__ if exc is not None else '')))
        clean_message = self._redact(str(message or ''))
        entry = {
            'id': 'evt_' + uuid.uuid4().hex,
            'created': now,
            'updated': now,
            'kind': str(resolved_kind),
            'level': str(level),
            'status': 'error' if level == 'error' else ('warn' if level == 'warn' else 'ok'),
            'mode': self._redact(str(mode or '')),
            'model': self._redact(str(model or '')),
            'session_id': self._redact(str(session_id or '')),
            'turn_id': self._redact(str(turn_id or '')),
            'stage': self._redact(str(stage or '')),
            'source': 'runtime',
            'user_text': '',
            'assistant_text': '',
            'error_code': resolved_code,
            'error_message': clean_message,
            'detail_json': json.dumps(clean_detail, ensure_ascii=False),
        }
        turn_jsonl_row = None
        try:
            with self._lock, self._db() as db:
                db.execute(
                    'INSERT INTO entries VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (
                        entry['id'],
                        entry['created'],
                        entry['updated'],
                        entry['kind'],
                        entry['level'],
                        entry['status'],
                        entry['mode'],
                        entry['model'],
                        entry['session_id'],
                        entry['turn_id'],
                        entry['stage'],
                        entry['source'],
                        entry['user_text'],
                        entry['assistant_text'],
                        entry['error_code'],
                        entry['error_message'],
                        entry['detail_json'],
                    ),
                )
                if turn_id and level == 'error':
                    existing = db.execute('SELECT status FROM entries WHERE id=?', (f'turn_{turn_id}',)).fetchone()
                    if existing and existing['status'] == 'running':
                        turn_jsonl_row = self._update_turn_unlocked(
                            db,
                            turn_id,
                            {
                                'status': 'failed',
                                'level': 'error',
                                'error_code': resolved_code,
                                'error_message': clean_message,
                                'detail': {'failed_stage': str(stage or '')},
                            },
                        )
                self._prune_unlocked(db)
            self._append_jsonl(self._row_to_dict(entry))
            if turn_jsonl_row is not None:
                self._append_jsonl(turn_jsonl_row)
        except Exception as err:
            if getattr(self, 'raise_write_errors', False):
                raise
            LOGGER.warning('DialogueLogger.log_event skipped: %s', err)

    def _counts_unlocked(self, db):
        row = db.execute(
            '''SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN level IN ('error', 'warn') OR status = 'failed' THEN 1 ELSE 0 END) AS errors,
                SUM(CASE WHEN status IN ('interrupted_voice', 'interrupted_manual') THEN 1 ELSE 0 END) AS interrupted,
                SUM(CASE WHEN kind = 'turn' THEN 1 ELSE 0 END) AS turns
               FROM entries'''
        ).fetchone()
        return {
            'total': int(row['total'] or 0),
            'errors': int(row['errors'] or 0),
            'interrupted': int(row['interrupted'] or 0),
            'turns': int(row['turns'] or 0),
        }

    def query(self, filter_type='all', limit=80):
        """Return filtered log entries (newest first) and summary counts."""
        where = _FILTER_CLAUSES.get(filter_type, '')
        try:
            lim = max(1, min(500, int(limit)))
        except (TypeError, ValueError):
            lim = 80
        with self._lock, self._db() as db:
            counts = self._counts_unlocked(db)
            rows = db.execute(f'SELECT * FROM entries {where} ORDER BY created DESC LIMIT ?', (lim,)).fetchall()
        return {'entries': [self._row_to_dict(r) for r in rows], 'counts': counts}

    def export_jsonl(self, limit=500):
        """Return chronological UTF-8 JSONL text of up to `limit` latest entries."""
        try:
            lim = max(1, min(2000, int(limit)))
        except (TypeError, ValueError):
            lim = 500
        with self._lock, self._db() as db:
            rows = db.execute('SELECT * FROM entries ORDER BY created DESC LIMIT ?', (lim,)).fetchall()
        ordered = [self._row_to_dict(r) for r in reversed(rows)]
        if not ordered:
            return ''
        return '\n'.join(json.dumps(self._redact(item), ensure_ascii=False) for item in ordered) + '\n'

    def clear(self):
        """Delete all stored SQLite entries and daily JSONL files."""
        with self._lock, self._db() as db:
            db.execute('DELETE FROM entries')
            counts = self._counts_unlocked(db)
        try:
            for path in self.log_dir.glob('*.jsonl'):
                path.unlink(missing_ok=True)
        except Exception as exc:
            LOGGER.warning('DialogueLogger.clear jsonl skipped: %s', exc)
        return counts
