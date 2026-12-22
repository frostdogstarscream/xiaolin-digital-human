"""The aggregate report never exports dialogue, including slow tool traces."""
import json
from pathlib import Path
import tempfile
import unittest

from summarize_reply_trace import summary


class SummaryTests(unittest.TestCase):
    def test_ordinary_and_tool_samples_separate(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            def write(name, *rows):
                (folder/name).write_text(''.join(json.dumps(row)+'\n' for row in rows), encoding='utf8')
            sample = dict(turn_id='a', model='flash', vad_ms=600, source='voice',
                phase='browser', validation=False, tail_to_reply_ms=950, text='private')
            second = dict(sample, turn_id='b', tool_used=True, tail_to_reply_ms=1500)
            write('browser.jsonl.1', sample)
            write('browser.jsonl', sample, second, dict(sample, turn_id='c', validation=True))
            write('slow-requests.jsonl', dict(second, phase='waiting', elapsed_ms=1001),
                  dict(second, phase='first_pcm', elapsed_ms=1200, longest_stage='second_response',
                       knowledge_sql_ms=4.1, resume_at_ms=280))
            out = summary(folder)
            self.assertEqual(out['slow_requests'],1)
            self.assertEqual(out['browser_reply']['flash/600/ordinary']['samples'],1)
            self.assertEqual(out['browser_reply']['flash/600/tool']['over_1s'],1)
            self.assertEqual(out['longest'][0]['knowledge_sql_ms'],4.1)
            self.assertEqual(out['longest'][0]['tail_to_reply_ms'],1500)
            self.assertNotIn('private', json.dumps(out))
