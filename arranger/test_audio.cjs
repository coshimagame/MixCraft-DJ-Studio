// Run with node arranger/test_audio.cjs. No audio backend is opened.
const fs = require("node:fs");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const dsp = vm.runInNewContext(
  fs.readFileSync(__dirname + "/audio.js", "utf8") +
    "\n({layout,analyse,stretch,cache,render,wavHeader})",
  { setTimeout },
);
async function main() {
  const many = dsp.layout(
    Array.from({ length: 20 }, (_, i) => ({
      bars: i === 5 ? 9 : 128,
      fade: 32,
    })),
    122,
  );
  assert.equal(many[1].start, 96);
  assert.equal(many[5].in, 4);
  assert.equal(many[6].in, 4);
  for (let i = 2; i < many.length; i++)
    assert.ok(many[i].at >= many[i - 2].until);
  const sr = 44100;
  const impulse = new Float32Array(sr * 20);
  for (let i = 0; i < impulse.length; i += sr / 2) impulse.fill(1, i, i + 440);
  assert.ok(Math.abs(dsp.analyse(impulse).bpm - 120) < 0.2);
  const mono = Float32Array.from(
    { length: sr * 6 },
    (_, i) => 0.5 * Math.sin((2 * Math.PI * 440 * i) / sr),
  );
  const pair = await dsp.stretch([mono, mono.map((v) => -v)], 1.03, () => {});
  assert.ok(pair[0].every((x, i) => x === -pair[1][i]));
  assert.equal(pair[0].length, Math.ceil(mono.length / 1.03));
  const set = dsp.layout(
    [1, 2].map((id) => ({
      id,
      bars: 3,
      bpm: 120,
      cue: 0,
      gain: 0,
      fade: 8,
      swap: 50,
    })),
    120,
  );
  for (const t of set)
    dsp.cache.set(JSON.stringify([t.id, 0, 1]), [mono, mono]);
  const render = (at, n) => dsp.render(set, 120, true, at, n, "mix", () => {});
  const full = await render(4 * sr, 2 * sr),
    tail = await render(5 * sr, sr);
  assert.ok(full[0].every(Number.isFinite));
  assert.ok(tail[0].every((x, i) => Math.abs(x - full[0][i + sr]) < 1e-6));
  assert.equal(new DataView(dsp.wavHeader(sr)).getUint32(40, true), 4 * sr);
  console.log(
    "PASS: 20-track layout, pulse tempo, stereo stretch, chunk continuity, WAV size",
  );
}
main().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
