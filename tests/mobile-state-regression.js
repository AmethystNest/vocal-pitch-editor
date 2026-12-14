'use strict';
// Real application callbacks, with synthetic DOM, share sheet and audio lifecycle.
// No browser, native picker, iOS backgrounding or audible output is claimed here.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require.resolve('../src/app.js'), 'utf8');
function section(from, to) {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert(start >= 0 && end > start, 'missing app code: ' + from);
  return source.slice(start, end);
}
function fixture() {
  const events = {}, saved = [], buttons = {}, toasts = [];
  const S = {audioSessionId: 1, editRevision: 0, audioRevision: 0, previewSegId: 42,
    sr: 44100, origChannels: [new Float32Array(1)], fileBaseName: 'first', pendingResynthSet: new Set()};
  const $ = id => buttons[id] ||= {
    innerHTML: 'original', dataset: {}, disabled: false, getAttribute: () => null,
    setAttribute() {}, removeAttribute() {}, addEventListener(name, fn) { this[name] = fn; }
  };
  class Audio {
    constructor() { this.state = 'running'; }
    addEventListener(name, fn) { this[name] = fn; }
    async resume() { this.state = 'running'; }
  }
  const context = {
    S, $, IS_IOS: false, IS_ANDROID: true, WORKER_IS_IOS: false,
    window: {AudioContext: Audio, addEventListener(name, fn) { events[name] = fn; }},
    document: {hidden: false, addEventListener(name, fn) { events[name] = fn; },
      createElement: () => ({click() { saved.push(this.download); }}),
      body: {appendChild() {}, removeChild() {}}},
    navigator: {share: async () => {}, canShare: () => true}, File, Blob, URL: {createObjectURL: () => 'blob:test'},
    PE: {encodeWavChunked: async () => new Blob(['WAV'])}, performance, console,
    toastMsg: text => toasts.push(text), setTimeout() {}, clearTimeout() {}, runPendingResynth() {},
    flushResynth: async () => {}, cancelActiveInteraction() {}, updateUndoBtn() {}, updateAccessibleNoteNav() {},
    setRefProgress() {}, hideInspector() {}, stopPlayback() { S.playing = false; }, stopReference() { S.refPlaying = false; }
  };
  vm.createContext(context);
  vm.runInContext(section('  function ensureAudioContext()', '  async function estimateWavMemoryMB') +
    section("  document.addEventListener('visibilitychange', () => {", '  const IS_IOS =') +
    section('  function releaseAudioMemory()', '  function makeMonoForAnalysis') +
    section('  function scheduleResynth(', '  async function runPendingResynth(') +
    section('  let pendingExportFile =', '  // Ensures S.editedChannels'), context);
  return {ctx: context, S, events, btn: $('exportBtn'), saved, toasts};
}
async function test() {
  {
    const {ctx, btn, saved} = fixture();
    let calls = 0;
    ctx.navigator.share = async () => { calls++; throw {name: 'AbortError'}; };
    await btn.click();
    assert.equal(calls, 0);
    assert.equal(btn.dataset.exportAction, 'share');
    await btn.click();
    assert.equal(calls, 1);
    assert.deepEqual(saved, [], 'cancel must not download automatically');
    assert.equal(btn.dataset.exportAction, 'download', 'cancel must keep the prepared WAV');
    await btn.click();
    assert.deepEqual(saved, ['first_edited.wav']);
  }
  for (const edit of [true, false]) {
    const {ctx, btn} = fixture();
    await btn.click();
    if (edit) ctx.scheduleResynth(0); else ctx.releaseAudioMemory();
    assert.equal(btn.dataset.exportAction, undefined, 'an edit/import must invalidate a prepared WAV');
  }
  for (const edit of [true, false]) {
    const {ctx, btn} = fixture();
    let finish;
    ctx.PE.encodeWavChunked = () => new Promise(resolve => { finish = resolve; });
    const encoding = btn.click();
    await new Promise(setImmediate);
    if (edit) ctx.scheduleResynth(0);
    else { ctx.releaseAudioMemory(); btn.disabled = true; }
    finish(new Blob(['obsolete']));
    await encoding;
    assert.equal(btn.dataset.exportAction, undefined, 'late WAV must be discarded');
    assert.equal(btn.disabled, !edit, 'old encoder must not enable new loading session');
  }
  {
    const {ctx, btn, S} = fixture();
    let release;
    ctx.navigator.share = () => new Promise(resolve => { release = resolve; });
    await btn.click();
    const sharing = btn.click();
    ctx.releaseAudioMemory();
    S.origChannels = [new Float32Array(1)]; S.fileBaseName = 'second';
    await btn.click();
    release();
    await sharing;
    assert.equal(btn.dataset.exportAction, 'share', 'obsolete share completion erased a newer export');
  }
  {
    const {ctx, S, events} = fixture();
    S.playing = S.refPlaying = true;
    S.soloSource = {stop() { S.soloStopped = true; }};
    events.pagehide();
    assert(!S.playing && !S.refPlaying && S.soloStopped && S.previewSegId == null);
    const ac = await ctx.unlockAudio();
    ac.state = 'interrupted';
    events.pageshow();
    assert.equal(ac.state, 'running');
    ac.state = 'closed';
    assert.notEqual(await ctx.unlockAudio(), ac, 'a closed context cannot resume');
  }
  console.log('mobile-state-regression: PASS (WAV cancel, edit/import races, pagehide, interrupted/closed contexts)');
}
test().catch(error => { console.error(error); process.exitCode = 1; });
