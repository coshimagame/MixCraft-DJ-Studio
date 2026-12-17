"use strict";
const SR = 44100,
  PI = Math.PI,
  clamp = (v, a, b) => Math.min(b, Math.max(a, v)),
  wait = () => new Promise((r) => setTimeout(r, 0));
const bar = (bpm) => 240 / bpm;
function layout(tracks, tempo) {
  const set = [];
  for (const [i, t] of tracks.entries()) {
    const prev = set.at(-1);
    const fade = prev
      ? Math.min(t.fade, Math.floor(prev.bars / 2), Math.floor(t.bars / 2))
      : 0;
    const start = prev ? prev.end - fade : 0;
    if (prev) {
      prev.out = fade;
      prev.nextSwap = t.swap;
    }
    set.push({
      ...t,
      start,
      end: start + t.bars,
      in: fade,
      out: 0,
      deck: i % 2 ? "B" : "A",
      at: Math.round(start * bar(tempo) * SR),
      until: Math.round((start + t.bars) * bar(tempo) * SR),
    });
  }
  return set;
}
// Original melodic house sketches. Repeatable noise keeps saved demo sessions reproducible.
function synth(index, stride = 1) {
  const step = 60 / 122,
    size = Math.ceil((256 * step * SR) / stride),
    left = new Float32Array(size),
    right = new Float32Array(size);
  const chord = [
    [57, 60, 64, 71],
    [53, 57, 60, 64],
    [48, 55, 59, 64],
    [55, 59, 62, 69],
  ];
  let seed = 182 + index;
  const notes = Array.from(
    { length: 128 },
    (_, n) => 440 * 2 ** ((n - 69) / 12),
  );
  const hz = (n) => notes[n];
  // Cache periodic voices instead of evaluating every oscillator on every beat.
  const period = (step * SR) / stride,
    len = Math.ceil(period) + 1;
  const voice = (n, fn) => {
    let a = new Float32Array(n);
    for (let i = 0; i < n; i++) a[i] = fn((i / period) * step);
    return a;
  };
  const kick = voice(
    len,
    (p) =>
      Math.sin(2 * PI * (49 * p + 2.6 * (1 - Math.exp(-p * 45)))) *
      Math.exp(-p * 10) *
      Math.min(1, (step - p) * 240),
  );
  const hat = voice(len, (p) =>
    p < step * 0.5 ? 0 : 0.095 * Math.exp(-(p - step * 0.5) * 34),
  );
  const clap = voice(len, (p) => 0.16 * Math.exp(-p * 24));
  const bass = chord.map((c) =>
    voice(
      len,
      (p) =>
        0.19 *
        Math.cos(2 * PI * hz(c[0] - 12) * p) *
        Math.sin((PI * p) / step) ** 2,
    ),
  );
  const pads = chord.map((c) =>
    voice(len * 8, (q) => {
      let sum = 0;
      for (let n of c) sum += Math.sin(2 * PI * hz(n) * q);
      return (
        0.046 *
        sum *
        Math.sin((PI * q) / (8 * step)) *
        (1 - 0.64 * Math.exp(-(q % step) * 10))
      );
    }),
  );
  const plucks = chord.map((c) =>
    c.map((n) =>
      voice(
        len,
        (z) =>
          Math.sin(2 * PI * hz(n + 12) * z) *
          Math.exp(-z * (10 + index * 4)) *
          Math.max(0, Math.min(1, z * 500, (step * 0.5 - z) * 250)),
      ),
    ),
  );
  const riff = [0, 2, 1, 3, 2, 1, 3, 1],
    delay = Math.round(period * 0.75);
  for (let i = 0; i < size; i++) {
    const b = i / period,
      k = Math.floor(b),
      p = Math.floor((b - k) * period),
      group = (k >> 4) % 8;
    const c = ((k >> 3) + index) % 4,
      q = Math.floor((b % 8) * period);
    const noise = (seed = (1664525 * seed + 1013904223) >>> 0) / 2147483648 - 1;
    const beat =
      (group === 4 ? 0.12 : 0.53) * kick[p] +
      noise * (hat[p] + (k % 2 && group % 4 ? clap[p] : 0));
    const low = bass[c][p],
      pad = pads[c][q],
      pluck =
        plucks[c][riff[Math.floor(b * 2) % 8]][Math.floor((b % 0.5) * period)] *
        (group === 0 || group === 7 ? 0.02 : 0.13);
    const echo = left[i - delay] || 0;
    left[i] = beat + low + pad + pluck;
    right[i] = beat + low + pad * 0.85 + pluck * 0.65 + echo * 0.11;
  }
  return [left, right];
}
async function decode(file) {
  const ctx = new OfflineAudioContext(2, 1, SR),
    data = await ctx.decodeAudioData(await file.arrayBuffer());
  return [
    data.getChannelData(0),
    data.getChannelData(Math.min(1, data.numberOfChannels - 1)),
  ];
}
function peaksOf(a) {
  const count = Math.min(8192, a.length),
    peaks = new Float32Array(count);
  for (let i = 0; i < count; i++) {
    let max = 0,
      end = Math.floor(((i + 1) * a.length) / count);
    for (let j = Math.floor((i * a.length) / count); j < end; j += 2)
      max = Math.max(max, Math.abs(a[j]));
    peaks[i] = max;
  }
  return peaks;
}
// 200 Hz onset envelope, multi-beat correlation and phase folding. Constant 4/4 only.
function analyse(a) {
  const n = Math.floor(Math.min(SR * 150, a.length) / 220),
    env = new Float32Array(n);
  let last = 0,
    energy = 0;
  for (let i = 0; i < n; i++) {
    let x = 0;
    for (let j = i * 220; j < (i + 1) * 220; j += 2) x += a[j] * a[j];
    x = Math.sqrt(x);
    env[i] = Math.max(0, x - last);
    energy += env[i] ** 2;
    last = x;
  }
  if (!energy || n < 800) return {};
  let best = 0,
    bpm = 0;
  for (let tenth = 850; tenth <= 1750; tenth++) {
    const lag = (SR * 600) / 220 / tenth;
    let score = 0;
    for (const m of [1, 2, 4, 8, 16]) {
      const d = Math.round(lag * m);
      let sum = 0;
      for (let i = d; i < n; i += 2) sum += env[i] * env[i - d];
      score += sum / Math.sqrt(m);
    }
    if (score > best) {
      best = score;
      bpm = tenth / 10;
    }
  }
  if (best / energy < 0.04) return {};
  let period = (60 * SR) / (220 * bpm),
    fold = new Float32Array(Math.ceil(period));
  for (let i = 0; i < n; i++) fold[Math.floor(i % period)] += env[i];
  let cue = Math.max(0, (fold.indexOf(Math.max(...fold)) * 220) / SR - 0.005);
  return { bpm, cue: +cue.toFixed(3) };
}
// Measure pitch-class energy at equal-tempered frequencies in sparse Hann windows.
function estimateKey(a) {
  let chroma = Array(12).fill(0);
  for (let n = 36; n < 84; n++) {
    const c = 2 * Math.cos((2 * PI * 440 * 2 ** ((n - 69) / 12)) / SR);
    for (let w = 1; w <= 24; w++) {
      let p = 0,
        q = 0,
        start = Math.floor(((a.length - 4096) * w) / 25);
      for (let j = 0; j < 4096; j++) {
        const x =
          a[start + j] * (1 - Math.cos((2 * PI * j) / 4096)) + c * p - q;
        q = p;
        p = x;
      }
      chroma[n % 12] += Math.sqrt(Math.max(0, p * p + q * q - c * p * q));
    }
  }
  let score = 0,
    key = "—";
  for (let k = 0; k < 12; k++)
    for (let minor of [true, false]) {
      const profile = minor
        ? [6, 2, 3, 5, 2, 3, 2, 5, 4, 2, 3, 3]
        : [6, 2, 3, 2, 5, 4, 2, 5, 2, 4, 2, 3];
      let s = profile.reduce(
        (v, x, i) => v + chroma[(i + k) % 12] * (x - 40 / 12),
        0,
      );
      if (s > score) {
        score = s;
        key = "C C# D Eb E F F# G Ab A Bb B".split(" ")[k] + (minor ? "m" : "");
      }
    }
  return key;
}
// Shared stereo WSOLA search. Select one splice for both channels to preserve phase.
async function stretch(src, ratio, check) {
  if (Math.abs(ratio - 1) < 1e-7) return src;
  const hop = 1024,
    overlap = 512,
    n = Math.ceil(src[0].length / ratio),
    out = [new Float32Array(n), new Float32Array(n)];
  for (let i = 0; i < n; i += hop) {
    if (i % (hop * 96) === 0) {
      await wait();
      check();
    }
    let center = Math.round(i * ratio),
      pos = center,
      best = -Infinity;
    if (i && i + overlap < n && center + overlap + 280 < src[0].length) {
      for (let x = Math.max(0, center - 280); x <= center + 280; x += 4) {
        let dot = 0,
          power = 1e-10;
        for (let j = 0; j < overlap; j += 12) {
          let l = src[0][x + j],
            r = src[1][x + j];
          dot += out[0][i + j] * l + out[1][i + j] * r;
          power += l * l + r * r;
        }
        let similarity = dot / Math.sqrt(power);
        if (similarity > best) {
          best = similarity;
          pos = x;
        }
      }
    }
    for (let ch = 0; ch < 2; ch++) {
      const dst = out[ch],
        a = src[ch];
      for (let j = 0; j < Math.min(hop + overlap, n - i); j++) {
        let t = i && j < overlap ? j / overlap : 1;
        dst[i + j] = dst[i + j] * (1 - t) + (a[pos + j] || 0) * t;
      }
    }
  }
  return out;
}
const cache = new Map();
async function samples(t, tempo, lock, check) {
  const ratio = tempo / t.bpm,
    key = JSON.stringify([t.id, t.cue, lock ? ratio : 0]);
  if (cache.has(key)) return cache.get(key);
  while (cache.size >= 2) cache.delete(cache.keys().next().value);
  const raw = t.demo != null ? synth(t.demo) : await decode(t.file);
  check();
  const from = Math.round(t.cue * SR),
    cut = raw.map((a) => a.subarray(from));
  const result = lock ? await stretch(cut, ratio, check) : cut;
  check();
  cache.set(key, result);
  return result;
}
// Render identical PCM for playback and export. Warm each one-pole filter for 50 ms
// before the chunk so cuts and seeks do not reset the audible low-frequency band.
async function render(set, tempo, lock, start, frames, mode, check) {
  const out = [new Float32Array(frames), new Float32Array(frames)],
    spb = bar(tempo) * SR;
  for (const t of set) {
    if (mode !== "mix" && mode !== t.deck) continue;
    const lo = Math.max(t.at, start),
      hi = Math.min(t.until, start + frames);
    if (hi <= lo) continue;
    const a = await samples(t, tempo, lock, check),
      ratio = lock ? 1 : tempo / t.bpm;
    const amp = 0.55 * 10 ** (t.gain / 20),
      alpha = 1 - Math.exp((-2 * PI * 165) / SR);
    let l = 0,
      r = 0;
    for (let i = Math.max(t.at, lo - 2205); i < hi; i++) {
      let x = (i - t.at) * ratio,
        j = Math.floor(x),
        f = x - j;
      let L = (a[0][j] || 0) * (1 - f) + (a[0][j + 1] || 0) * f,
        R = (a[1][j] || 0) * (1 - f) + (a[1][j + 1] || 0) * f;
      l += alpha * (L - l);
      r += alpha * (R - r);
      if (i < lo) continue;
      let u = (i - t.at) / spb,
        v = (t.until - i) / spb,
        g = amp * Math.min(1, (i - t.at) / 220, (t.until - i) / 220),
        bass = 1;
      if (u < t.in) {
        g *= Math.sin((PI * 0.5 * u) / t.in);
        bass = clamp(
          0.5 + (u - (t.in * t.swap) / 100) / Math.min(1, t.in * 0.2),
          0,
          1,
        );
      }
      if (v < t.out) {
        g *= Math.sin((PI * 0.5 * v) / t.out);
        bass = clamp(
          0.5 + (v - t.out * (1 - t.nextSwap / 100)) / Math.min(1, t.out * 0.2),
          0,
          1,
        );
      }
      out[0][i - start] += g * (L + (bass - 1) * l);
      out[1][i - start] += g * (R + (bass - 1) * r);
    }
  }
  for (const a of out)
    for (let i = 0; i < a.length; i++) {
      let v = Math.abs(a[i]);
      if (v > 0.92)
        a[i] = Math.sign(a[i]) * (0.92 + 0.075 * Math.tanh((v - 0.92) / 0.075));
    }
  return out;
}
function wavHeader(frames) {
  const h = new DataView(new ArrayBuffer(44));
  for (const [at, s] of [
    [0, "RIFF"],
    [8, "WAVEfmt "],
    [36, "data"],
  ])
    for (let i = 0; i < s.length; i++) h.setUint8(at + i, s.charCodeAt(i));
  for (const [at, x] of [
    [4, 36 + frames * 4],
    [16, 16],
    [24, SR],
    [28, SR * 4],
    [40, frames * 4],
  ])
    h.setUint32(at, x, true);
  for (const [at, x] of [
    [20, 1],
    [22, 2],
    [32, 4],
    [34, 16],
  ])
    h.setUint16(at, x, true);
  return h.buffer;
}
function pcm16(a) {
  let v = new DataView(new ArrayBuffer(a[0].length * 4));
  for (let j = 0; j < a[0].length; j++)
    for (let k = 0; k < 2; k++)
      v.setInt16(4 * j + 2 * k, Math.round(32767 * a[k][j]), true);
  return v.buffer;
}
