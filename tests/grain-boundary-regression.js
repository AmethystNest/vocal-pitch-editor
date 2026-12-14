'use strict';
// Two independent defects: false grain-coverage holes in a fully voiced
// glide, and a bridged tracker dropout turning a fricative into wet audio.
const assert = require('node:assert/strict');
const PE = require('../src/engine.js');
const {continuity, quantile} = require('./boundary-metrics.js');
const sr = 44100, opts = {method:'pyin', fmax:1400};

async function risingGlide() {
  const x = new Float32Array(sr);
  const f0 = t => 115 * 2 ** (Math.min(1, Math.max(0, (t - .36) / .10)) * 5 / 12);
  let phase = 0;
  for (let i = 0; i < x.length; i++) {
    phase += 2 * Math.PI * f0(i / sr) / sr;
    x[i] = .4 * Math.sin(phase) + .12 * Math.sin(2 * phase) + .06 * Math.sin(4 * phase);
  }
  const track = PE.yinPitchTrack(x, sr, opts);
  assert.ok(track.voiced.every(Boolean), 'the reference glide must stay fully voiced');
  const notes = PE.segmentNotes(track);
  assert.equal(notes.length, 2);
  notes[0].shiftSemitones = 1.5;
  notes[1].shiftSemitones = -1.5;
  const {cells} = PE.buildGrainSchedule(sr, x.length, track, notes, {guideSignal:x});
  const [y] = PE.resynthesize([x], sr, track, notes);
  const [chunk] = await PE.resynthesizeChunked([x], sr, track, notes, {blockFrames:4096});
  const scores = [], dry = [];
  for (let j = 0; j <= 40; j++) {
    const t = .36 + j * .0025, i = Math.round(t * sr);
    dry.push(continuity(x, i, f0(t)));
    scores.push(continuity(y, i, f0(t)));
  }
  const p5 = quantile(scores, .05);
  const summary = {spans:cells.length, dryP5:quantile(dry,.05), p5, below07:scores.filter(v=>v<.7).length};
  console.log('glide, 41 points:', summary);
  assert.equal(cells.length, 1, 'a rising pitch must not retrigger the wet/dry fade');
  assert.ok(p5 > .95 && summary.below07 === 0, 'broken cycles in continuous voicing');
  for (let i = 0; i < x.length; i++) assert.ok(Math.abs(chunk[i] - y[i]) < 1e-5, 'chunk mismatch');
  // Verify the fix did not just turn correction off.
  const measured = PE.yinPitchTrack(y, sr, opts);
  for (const [t, shift] of [[.20,1.5], [.70,-1.5]]) {
    const i = measured.times.findIndex(time => time >= t);
    assert.ok(Math.abs(1200*Math.log2(measured.f0s[i] / f0(t)) - shift*100) < 20, 'pitch edit lost');
  }
}

function gap(noisy, missing) {
  const x = new Float32Array(sr), hop = 512, center = 44 * hop;
  let seed = 3;
  for (let i = 0; i < x.length; i++) {
    seed = (Math.imul(seed,1664525)+1013904223) >>> 0;
    const phase = 2 * Math.PI * 190 * i / sr;
    const inGap = i > center - hop*.45 && i < center + (Math.max(0,missing-1)+.45)*hop;
    x[i] = noisy && inGap ? .3*(seed/4294967296-.5) : .3*Math.sin(phase)+.1*Math.sin(2*phase);
  }
  const tr = PE.yinPitchTrack(x, sr, opts);
  const first = tr.times.findIndex(t => Math.round(t*sr) === center);
  assert.ok(first > 1);
  // Inject a known 1/2-frame tracker dropout, independently of pYIN's decision.
  for (let fi = first; fi < first + missing; fi++) tr.f0s[fi] = tr.voiced[fi] = tr.clarity[fi] = 0;
  const notes = PE.segmentNotes(tr).map(s => ({...s, shiftSemitones:2.45}));
  const [y] = PE.resynthesize([x], sr, tr, notes);
  let max = 0;
  for (let j = 0; j < Math.max(1,missing); j++) {
    const c = center + j*hop;
    for (let i = c - 120; i < c + 120; i++) max = Math.max(max, Math.abs(x[i]-y[i]));
  }
  if (noisy) assert.equal(max, 0, 'fricative centre was resynthesized');
  else assert.ok(max > .05, 'a periodic dropout incorrectly reverted to dry');
  return max;
}

(async () => {
  await risingGlide();
  for (const missing of [0,1,2]) {
    console.log('gap frames:', missing, 'noise delta:', gap(true,missing), 'voiced delta:', gap(false,missing));
  }
  console.log('grain-boundary-regression: PASS');
})().catch(err=>{console.error(err);process.exitCode=1;});
