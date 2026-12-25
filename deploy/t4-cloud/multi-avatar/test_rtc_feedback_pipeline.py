"""One deterministic, local getStats -> WebSocket -> log -> reconciliation exercise."""

from pathlib import Path
import json
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

from rtc_feedback_audit import compare


HERE = Path(__file__).resolve().parents[3] / "avatar-2d/experiments/qwen-realtime-v2"

# Simulated seconds. Do not advance the wall clock or create a real connection.
PROBE = r"""
const monitor=require('./performance_monitor.js');
(async()=>{
  let tick, reads=0, count=0, duration=0;
  const rows=[];
  const pc={connectionState:'connected',getStats(){
    const i=++reads;
    if(i%37===0){count++;duration+=269;}
    if(i%157===0){count+=2;duration+=517;}
    if(i%101===0){count++;duration+=171;}
    return new Map([['v',{type:'inbound-rtp',kind:'video',id:'private',ssrc:2147483355,
      timestamp:i*1000,bytesReceived:i*25000,framesDecoded:i*50,
      freezeCount:count,totalFreezesDuration:duration/1000}]]);
  }};
  monitor.tracePlayout(pc);
  global.document={hidden:false,addEventListener(){},removeEventListener(){}};
  const demo={pc,checkRoute(){},wakeState:'waiting',ws:{
    readyState:1,bufferedAmount:0,send(buf){rows.push(JSON.parse(buf).metrics);}
  }};
  global.setInterval=f=>{tick=f;return 0;};
  const stop=monitor.watch(demo,{}, {},()=>{throw Error('unexpected reconnect')});
  for(let i=1;i<=10001;++i){
    demo.ws.bufferedAmount=(i%37===0)?16384:0;
    await tick();
  }
  stop();
  console.log(JSON.stringify({rows,count,duration,reads}));
})()
"""


class Clock:
    current = 0

    def monotonic(self):
        return self.current

    def time(self):
        return self.current


@unittest.skipUnless(shutil.which("node"), "Node.js required for the browser-side validation test")
class CrossRuntime(unittest.TestCase):
    def test_only_missing_intervals_are_accounted_for(self):
        with patch.object(sys, "path", [str(HERE), *sys.path]):
            import performance_monitor as monitor
        self.assertEqual(Path(monitor.__file__).resolve().parent, HERE)
        raw = subprocess.check_output(["node", "-e", PROBE], cwd=HERE, timeout=30)
        self.assertNotIn(b"private", raw)
        self.assertNotIn(b"2147483355", raw)
        source = json.loads(raw)
        self.assertEqual((source["reads"], len(source["rows"])), (10001, 9730))
        self.assertEqual((source["count"], source["duration"]), (495, 122130))
        p = monitor.PerformanceMonitor("unused")
        windows = []
        clock = Clock()

        def collect(_, record):
            windows.append(dict(record, window=len(windows) + 1))

        with patch.object(monitor, "enqueue", collect), patch.object(monitor, "time", clock):
            for sample in source["rows"]:
                seq = sample["playout_sequence"]
                clock.current = p.last + 0.25 if seq % 157 == 0 else seq
                p.observe(sample, validation=True, playout_meter=True)
        self.assertEqual(len(windows), 9668)
        self.assertEqual(len(p.windows), 60)
        result, gaps = compare(
            dict(status="ok", freezes=source["count"], freeze_ms=source["duration"]), windows
        )
        self.assertEqual(len(gaps), 329)
        self.assertEqual(
            (result["missing"], result["withheld"], result["submitted_unmatched"]), (332, 270, 62)
        )
        self.assertGreater(result["server_count"], 0)
        self.assertGreater(result["unseen_count"], 0)
        self.assertEqual(result["delta_count"], result["unseen_count"])
        self.assertEqual(result["delta_ms"], result["unseen_ms"])
        self.assertEqual(result["server_count"] + result["unseen_count"], 495)
