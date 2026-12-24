"""Build a portable silent viewer for the recorded fictional pose rehearsal."""
import argparse
import json
import math
from pathlib import Path


def build(report, dest):
    rows = report["pose_controls"]
    if not 1 <= len(rows) <= 900 or report["rate"] != 30:
        raise ValueError("Invalid clip")
    if (not all(len(row) == 3 and all(type(x) in (float, int) and math.isfinite(x) for x in row)
                and row[0] == i * 16000 // 30 and 0 <= row[1] <= 1 and 0 <= row[2] <= 1
                for i, row in enumerate(rows)) or
            not rows[-1][0] < report["samples"] <= len(rows)*16000//30):
        raise ValueError("Invalid clock or controls")
    rig = Path(__file__).with_name("portrait.js").read_text(encoding="utf-8")
    page = """<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<title>琥珀 · 口型回放</title>
<style>
*{box-sizing:border-box}body{background:#f2f4ee;color:#153745;font:16px system-ui;margin:0;min-height:100vh;display:grid;place-items:center}
main{width:min(88vw,600px);margin:24px auto}header,footer,section{display:flex;align-items:center;justify-content:space-between;gap:14px}header{font-size:13px}
h1{margin:.4em 0;font-size:clamp(24px,5vw,36px)}small{color:#45636a}studio-portrait{width:min(70vw,45vh,355px);margin:1rem auto 2rem}
input{min-width:0;flex:1;accent-color:#15645f}button{background:#155e59;color:white;font-size:15px;padding:10px 24px;border:none;border-radius:24px;cursor:pointer}output{font-variant-numeric:tabular-nums}
footer{border-top:1px solid #c0cfca;margin-top:22px;padding:16px 0;font-size:14px}p{color:#41606a;line-height:1.6}
</style>
<main><header><b>AVATAR LAB　 /　 B7</b><small>离线 · 静音</small></header>
<h1>琥珀的口型回放</h1><small>LiteAvatar 通用口型参数　 ·　 30 FPS</small>
<studio-portrait></studio-portrait>
<section><button>播放</button><input type="range" min="0" value="0" aria-label="逐帧查看"><output></output></section>
<footer><span id="timestamp"></span><span id="shape"></span></footer>
<p>拖动滑块逐帧查看。嘴形由本机推理得到的参数驱动，挥手和眨眼由客户端控制。未载入真人形象或录音。</p></main>
<script>__RIG__</script>
<script>
const frames=__DATA__,samples=__SAMPLES__,rig=document.querySelector("studio-portrait");
const slider=document.querySelector("input"),button=document.querySelector("button");
let start=0,job=0;
slider.max=frames.length-1;
function draw(i){
  slider.value=i;
  const [sample,a,s]=frames[i];
  rig.pose(a,s,sample/16000,"wave");
  document.querySelector("output").textContent=(i+1)+" / "+frames.length;
  document.querySelector("#timestamp").textContent=(sample/16000).toFixed(3)+" 秒";
  document.querySelector("#shape").textContent="开合 "+Math.round(a*100)+"%";
}
function stop(){cancelAnimationFrame(job);job=0;button.textContent="播放";}
function step(now){
  const t=Math.max(0,(now-start)/1000);
  draw(Math.min(frames.length-1,Math.floor(t*30)));
  if(t*16000>=samples){stop();return;}
  job=requestAnimationFrame(step);
}
button.onclick=()=>{
  if(job){stop();return;}
  if(+slider.value===frames.length-1)draw(0);
  button.textContent="暂停";
  start=performance.now()-1000*(+slider.value)/30;
  job=requestAnimationFrame(step);
};
slider.oninput=()=>{stop();draw(+slider.value);};
draw(0);
</script></html>"""
    dest.write_text(page.replace("__RIG__", rig).replace("__DATA__", json.dumps(rows))
                    .replace("__SAMPLES__", str(int(report["samples"]))), encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("report", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(json.loads(args.report.read_text(encoding="utf-8")), args.output)
