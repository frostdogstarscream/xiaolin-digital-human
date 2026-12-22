"""Pre-cutover only. Measure relative lip timing on identical speech and fixed poses.

Run in the otherwise idle staged container. No audio/video export or provider call.
"""
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path('/formal')
HERE = ROOT / 'validation-logs/play-fast'


def match(reference, test, radius=4):
    # Hold head pose constant so audio, not camera motion, drives this score.
    assert reference.shape == test.shape and len(test) > 2*radius
    a = reference[radius:-radius]
    errors = []
    for k in range(-radius, radius+1):
        b = test[radius+k:len(test)-radius+k]
        errors.append(float(np.abs(a-b).mean()))
    return int(np.argmin(errors))-radius, errors


def run(startup=False):
    assert __debug__ and not (ROOT / 'activated.json').exists()
    assert (HERE/'media.json').is_file() and not (ROOT/'.validating').exists()
    sys.path[:0] = [str(ROOT/'avatar-2d/experiments/presenter-50fps'),
                    str(ROOT/'avatar-2d/experiments/presenter-v2-1080'),str(HERE),str(ROOT)]
    import engine50
    import compare_realtime
    compare_realtime.HERE=HERE
    fixture=compare_realtime.fixture
    assets = engine50.Assets()
    p = engine50.Presenter(engine50.options('lip-probe'), assets, lambda _: None)
    assert p.batch_size == 4 and p.opt.r == 5
    token = p.pose
    results=[]
    for q in range(5):
        data=np.frombuffer(fixture(q),'<i2').astype(np.float32)/32768
        clip=data.reshape(-1,320)
        def predict(right, preview):
            # Force the batch phase seen when the first packet is read in slot zero.
            # Padding goes before the onset and after the tail, never into speech.
            prefix=right%4
            pcm=np.pad(clip,((30+prefix,18),(0,0)))
            p._ema_pred=None
            p._speech_recent=0
            preds=[]
            for i in range(0,len(clip)+prefix,4):
                wav=pcm[i:i+44].copy()
                if not preview:
                    wav[34+right:]=0
                batch=p._infer([token]*4,wav.ravel())
                # Central lower-face patch, same 256px source box in all three runs.
                preds.append(batch[:,138:227,57:199,:].mean(axis=3,dtype=np.float32))
            return np.concatenate(preds)[prefix:prefix+len(clip)]
        ref=predict(5 if startup else 10,True)
        movement=float(np.mean(np.abs(np.diff(ref,axis=0))))
        assert movement>0.05, 'insufficient facial motion'
        for preview in ((True,) if startup else (True,False)):
            # After reusing three unrendered idle slots the first speech frame
            # is in position 2. Compare the same samples at their own audio time.
            trial=predict(2 if startup else 5,preview)
            best,scores=match(ref,trial)
            result=dict(question=q,preview=preview,frames=len(ref),best_shift=best,
                        motion=round(movement,3),mae=[round(s,4) for s in scores])
            results.append(result)
            print('LIP',q,int(preview),len(ref),best,round(movement,2),*[round(s,3) for s in scores[3:6]],flush=True)
    (HERE/('lip-start.json' if startup else 'lip-check.json')).write_text(json.dumps(results),encoding='utf8')
    if startup:assert all(row['best_shift']==0 for row in results)


if __name__=='__main__':
    if sys.argv[1:]==['--startup']:
        HERE=ROOT/'validation-logs/audio'
        run(startup=True)
    else:
        run()
