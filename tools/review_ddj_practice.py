"""Read a completed run, without importing the GUI, audio or MIDI modules."""
from collections import Counter
from pathlib import Path
import json
import math
import sys


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def read(path):
    with path.open(encoding='utf-8') as f:
        return [json.loads(line) for line in f]


def review(run):
    run = Path(run)
    check(not (run/'fault.json').exists(), 'Fault recorded in fault.json')
    check((run/'complete.json').is_file(), 'Missing completion record')
    receipt = json.loads((run/'complete.json').read_text(encoding='utf8'))
    check(isinstance(receipt, dict) and receipt.get('status') == 'closed', 'Invalid completion record')
    folder = run / 'MixCraftDJStudio'
    phases = read(folder/'device-lifecycle.jsonl')
    expected = ['midi.import','midi.enumerate_inputs','midi.open_input','midi.close_input']
    check([p['operation'] for p in phases] == [op for op in expected for _ in range(2)],
          'Missing, repeated or forbidden device operation')
    check({p['pid'] for p in phases} == {receipt['pid']}, 'Inconsistent process ID')
    check(len({p['token'] for p in phases}) == 4, 'Reused operation token')
    for a,b in zip(phases[::2], phases[1::2]):
        check(a['phase']=='begin' and b['phase']=='complete' and a['token']==b['token'],
              'Device operation incomplete')
    check('ddj-rb' in phases[4]['port'].lower() and phases[4]['port']==phases[-1]['port'],
          'Wrong input or uncertain close')
    traces = read(folder/'ddj-input.jsonl')
    check(traces and len(traces)==receipt['inputs'], 'Missing or inconsistent input trace')
    files = list((folder/'sessions').glob('*.jsonl'))
    check(len(files)==1,'Expected a single journal')
    events = read(files[0])
    check(len(events)==receipt['events'], 'Inconsistent journal length')
    check(events and all(a['frame']<=b['frame'] for a,b in zip(events, events[1:])),
          'Invalid performance clock')
    gestures, waits = Counter(), []
    applied = Counter((e['frame'],e['action'],e['deck']) for e in events)
    last = -1
    for i,row in enumerate(traces,1):
        t = row['offset_ns']
        check(row['seq']==i and t>=last and row['frame']==t*48000//1_000_000_000,
              'Input gap or unaligned timestamp')
        last = t
        check(math.isfinite(row['wait_ms']) and row['wait_ms']>=0,'Invalid input wait')
        waits.append(row['wait_ms'])
        intent = row['intent']
        if intent is None:
            continue
        name = intent[0]
        gestures[name] += 1
        key = {'knob':intent[2] if name=='knob' else '', 'jog_side':'nudge','jog_top':'jog',
               'play':'play','volume':'volume','master':'master','cross':'cross','load_row':'load'}.get(name)
        if key:
            ref = row['frame'],key,None if name in ('master','cross') else intent[1]
            check(applied[ref]>0, f'Check input {i} and journal: {name}')
            applied[ref] -= 1
    waits.sort()
    required = {'play','cue','cue_release','jog_top','jog_side','knob','volume','cross','browse','load_row'}
    return dict(input_count=len(traces), mapped=dict(gestures),
                missing=sorted(required-set(gestures)),
                GUI_wait_ms=dict(p95=round(waits[math.ceil(len(waits)*.95)-1],3),
                                 max=round(max(waits),3)),
                journal=dict(Counter(e['action'] for e in events)),
                scope='Input evidence only. Check values, screen and user observations separately.')


if __name__=='__main__':
    if len(sys.argv)!=2:
        raise SystemExit('Choose one completed practice run folder.')
    try:
        report = review(sys.argv[1])
    except (ValueError, OSError, KeyError, IndexError, TypeError) as error:
        raise SystemExit('STOP: '+str(error))
    print(json.dumps(report,indent=2))
    if report['missing']:
        raise SystemExit('Incomplete gesture coverage')
