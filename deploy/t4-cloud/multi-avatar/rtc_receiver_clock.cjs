'use strict';
// Passive diagnostic installed only by the local, isolated 4090 runner.
// Frame timestamps already come from the locked browser script.
function installClock() {
  if (window.top !== window || window.receiverTiming) return;
  const anchor = () => [Math.round(performance.timeOrigin + performance.now()), Date.now()];
  let last = performance.now();
  const delays = [];
  const begin = anchor();
  let overflow = 0;
  let background = document.hidden;
  const onVisibility = () => { if (document.hidden) background = true; };
  document.addEventListener('visibilitychange', onVisibility);
  const beat = () => {
    const now = performance.now();
    if (now - last >= 100) {
      if (delays.length < 500) delays.push([Math.round(last), Math.round(now)]);
      else overflow++;
    }
    last = now;
  };
  const timer = setInterval(beat, 50);
  window.receiverTiming = async () => {
    clearInterval(timer);
    beat();
    document.removeEventListener('visibilitychange', onVisibility);
    const end = anchor();
    let decoder = 'unknown', efficient = null, meanDecodeUs = null;
    try {
      const stats = await window.qwenDemo.pc.getStats();
      const video = [...stats.values()].filter(s => s.type === 'inbound-rtp' && s.kind === 'video');
      if (video.length === 1) {
        const v = video[0];
        if (/D3D11|D3D12|DXVA/i.test(v.decoderImplementation || '')) decoder = 'windows_hardware';
        else if (/FFmpeg|OpenH264|libvpx|dav1d/i.test(v.decoderImplementation || '')) decoder = 'software';
        if (typeof v.powerEfficientDecoder === 'boolean') efficient = v.powerEfficientDecoder;
        if (Number.isFinite(v.totalDecodeTime) && v.totalDecodeTime >= 0 && v.framesDecoded > 0)
          meanDecodeUs = Math.round(v.totalDecodeTime * 1e6 / v.framesDecoded);
      }
    } catch { /* a missing statistic stays unknown */ }
    return {begin, end, origin: Math.round(performance.timeOrigin), background,
      delays, overflow, decoder, efficient, meanDecodeUs};
  };
}
module.exports = {installClock};
