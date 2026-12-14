'use strict';
// Deterministic async races in the real resynthesis/playback control flow.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require.resolve('../src/app.js'), 'utf8');
function extract(from, until) {
  const start = source.indexOf(from);
  const end = source.indexOf(until, start);
  assert(start >= 0 && end > start, `missing source boundary: ${from}`);
  return source.slice(start, end);
}
const code = extract('  async function runPendingResynth() {', '  function segmentToPlain(') +
  extract('  function estimateLiveAudioMemoryMB() {', '  function yinOptsForSampleRate(') +
  extract('  function getPlayheadTime() {', '  function hitTestSegment(') +
  extract('  function seekTo(t) {', "  $('playBtn').addEventListener('click'");
function deferred() {
  let resolve;
  const promise = new Promise(r => { resolve = r; });
  return {promise, resolve};
}
const settle = () => new Promise(resolve => setImmediate(resolve));
const close = (a, b) => assert(Math.abs(a - b) < 1e-9, a + ' !== ' + b);

// Run the actual transport, not just a "playing" flag. The Web Audio mock records
// scheduling and disconnection; waveform-level checks belong to the browser test.
async function harness() {
  const sources = [], errors = [], document = {hidden: false};
  const ac = {
    currentTime: 0, sampleRate: 48000, destination: {},
    createBufferSource() {
      const src = {
        stops: [], connect(node) { this.gainNode = node; },
        disconnect() { this.detached = true; },
        start(when, offset) {
          if (ac.failStart) throw new Error('start rejected');
          this.when = when; this.offset = offset;
        },
        stop(when) { this.stops.push(when); }
      };
      sources.push(src);
      return src;
    },
    createGain() {
      const events = [];
      return {events, connect() {}, disconnect() { this.detached = true; }, gain: {
        setValueAtTime(v, t) { events.push(['set', v, t]); },
        linearRampToValueAtTime(v, t) { events.push(['ramp', v, t]); }
      }};
    }
  };
  const S = {
    audioSessionId: 1, editRevision: 0, audioRevision: 0, playing: false,
    origChannels: [new Float32Array(400)], editedChannels: [new Float32Array(400)],
    editedBuffer: {duration: 4}, sr: 100, numCh: 1, pendingFullResynth: false,
    pendingResynthSet: new Set(), resynthBusy: false, resynthQueued: false,
    playStartOffsetSec: 1, playbackGeneration: 0, previewSegId: null, audioCtx: ac
  };
  const controls = {playBtn: {}};
  const h = {S, ac, document, sources, errors, unlocks: 0, rebuilt: 0};
  const c = {
    S, document, $: name => controls[name], doFullResynth: async () => h.render?.promise,
    flushResynth: async () => h.pending,
    rebuildEditedBuffer: async () => {
      h.rebuilt++;
      if (h.buffer) await h.buffer.promise;
      S.editedBuffer = {duration: 4, revision: S.audioRevision};
    },
    unlockAudio: async () => { h.unlocks++; if (h.rejectUnlock) throw new Error('locked'); },
    stopReference() {}, requestAnimationFrame() {}, toastMsg() {},
    render() {}, clearTimeout() {}, console: {error: err => errors.push(err.message)}
  };
  vm.createContext(c);
  vm.runInContext(code, c);
  h.c = c;
  h.edit = () => {
    S.editRevision++;
    S.pendingFullResynth = true;
    return h.pending = c.runPendingResynth();
  };
  await c.startPlayback();
  assert.equal(sources.length, 1);
  ac.currentTime = sources[0].when + 0.5;
  close(c.getPlayheadTime(), 1.5);
  return h;
}

async function handoff() {
  const h = await harness();
  const {S, ac, c, sources} = h;
  const first = sources[0], clock = S.playStartCtxTime;
  const bytes = 400 * 4;
  const copies = () => c.estimateLiveAudioMemoryMB() * (1024 * 1024) / bytes;
  assert.equal(copies(), 3, 'cache alias counted once');
  await h.edit();
  const second = sources[1];
  assert(second && second.when > ac.currentTime);
  close(second.offset, first.offset + second.when - first.when);
  const end = second.when + 0.012;
  assert.deepEqual(first.gainNode.events, [['set', 1, second.when], ['ramp', 0, end]]);
  assert.deepEqual(second.gainNode.events, [['set', 0, second.when], ['ramp', 1, end]]);
  assert.deepEqual(first.stops, [end]);
  assert.equal(copies(), 4, 'both buffers counted during overlap');
  assert.equal(h.unlocks, 1, 'no asynchronous re-unlock');
  assert.equal(S.playStartCtxTime, clock);
  close(c.getPlayheadTime(), 1.5);

  // More renders before the outgoing source has ended: never interrupt the
  // first fade or allocate more than two simultaneous main playback buffers.
  await h.edit(); await h.edit();
  c.tick();
  assert(S.playing && !first.detached && !second.detached);
  assert.equal(h.rebuilt, 1);
  assert.deepEqual(first.stops, [end]);
  assert.equal(sources.length, 2);
  ac.currentTime = end;
  first.onended();
  await settle();
  assert(first.detached && first.gainNode.detached);
  const last = sources[2];
  assert.equal(last.buffer.revision, 3, 'only newest deferred render plays');
  assert.equal(h.rebuilt, 2);
  assert.equal(S.playSource, last);
  close(last.offset, first.offset + last.when - first.when);
  assert.deepEqual(h.errors, []);
  ac.currentTime = second.stops[0];
  second.onended();
  assert.equal(copies(), 3);
  assert.equal(S.fadingPlayback, null);
  last.onended();
  assert(!S.playing && !S.playSource && !S.playGain && last.detached);
  assert.equal(S.playStartOffsetSec, 0, 'natural end rewinds');
}

