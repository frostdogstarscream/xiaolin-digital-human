'use strict';

// A validation-only Playwright init script. No changes to the stream, player,
// document, socket, or built-in methods. The display timeline ends with the page.
function observeDisplay() {
  if (window !== top || window.readTrialDisplay) return;
  let last = null, video = null, stopped = false, vId, aId, overflow = 0, errors = 0, hidden = 0;
  const frames = [], refresh = [];
  const available = Number.isFinite;
  const micros = x => available(x) && x >= 0 ? Math.round(x * 1000) : null;
  const count = x => Number.isSafeInteger(x) && x >= 0 ? x : null;
  const max = 16000;

  function tick(timestamp) {
    if (stopped) return;
    if (refresh.length < 4 * max) refresh.push([micros(timestamp), micros(performance.now())]);
    else overflow++;
    aId = requestAnimationFrame(tick);
  }

  function frame(now, m) {
    if (stopped) return;
    const at = performance.now();
    let total = null, dropped = null;
    if (frames.length < max) {
      try {
        const stats = video.getVideoPlaybackQuality?.();
        if (stats) {
          total = count(stats.totalVideoFrames);
          dropped = count(stats.droppedVideoFrames);
        }
      } catch { errors++; }
      if (!frames.length) aId = requestAnimationFrame(tick);
      if (document.hidden) hidden++;
      const stamp = m.rtpTimestamp < 2 ** 32 ? count(m.rtpTimestamp) : null;
      const delta = last === null || stamp === null ? null : (stamp - last) >>> 0;
      last = stamp;
      frames.push([count(m.presentedFrames), micros(m.presentationTime),
        micros(m.expectedDisplayTime), micros(now), micros(at), total, dropped,
        micros(performance.now() - at), delta]);
    } else overflow++;
    vId = video.requestVideoFrameCallback(frame);
  }

  function attach() {
    if (stopped || video) return;
    const target = document.getElementById('avatar');
    if (target && typeof target.requestVideoFrameCallback === 'function') {
      video = target;
      vId = video.requestVideoFrameCallback(frame);
    }
  }

  window.readTrialDisplay = () => {
    if (!stopped) {
      stopped = true;
      if (vId != null) video.cancelVideoFrameCallback?.(vId);
      if (aId != null) cancelAnimationFrame(aId);
      document.removeEventListener('DOMContentLoaded', attach);
    }
    return {version:1, frames, refresh, overflow, errors, hidden,
      attached:!!video && video === document.getElementById('avatar')};
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', attach);
  else attach();
}

module.exports = {observeDisplay};
