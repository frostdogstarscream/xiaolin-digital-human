"""Check a sealed A/B trial, retaining failed attempts and only typed diagnostics."""
import argparse
import csv
import hashlib
import json
import re
from pathlib import Path

from rtc_trial_dataset import collect, matches_plan, write_tables


def validate_artifacts(source, slots, attempts, *, separate_archives=False):
    """A partial result is legitimate. A missing slot or different question script isn't."""
    if not slots or len(slots) != len(attempts) or len({p['slot'] for p in slots}) != len(slots):
        raise ValueError('Need one unique slot for every attempt, including failures')
    expected = {k: hashlib.sha256((source / f).read_bytes()).hexdigest() for k, f in (
        ('sha256', 'B.zip'), ('question_file', 'sealed/peizong_voice_test.cjs'),
        ('browser_file', 'sealed/rtc_trial_browser.cjs'))}
    expected['build'] = (source / 'B.id').read_text(encoding='ascii').strip()
    if any('voice_file' in p or p.get('config')=='b4grace' for p in slots):
        expected['voice_file'] = hashlib.sha256((source/'sealed/rtc_trial_voice.py').read_bytes()).hexdigest()
    expected_a = expected
    if separate_archives:
        expected_a = dict(expected, sha256=hashlib.sha256((source/'A.zip').read_bytes()).hexdigest(),
                          build=(source/'A.id').read_text(encoding='ascii').strip())
        if any(p.get('arm') not in ('A','B') for p in slots):
            raise ValueError('Missing archive assignment')
    for p, w in zip(slots, attempts):
        target_archive = expected_a if p.get('arm') == 'A' else expected
        if (p['status'] != 'locked' or any(p.get(k) != v for k, v in target_archive.items())
                or w.get('voice_probe') != expected.get('voice_file')
                or any(w.get(key) != p[target] for key, target in (
                    ('variant', 'config'), ('mode', 'mode'), ('build', 'build'),
                    ('bench', 'question_file'), ('browser_probe', 'browser_file')))):
            raise ValueError('Artifact or order mismatch at ' + p['slot'])


def classify(w, row, plan, count):
    # Do not retain free text, prompt contents, transcripts, or provider detail.
    stats = w.get('stats') or {}
    result = w.get('result') or {}
    err = str(w.get('error') or '')
    if w.get('parallel') or row['status'] in ('parallel', 'guard_stop'):
        return 'guard_stop'
    if not stats and 'disconnected' in err:
        return 'connection_lost'
    if (stats.get('voice', {}).get('lifecycle', {}).get('provider_internal_error')
            or re.search(r'"why"\s*:\s*"InternalError"', err)):
        return 'internal_error'
    if 'missing the question about' in err:
        return 'truncated_input'
    # The sealed runner prints just the assertion's line number before its counters.
    if re.search(r'\b2 !== 1\b', err) and re.search(r'\s371\s+\{', err):
        return 'split_input'
    if count is None:
        return 'incomplete'
    if w.get('returncode') != 0:
        return 'script_exit'
    if result.get('shortInputs'):
        return 'short_followup'
    if result.get('timingGaps'):
        return 'timing_gaps'
    if count < int(plan['questions']):
        return 'missing_turn'
    if not matches_plan(w, plan) or stats.get('model') != plan['model']:
        return 'config_mismatch'
    if not row['route_ok']:
        return 'route_review'
    if not (stats.get('trial_idle') and stats.get('live_idle') and row['released']):
        return 'release_check'
    if row['status'] != 'ok':
        return 'trace_review'
    return None


def add_checks(tables, slots, attempts):
    checks = []
    for row, p, w in zip(tables['runs'], slots, attempts, strict=True):
        if row['slot'] != p['slot'] or row['run'] != w['key'] + '-' + w['mode']:
            raise ValueError('Trial does not correspond to its slot')
        stats = w.get('stats') or {}
        count = row['questions'] if w.get('result') else None
        row['questions'] = count
        reason = classify(w, row, p, count)
        if reason and row['status'] == 'ok':
            row['status'] = 'review'
        checks.append(dict(run=row['run'], slot=p['slot'], scenario=p['mode'],
            min_observations=int(p['questions']), exit_code=w.get('returncode'),
            complete_summary=int(count is not None), summary_count=count, reason=reason,
            trial_idle=stats.get('trial_idle'), site_idle=stats.get('live_idle'),
            site=stats.get('live_id'), snapshot=stats.get('snapshot')))
    tables['checks'] = checks
    return tables


def audit(source, slots, interface, *, separate_archives=False):
    attempts = [json.loads(line) for line in (source/'ab.jsonl').read_bytes().splitlines()]
    validate_artifacts(source, slots, attempts, separate_archives=separate_archives)
    return add_checks(collect(source, slots, interface), slots, attempts)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('source', type=Path)
    cli.add_argument('dest', type=Path)
    cli.add_argument('plans', type=Path, nargs='+', help='Locked CSVs in capture order')
    cli.add_argument('--interface', default='WLAN')
    args = cli.parse_args()
    slots = []
    for path in args.plans:
        with path.open(encoding='utf8', newline='') as handle:
            slots.extend(csv.DictReader(handle))
    tables = audit(args.source, slots, args.interface)
    write_tables(tables, args.dest)
    print(json.dumps(dict(attempts=len(slots),
                          complete=sum(c['complete_summary'] for c in tables['checks']),
                          review=sum(bool(c['reason']) for c in tables['checks']))))
