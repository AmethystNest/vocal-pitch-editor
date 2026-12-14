'use strict';
// Reproducible source-paired experiment. The 2026-10-03 scratchpad and
// its seeds were not committed. These are new test cases, not that replay.
// node tests/boundary-metrics.js [engine.js] [optional raw-f32 folder]
// Raw files for optional real vocals: one mono LE Float32 44.1 kHz .f32 per clip.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const PE = require(require.main === module && process.argv[2] ? path.resolve(process.argv[2]) : '../src/engine.js');
const sr = 44100;
const opts = { method: 'pyin', fmax: 1400, frameSize: 2048, hopSize: 512 };
const makeRng = state => () => ((state = (Math.imul(state, 1664525) + 1013904223) >>> 0) / 4294967296);
global.requestAnimationFrame = cb => setImmediate(() => cb(Date.now()));

// Same 20 s analysis switch, 2-sample box average and hop duration as the app.
// Keep render and comparison waveforms at their original sample rate.
function analyze(x,halfRate) {
  if (!halfRate) return PE.yinPitchTrack(x,sr,opts);
  const mono=new Float32Array(Math.ceil(x.length/2));
  for (let i=0; i<x.length; i+=2) mono[i/2]=(x[i]+(x[i+1] ?? x[i]))*.5;
  return PE.yinPitchTrack(mono,sr/2,{...opts,frameSize:1024,hopSize:256});
}

function makePhrase(seed) {
  const rand = makeRng(seed);
  const vowels = [[730,1090,2440], [530,1840,2480], [300,2240,2850], [500,880,2600]];
  const melody = [0,2,5,4,9,2,5,0], base = 150 + 120 * rand();
  const len = Math.round(.36 * sr), n = melody.length * len;
  const source = new Float32Array(n);
  let phase = 0, prev = 0, shimmer = 1, jitter = 1;
  const state = [0,1,2].map(() => [0,0]);
  const gaps = [];
  for (let k=0; k<melody.length; k++) {
    const vowel = vowels[Math.floor(rand()*vowels.length)];
    const breath = .005 + .055 * rand(), glide = .035 + .045 * rand();
    const gap = k && rand() < .45 ? .018 + .050 * rand() : 0;
    if (gap) gaps.push([k*.36, k*.36+gap]);
    const filters = vowel.map((f,j) => {
      const r = Math.exp(-Math.PI*[85,100,130][j]/sr);
      return [2*r*Math.cos(2*Math.PI*f/sr), r*r, [1,.5,.23][j]];
    });
    for (let j=0; j<len; j++) {
      const i = k*len+j, t = j/sr;
      const from = melody[Math.max(0,k-1)], w = Math.min(1,t/glide);
      const st = from+(melody[k]-from)*w + .2*Math.sin(2*Math.PI*5.4*i/sr);
      phase += base * 2**(st/12) * jitter/sr;
      if (phase >= 1) {
        phase -= 1;
        jitter = 1 + .012*(rand()-.5);
        shimmer = 1 + .08*(rand()-.5);
      }
      const pulse = phase < .4 ? .5-.5*Math.cos(Math.PI*phase/.4)
        : phase < .55 ? Math.cos(Math.PI/2*(phase-.4)/.15) : 0;
      const x = shimmer * pulse + breath*(rand()-.5);
      let y=0;
      for (let h=0; h<3; h++) {
        const [a,b,g] = filters[h], s = state[h];
        const r = (x-prev) + a*s[0] - b*s[1];
        s[1]=s[0]; s[0]=r;
        y += r*g;
      }
      prev=x;
      const noise = gap ? Math.max(0,Math.min(1,t/.003,(gap-t)/.003)) : 0;
      source[i]=((1-noise)*y+noise*(rand()-.5)*1.3) * Math.min(1,i/(sr*.02),(n-i)/(sr*.02));
    }
  }
  let peak=0;
  for (const v of source) peak=Math.max(peak,Math.abs(v));
  for (let i=0; i<n; i++) source[i]*=.65/peak;
  return {source, gaps};
}

