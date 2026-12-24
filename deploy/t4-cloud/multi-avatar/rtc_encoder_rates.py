"""Compare first-frame encoding work with independently measured video arrival."""
from collections import defaultdict

from rtc_start_quality import audit as audit_startup
from rtc_voice_experiment import audit


START = ('rate_start','rate_open','rate_first_us','rate_encoded_us','rate_input',
         'rate_output','rate_codec','rate_payload','rate_first_rtp')
FIRST = ('rate_feedback_us','rate_applied_us','rate_requested','rate_accepted')
LOW = ('rate_floor_us','rate_floor_frame','rate_floor_request','rate_floor_applied')
CUMULATIVE = ('rate_encoded','rate_low','rate_bytes','rate_updates','rate_errors')
CURRENT = ('rate_target','rate_current')


def sequence(first, start, finish):
    # A first update timestamped in the same microsecond cannot establish order.
    if first is None:
        return 'none'
    sent, applied = first
    if applied < start:
        return 'before'
    if sent > finish:
        return 'after'
    return 'concurrent'


def summarize(windows, enabled):
    values = [{k:v for k,v in w.items() if k.startswith('rate_')} for w in windows]
    result = dict(meter_result='missing', meter_samples=len(values))
    if not enabled:
        result['meter_result'] = 'unexpected' if any(values) else 'off'
        return result
    if not values or any(w.get('rate_bound') != 1 for w in values):
        return result
    previous = {}
    fixed = {}
    order = None
    for w in values:
        if (any(type(v) is not int or v<0 for v in w.values())
                or not all(k in w for k in START+CUMULATIVE+CURRENT)
                or w['rate_start']!=8_000_000 or w['rate_open']!=8_000_000
                or w['rate_encoded_us']<w['rate_first_us']
                or not 0<w['rate_payload']<w['rate_first_rtp']
                or not 0<w['rate_payload']<=w['rate_bytes']
                or not 0<w['rate_encoded'] or w['rate_low']>w['rate_encoded']
                or any(not w[k] for k in ('rate_input','rate_output','rate_codec',*CURRENT))
                or w['rate_errors'] or any(w[k]<previous.get(k,0) for k in CUMULATIVE)):
            result['meter_result'] = 'invalid'
            return result
        if w['rate_updates']:
            if (not all(k in w for k in FIRST) or w['rate_applied_us']<w['rate_feedback_us']
                    or w['rate_accepted']<=0
                    or (previous and not previous['rate_updates']
                        and w['rate_feedback_us'] < w['rate_encoded_us'])):
                result['meter_result'] = 'feedback'
                return result
            order = w['rate_feedback_us'], w['rate_applied_us']
        elif any(k in w for k in FIRST+LOW):
            result['meter_result'] = 'feedback'
            return result
        if any(k in w for k in LOW) and (
                not all(k in w for k in LOW) or not 0<w['rate_floor_applied']<1_100_000
                or w['rate_floor_frame']>w['rate_encoded'] or w['rate_floor_us']<w['rate_applied_us']):
            result['meter_result'] = 'low'
            return result
        if any(w.get(k)!=v for k,v in fixed.items()):
            result['meter_result'] = 'drift'
            return result
        fixed = {k:w[k] for k in START+FIRST+LOW if k in w}
        previous = w
    result.update(meter_result='observed', **fixed, **{k:previous[k] for k in CUMULATIVE+CURRENT})
    result['feedback_order'] = sequence(order, fixed['rate_first_us'], fixed['rate_encoded_us'])
    result['first_encode_us'] = fixed['rate_encoded_us']-fixed['rate_first_us']
    return result


def audit_rates(source, plans):
    tables = audit(source,plans,'WLAN')
    raw = defaultdict(list)
    for w in tables['media']:
        raw[w['run']].append(w)
    observations = audit_startup(tables['runs'],tables['media'])
    for slot,run,observation in zip(plans,tables['runs'],observations,strict=True):
        enabled = slot['config']=='b4rates'
        if slot['config'] not in ('b4rates','b4slice') or slot['arm']!=('B' if enabled else 'A'):
            raise ValueError('Unknown observation group')
        sample = summarize(raw[run['run']], enabled)
        run.update(sample)
        if run['status']=='ok' and sample['meter_result'] not in ('observed','off'):
            run['status']='meter_review'
        observation.update(sample)
    tables['rates'] = observations
    return tables
