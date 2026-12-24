"""Render the sanitized RTC data as a standalone, local-only HTML trace."""
import csv
import gzip
import json
from pathlib import Path
import sys


def export(root, dest):
    def table(kind):
        with (root / f'avatar-engine-rtc-{kind}.csv').open(encoding='utf-8-sig', newline='') as f:
            return list(csv.DictReader(f))

    data = {r['run']: dict(row=r, media=[], frames=[], tcp=[], relay=[]) for r in table('runs')}
    for name in ['media', 'frames']:
        with gzip.open(root / f'{name}.jsonl.gz', 'rt', encoding='utf8') as source:
            for line in source:
                r = json.loads(line)
                target = data[r.pop('run')][name]
                if name == 'frames':
                    target.append([r.get(k) for k in
                                   ('frame','presentation_ms','present_gap_ms','receive_gap_ms','decode_ms','skipped')])
                else:
                    target.append(r)
    for r in table('tcp'):
        data[r['run']]['tcp'].append(r)
    if (root/'avatar-engine-rtc-relay.csv').is_file():
        for r in table('relay'):
            data[r['run']]['relay'].append(r)
    for r in table('windows'):
        sample = data[r['run']]['media'][int(r['window'])-1]
        assert str(sample['time_ms']) == r['time_ms']
        sample['why'] = r['reasons']
    template = Path(__file__).with_suffix('.html').read_text(encoding='utf8')
    body = json.dumps(list(data.values()), ensure_ascii=True, separators=(',', ':')).replace('<', r'\u003c')
    dest.write_text(template.replace('/*OBSERVATIONS*/[]', body), encoding='utf8')


if __name__ == '__main__':
    export(Path(sys.argv[1]), Path(sys.argv[2]))
