'use strict';

// For the allowlisted calibration phrase only. No microphone, disk capture or
// remote code. Score the *decoded* incoming mono track, not an RTP loss proxy.
// This function is sent to an isolated, offline page, so it must be standalone.
function speechScore(reference, output, cycles) {
  // Use a 4 kHz reference and all four phases of the 16 kHz track. A period
  // spans exactly 3073.25 ms and cannot be rounded to 153 or 154 RTP
  // packets. Treat every repetition as its own search, including failed ones.
  const period = 12293, width = 160, minScore = 0.70;
  if (reference.length !== period || !Number.isInteger(cycles) ||
      cycles < 1 || cycles > 6 || output.length > 25 * 16000 ||
      !reference.every(Number.isFinite) || !output.every(Number.isFinite))
    throw Error('unexpected calibration array');
  const n = output.length;
  const wave = new Float32Array(n);
  const sums = new Float64Array(n + 4);
  const squares = new Float64Array(n + 4);
  for (let i = 0; i + 4 <= n; i++) {
    const value = (output[i] + output[i + 1] + output[i + 2] + output[i + 3]) / 4;
    wave[i] = value;
    sums[i + 4] = sums[i] + value;
    squares[i + 4] = squares[i] + value * value;
  }
  // 40 ms reference windows, centered and energy qualified. Keep the first
  // and last 160 ms separate from the middle, including weak consonants.
  const active = [], templates = [];
  for (let ms = 120; ms < 2240; ms += 40) {
    const part = reference.slice(ms * 4, ms * 4 + width);
    const dc = part.reduce((s, x) => s + x, 0) / width;
    const a = Float64Array.from(part, x => x - dc);
    const power = a.reduce((s, x) => s + x * x, 0);
    if (power < width * 0.007 ** 2) continue;
    active.push(ms);
    templates.push({a, power, phase: ms * 4});
  }
  if (active.length < 8) throw Error('insufficient reference');
  const speech = [];
  let previousEnd = 0;
  for (let cycle = 0; cycle < cycles; cycle++) {
    // Keep up to six separated local matches per window. Independent shifts
    // accommodate NetEq time scaling without matching arbitrary distant speech.
    const chain = [];
    let best = null;
    for (let j = 0; j < active.length; j++) {
      const {a, power, phase} = templates[j];
      const target = (cycle * period + phase) * 4;
      const lo = Math.max(previousEnd, target - 19200);
      const hi = Math.min(n - 4 * width, target + 19200);
      const peaks = [];
      for (let i = lo; i <= hi; i++) {
        const sum = sums[i + 4 * width] - sums[i];
        const energy = squares[i + 4 * width] - squares[i] - sum * sum / width;
        if (energy < power / 9 || energy > power * 9) continue;
        let dot = 0;
        for (let k = 0; k < width; k++) dot += a[k] * wave[i + 4 * k];
        const score = dot / Math.sqrt(energy * power);
        if (score >= minScore) peaks.push({i, score});
      }
      const row = [];
      peaks.sort((a,b) => b.score - a.score);
      for (const {i, score} of peaks) {
        if (row.some(p => Math.abs(p.i - i) < 128)) continue;
        const point = {j, i, target, score, prev: null, merit: score};
        for (const prev of chain) {
          const advance = target - prev.target;
          const actual = i - prev.i;
          // No reuse of one peak for two fragments. Allow 25% compression
          // and a pause but penalize jumps and preserve order.
          if (actual < 0.75 * advance || actual > advance + 6720) continue;
          const merit = prev.merit + score - Math.min(0.5, Math.abs(actual - advance) / 1280);
          if (merit > point.merit) {
            point.merit = merit;
            point.prev = prev;
          }
        }
        row.push(point);
        if (!best || point.merit > best.merit) best = point;
        if (row.length === 6) break;
      }
      chain.push(...row);
    }
    const matches = active.map(() => null);
    for (let p = best; p; p = p.prev)
      matches[p.j] = [p.i - p.target, Math.min(1000, Math.round(p.score * 1000))];
    if (best) previousEnd = best.i + 4 * width;
    speech.push(matches);
  }
  return {active, speech};
}

module.exports = {speechScore};
