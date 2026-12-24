'use strict';
// Install before the existing transport instrumenter so a forced test relay
// and explicit local decode verification are carried by the same query.
function allowAfterCheck(page, proof, expectedHash, browser) {
  const {eligible}=require('./rtc_main_decode.cjs');
  if (proof.browser!==browser || !eligible(proof,expectedHash)) throw Error('No receiver proof');
  const goto=page.goto.bind(page);
  page.goto=(url,...options)=>{
    const target=new URL(url);
    if (target.origin!=='https://127.0.0.1:6445' || target.pathname!=='/' || target.username ||
        target.password || target.searchParams.has('rtc_main')) throw Error('Unexpected validation origin');
    target.searchParams.set('rtc_main','verified');
    return goto(target.href,...options);
  };
}

// Evaluate before closing the disposable peer. Keep only aggregate numbers,
// codec identifiers and a small decoder enumeration. No addresses or SDP.
async function sampleCodec(){
  const pc=window.qwenDemo?.pc;
  if (!pc || pc.connectionState!=='connected') return null;
  const stats=await pc.getStats();
  if(pc!==window.qwenDemo?.pc)return null;
  const tracks=[...stats.values()].filter(r=>r.type==='inbound-rtp' && r.kind==='video' && r.framesDecoded>0);
  if (tracks.length!==1) return null;
  const track=tracks[0], codec=stats.get(track.codecId);
  if (codec?.mimeType?.toLowerCase()!=='video/h264' || !Number.isInteger(codec.payloadType)) return null;
  const pt=codec.payloadType;
  const section=(pc.currentRemoteDescription?.sdp||'').split(/\r?\nm=video /);
  if (section.length!==2) return null;
  const lines=section[1].split(/\r?\nm=/)[0].split(/\r?\n/);
  const payloads=lines[0].trim().split(/\s+/).slice(2);
  if (payloads[0]!==String(pt))return null;
  const metadata=lines.filter(l=>l.startsWith('a=fmtp:'+pt+' '));
  if (metadata.length!==1)return null;
  function profile(fmtp) {
    const found=[...fmtp.matchAll(/(?:^|;)\s*profile-level-id=([\da-f]{6})\s*(?=;|$)/ig)];
    return found.length===1?found[0][1].toLowerCase():null;
  }
  const fmtp=metadata[0].slice(metadata[0].indexOf(' ')+1);
  const repaired=lines.some(l=>{
    const a=/^a=fmtp:(\d+)\s+apt=(\d+)$/.exec(l);
    return a && Number(a[2])===pt && payloads.includes(a[1]) &&
      lines.some(m=>m.toLowerCase()==='a=rtpmap:'+a[1]+' rtx/90000');
  });
  const decoder=/openh264/i.test(track.decoderImplementation)?'OpenH264':
    /ffmpeg/i.test(track.decoderImplementation)?'FFmpeg':
    /external/i.test(track.decoderImplementation)?'external':
    /libwebrtc/i.test(track.decoderImplementation)?'libwebrtc':'unspecified';
  return {pt,answer:profile(fmtp),received:profile(codec.sdpFmtpLine||''),repaired,
    mode:/(?:^|;)\s*packetization-mode=1(?:;|$)/.test(fmtp)?1:0,
    decoder,efficient:track.powerEfficientDecoder??null,decoded:track.framesDecoded,
    width:track.frameWidth,height:track.frameHeight,keyFrames:track.keyFramesDecoded,
    drops:track.framesDropped||0};
}

module.exports={allowAfterCheck,sampleCodec};