// Best normalized correlation between consecutive cycles, split at center.
// Same ±25% lag search about INPUT F0 in both waveforms; covers ±3 st.
// No output-dependent voicing filter: include even noisy/silent boundaries.
function continuity(x,center,f0) {
  const period=sr/f0;
  const end=Math.min(x.length-center,center,Math.ceil(1.25*period));
  let best=0;
  for (let p=Math.max(8,Math.floor(.75*period)); p<=end; p++) {
    let xx=0,yy=0,xy=0;
    for (let i=center;i<center+p;i++) {
      const a=x[i],b=x[i-p];
      xx+=a*a; yy+=b*b; xy+=a*b;
    }
    best=Math.max(best, xy/(Math.sqrt(xx*yy)+1e-15));
  }
  return best;
}
function quantile(x,p) {
  if (!x.length) return null;
  return [...x].sort((a,b)=>a-b)[Math.floor((x.length-1)*p)];
}
function mean(x) { return x.reduce((a,b)=>a+b,0)/x.length; }
function summary(pts) {
  const dry = pts.map(a=>a.dry), wet = pts.map(a=>a.wet), delta=pts.map(a=>a.wet-a.dry);
  const quality = x => ({ mean:mean(x), p5:quantile(x,.05), nBelow07:x.filter(v=>v < .7).length });
  return {points:pts.length, dry:quality(dry), wet:quality(wet), pairedMean:mean(delta),
    lossOver02:delta.filter(v=>v<-.2).length, lossOver04:delta.filter(v=>v<-.4).length,
    addedBelow07:pts.filter(v=>v.dry>=.7 && v.wet<.7).length};
}
async function main() {
  const dir=process.argv[3];
  const ids=dir ? fs.readdirSync(dir).filter(f=>f.endsWith('.f32')).sort() :
    Array.from({length:Number(process.env.PHRASES||8)},(_,i)=>0x7cc041 + 104729*i);
  const pts=[],centErrors=[],levels=[],chunks=[],gaps=[],interior=[],durations=[],timing=[];
  let edges=0,misses=0,edited=0,over=0,maxDelta=0,halfRateClips=0;
  const rows=[];
  assert.ok(ids.length,'no mono float32 input files');
  const dump=process.env.BOUNDARY_DUMP;
  if (dump) fs.mkdirSync(dump,{recursive:true});
  for (const [index,id] of ids.entries()) {
    function read() {
      const b=fs.readFileSync(path.join(dir,id));
      assert.equal(b.length%4,0,'expected raw Float32 mono');
      return new Float32Array(b.buffer,b.byteOffset,b.length/4);
    }
    const {source,gaps:noise}=dir ? {source:read(),gaps:[]} : makePhrase(id);
    durations.push(source.length / sr);
    const halfRate=source.length>=sr*20 && !process.env.FULL_RATE;
    if (halfRate) halfRateClips++;
    const track=analyze(source,halfRate);
    const rng=makeRng(9571+index*374761393);
    const edits=PE.segmentNotes(track).map(s=>({...s,shiftSemitones:(rng()<.5?-1:1)*(.3+2.7*rng())}));
    assert.ok(edits.length>0, 'no notes in '+id);
    edited+=edits.length;
    const start=performance.now();
    const [wet]=PE.resynthesize([source],sr,track,edits);
    timing.push(performance.now()-start);
    assert.equal(wet.length,source.length);
    const [chunk]=await PE.resynthesizeChunked([source],sr,track,edits,{blockFrames:4096});
    let drift=0;
    for(let i=0; i<wet.length; i++) {
      drift=Math.max(drift,Math.abs(wet[i]-chunk[i]));
      if (Math.abs(wet[i])>=1) over++;
    }
    assert.ok(Number.isFinite(drift),'nonfinite PCM in '+id);
    chunks.push(drift);
    for(const [a,b] of noise) {
      let delta=0;
      for(let i=Math.ceil((a+.006)*sr);i<(b-.006)*sr;i++) delta=Math.max(delta,Math.abs(wet[i]-source[i]));
      gaps.push(delta);
      maxDelta=Math.max(maxDelta,delta);
    }
    const measured=analyze(wet,halfRate);
    for (const s of edits) {
      for(let fi=s.startFrame; fi<s.endFrame; fi++) {
        const t=track.times[fi];
        if(t-s.startTime<.08||s.endTime-t<.08||!track.voiced[fi]||track.clarity[fi]<.90) continue;
        if(!measured.voiced[fi]) misses++;
        const err=measured.voiced[fi] ? Math.abs(1200*Math.log2(measured.f0s[fi]/track.f0s[fi])-100*s.shiftSemitones) : 1200;
        centErrors.push(err);
        interior.push(measured.clarity[fi]-track.clarity[fi]);
      }
    }
    // One window for touching notes; both edges for a separated pair.
    const anchors=new Set();
    for(let i=1; i<edits.length; i++) {
      anchors.add(edits[i-1].endTime); anchors.add(edits[i].startTime);
    }
    edges+=anchors.size;
    const lookupF0=t=>{
      const mid=Math.max(0,Math.min(track.times.length-1, Math.round((t-track.times[0])*sr/opts.hopSize)));
      for(let d=0;d<track.times.length;d++) {
        if(track.voiced[mid-d]) return track.f0s[mid-d];
        if(track.voiced[mid+d]) return track.f0s[mid+d];
      }
      throw Error('no voiced anchor');
    };
    for(const b of anchors) for(let q=-16;q<=16;q++) {
      const t=b+q*.0025, i=Math.round(t*sr);
      if(i<.02*sr||i>wet.length-.02*sr) continue;
      const f=lookupF0(t);
      const dry=continuity(source,i,f), out=continuity(wet,i,f);
      let xx=0,yy=0;
      for(let j=i-220;j<i+221;j++) {xx+=source[j]**2; yy+=wet[j]**2;}
      const level=10*Math.log10((yy+1e-15)/(xx+1e-15));
      if(xx>.002**2 * 441) levels.push(level);
      pts.push({id,b,t,f,dry,wet:out,level});
    }
    rows.push({id,notes:edits.length,drift});
    if(dump) fs.writeFileSync(path.join(dump,id+'.raw'),new Uint8Array(wet.buffer));
  }
  if(dump) fs.writeFileSync(path.join(dump,'points.json'),JSON.stringify({pts,rows}));
  const result={clips:ids.length,halfRateClips,sec:durations.reduce((a,b)=>a+b,0),edited,edges,...summary(pts),
    stableFrames:centErrors.length, pitchAbsCentsMedian:quantile(centErrors,.5),pitchAbsCentsP90:quantile(centErrors,.9), pitchMisses:misses,
    meanClarityDelta:mean(interior), edgeLevelP05dB:quantile(levels,.05), edgeLoss6dB:levels.filter(v=>v<-6).length,
    chunkMaxAbs:Math.max(...chunks), floatSamplesGE1:over,noiseGaps:gaps.length,noiseMaxAbsDelta:maxDelta,
    renderMs:timing.reduce((a,b)=>a+b,0)};
  console.log(JSON.stringify(result,(_,v)=>typeof v==='number'?Number(v.toPrecision(7)):v,2));
}
module.exports = {continuity, quantile};
if (require.main === module) main().catch(err=>{console.error(err);process.exitCode=1;});