async function interruption(label, interrupt, pauseAtBuffer = false) {
  const h = await harness();
  const {S, c, sources} = h;
  h.render = deferred();
  if (pauseAtBuffer) h.buffer = deferred();
  const pending = h.edit();
  assert(S.playing && !sources[0].stops.length, label + ': old source continues');
  if (pauseAtBuffer) {
    h.render.resolve();
    await settle();
    assert.equal(h.rebuilt, 1);
    c.tick();
    assert(S.playing, 'cache invalidation during rebuild must not end playback');
  }
  interrupt(h);
  h.render.resolve();
  h.buffer?.resolve();
  await pending;
  await settle();
  const restarted = label === 'seek' || label === 'new playback';
  assert.equal(sources.length, restarted ? 2 : 1, label + ': no obsolete playback');
  assert.equal(S.playing, restarted, label + ': respects the user transport');
  if (restarted) {
    assert.equal(S.playSource, sources[1]);
    close(sources[1].offset, label === 'seek' ? 2 : 1.5);
    assert.equal(sources[1].buffer.revision, 1);
  } else close(S.playStartOffsetSec, 1.5);
  assert.deepEqual(h.errors, []);
}

async function edgeCases() {
  const a = await harness();
  await a.edit(); await a.edit();
  const lateEnd = a.sources[0].onended;
  a.c.stopPlayback();
  lateEnd();
  await settle();
  assert.equal(a.sources.length, 2, 'stop cancels deferred handoff');
  assert(a.sources.every(src => src.detached && src.gainNode.detached));
  assert(!a.S.playSource && !a.S.fadingPlayback);

  const b = await harness();
  b.ac.currentTime = b.S.playStartCtxTime + 2.999;
  await b.edit();
  assert.equal(b.sources.length, 1, 'do not restart at end of buffer');
  assert.equal(b.sources[0].stops.length, 0);

  const d = await harness();
  d.ac.failStart = true;
  await d.edit();
  assert.deepEqual(d.errors, ['start rejected']);
  assert(d.S.playing && d.S.playSource === d.sources[0] && !d.sources[0].stops.length);
  assert(d.sources[1].detached && d.sources[1].gainNode.detached);

  const e = await harness();
  e.render = deferred();
  const pending = e.edit();
  e.S.editRevision++;
  e.render.resolve();
  await pending;
  assert.equal(e.sources.length, 1, 'superseded render not swapped');
  e.rejectUnlock = true;
  e.c.seekTo(2);
  await settle();
  assert.deepEqual(e.errors, ['locked'], 'a seek handles an audio unlock rejection');
  assert.equal(e.S.playing, false);
}
async function autoPreviewScenario(label, interrupt, expectPreview) {
  const render = deferred();
  const buffer = deferred();
  const S = {
    audioSessionId: 1, editRevision: 1, audioRevision: 0, playing: false,
    origChannels: [new Float32Array(400)], editedChannels: [new Float32Array(400)],
    editedBuffer: {duration: 4}, sr: 100, pendingFullResynth: true,
    pendingResynthSet: new Set(), resynthBusy: false, resynthQueued: false,
    previewSegId: 12, autoPreviewEnabled: true, soloPreviewGeneration: 3,
    segments: [{id: 12, startTime: 1, endTime: 2}]
  };
  let rebuilt = false, previews = 0;
  const document = {hidden: false};
  const context = {
    S, document, getPlayheadTime: () => 0, doFullResynth: () => render.promise,
    doPartialResynth: async () => {},
    rebuildEditedBuffer: async () => { rebuilt = true; await buffer.promise; },
    playSegmentSolo: async () => { previews++; },
    clearTimeout() {}, toastMsg() {}, console
  };
  vm.createContext(context);
  vm.runInContext(extract('  async function runPendingResynth() {', '  function segmentToPlain(') +
    '\nthis.runPendingResynth = runPendingResynth;', context);
  const pending = context.runPendingResynth();
  render.resolve();
  for (let i = 0; i < 6 && !rebuilt; i++) await Promise.resolve();
  assert.equal(rebuilt, true, `${label}: preview buffer rebuild reached`);
  interrupt(S, document);
  buffer.resolve();
  await pending;
  assert.equal(previews, expectPreview ? 1 : 0, `${label}: preview must respect interruption`);
}
(async () => {
  await handoff();
  await interruption('stop', h => h.c.stopPlayback());
  await interruption('seek', h => h.c.seekTo(2));
  await interruption('hidden', h => { h.document.hidden = true; h.c.stopPlayback(); });
  await interruption('new session', h => { h.S.audioSessionId++; h.c.stopPlayback(); });
  await interruption('new playback', h => { h.c.stopPlayback(); h.c.startPlayback(); });
  await interruption('buffer rebuild interrupted', h => h.c.stopPlayback(), true);
  await edgeCases();
  await autoPreviewScenario('normal preview', () => {}, true);
  await autoPreviewScenario('hidden preview', (s, d) => { d.hidden = true; s.soloPreviewGeneration++; }, false);
  await autoPreviewScenario('superseded preview', s => { s.soloPreviewGeneration++; }, false);
  await autoPreviewScenario('replaced session preview', s => { s.audioSessionId++; }, false);
  console.log('resynth-playback-regression: PASS (12 ms handoff, rapid edits, stop, seek, hidden, session, new play, failed starts, async preview)');
})().catch(err => { console.error(err); process.exitCode = 1; });
