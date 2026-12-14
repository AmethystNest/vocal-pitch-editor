"""Live editing and a deterministic PCM handoff probe on Web Audio.

Run: python tests/playback-swap-e2e.py; set BROWSER=webkit for WebKit.
Optional alternate Playwright browser paths: CHROMIUM_PATH, WEBKIT_PATH.
This uses synthetic tones, browser-native Web Audio, and an emulated mobile
viewport. It does not verify speakers, physical phones, or OS suspension.
"""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright
from browser_e2e import ROOT, serve, tone


def offline_probe(page, app, rate, changed, rapid=False):
    """Keep the actual scheduling code; isolate it from decoding and DSP."""
    def extract(first, after):
        start = app.index(first)
        return app[start:app.index(after, start)]

    js = (extract("  async function runPendingResynth() {", "  function segmentToPlain(") +
          extract("  function getPlayheadTime() {", "  function hitTestSegment(") +
          extract("  function seekTo(t) {", "  $('playBtn').addEventListener('click'"))
    return page.evaluate("""async ([rate,changed,rapid]) => {
        const n = Math.floor(rate * 0.25);
        const ac = new OfflineAudioContext(1, n, rate);
        const tone = f => Float32Array.from({length:n}, (_, i) =>
            0.4 * Math.sin(2*Math.PI*f*i/rate + 0.21));
        // Constant levels make a forcibly interrupted fade directly measurable.
        // This is a scheduler stress test, not a typical vocal waveform or edit rate.
        const level = value => new Float32Array(n).fill(value);
        const a = rapid ? level(0.4) : tone(223);
        const b = rapid ? level(-0.4) : tone(changed ? 281 : 223);
        function buffer(v) {
            const buf = ac.createBuffer(1, n, rate);
            buf.copyToChannel(v, 0);
            return buf;
        }
        const S = {audioCtx:ac, origChannels:[a], editedBuffer:buffer(a),
            playStartOffsetSec:0, pendingResynthSet:new Set(), editRevision:0,
            audioRevision:0, audioSessionId:1};
        const $ = () => ({}), requestAnimationFrame = () => {}, stopReference = () => {};
        const doFullResynth = async () => {}, rebuildEditedBuffer = async () => {
            S.editedBuffer = buffer(rapid && S.editRevision === 2 ? level(0.2) : b);
        };
        // Inject an asynchronous second unlock lasting about 30 ms. A live
        // swap must never take this path. No real OS delay is being claimed.
        let unlocks = 0, release = () => {};
        async function unlockAudio() {
            if (++unlocks > 1) await new Promise(resolve => { release = resolve; });
        }
        function toastMsg(msg) { throw Error(msg); }
        """ + js + """
        await startPlayback();
        const first = S.playStartCtxTime, before = ac.suspend(0.08);
        const during = rapid ? ac.suspend(0.085) : null;
        const after = ac.suspend(rapid ? 0.13 : 0.11);
        const result = ac.startRendering();
        await before;
        const t = ac.currentTime;
        S.pendingFullResynth = true;
        S.editRevision++;
        await runPendingResynth();
        await ac.resume();
        if (rapid) {
            await during;
            const intervalMs = (ac.currentTime-t)*1000;
            S.pendingFullResynth = true;
            S.editRevision++;
            await runPendingResynth();
            await ac.resume();
            await after;
            // The audio clock is frozen. Let the outgoing ended event dispatch
            // and authorize the newest deferred refresh before continuing.
            for (let i = 0; !S.editedBuffer && i < 50; i++) await new Promise(r => setTimeout(r, 1));
            await ac.resume();
            const y = (await result).getChannelData(0);
            let maxStep = 0;
            for (let i = Math.floor(0.05*rate); i < Math.floor(0.2*rate); i++) {
                maxStep = Math.max(maxStep, Math.abs(y[i]-y[i-1]));
            }
            return {rate, intervalMs, maxStep, finalLevel:y[Math.round(0.199*rate)]};
        }
        await after;
        const delayMs = (ac.currentTime-t)*1000;
        release();
        await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
        await ac.resume();
        const y = (await result).getChannelData(0);
        const start = Math.round(first*rate), swap = Math.round(t*rate) + Math.ceil(0.008*rate);
        let maxErr = 0, zeros = 0, longest = 0;
        for (let i = start; i < y.length; i++) {
            const w = Math.min(1, Math.max(0, (i-swap)/(0.012*rate)));
            const expected = (1-w)*a[i-start] + w*b[i-start];
            maxErr = Math.max(maxErr, Math.abs(expected-y[i]));
            zeros = y[i] === 0 ? zeros+1 : 0;
            longest = Math.max(longest, zeros);
        }
        return {rate, changed, unlocks, delayMs, longest, maxErr};
    }""", [rate, changed, rapid])


# Observe actual app-created sources without exposing private app state.
TRACE = """(() => {
    const records = window.__plays = [], seen = new WeakMap();
    const proto = AudioBufferSourceNode.prototype, {start, stop, disconnect} = proto;
    proto.disconnect = function(...args) {
        const result = disconnect.apply(this, args);
        if (seen.has(this)) seen.get(this).detached = true;
        return result;
    };
    proto.start = function(when=0, offset=0, ...rest) {
        const r = {when, offset, rate:this.context.sampleRate, ended:false};
        this.addEventListener('ended', () => {r.ended = true;});
        start.call(this, when, offset, ...rest);
        records.push(r); seen.set(this,r);
    };
    proto.stop = function(when=0) {
        if (seen.has(this)) seen.get(this).stop = when;
        return stop.call(this, when);
    };
})()"""


def run_ui(browser, url, wav, android):
    ua = ('Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 Chrome/133 Mobile Safari/537.36'
          if android else 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1')
    page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True,
                            has_touch=True, user_agent=ua)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.add_init_script(TRACE)
    page.goto(url)
    page.locator("#fileInput").set_input_files(str(wav))
    page.wait_for_function("!document.querySelector('#exportBtn').disabled", timeout=45000)
    roll, play = page.locator("#rollCanvas"), page.locator("#playBtn")
    roll.press("ArrowRight")
    play.tap()
    page.wait_for_function("window.__plays.length === 1")
    for index, key in enumerate(("ArrowUp", "ArrowDown"), 1):
        roll.press(key)
        page.wait_for_function("i => window.__plays.length === i+1 && window.__plays[i-1].ended",
                               arg=index, timeout=10000)
        assert "停止" in play.text_content()
    records = page.evaluate("window.__plays")
    for prev, cur in zip(records, records[1:]):
        assert abs(prev["stop"] - cur["when"] - 0.012) < 1e-6, records
        assert abs(cur["offset"] - cur["when"] + records[0]["when"]) * cur["rate"] < 1, records
    play.tap()
    # Both outgoing sources delivered 'ended' above. WebKit may not fire
    # it on manual stop + immediate disconnect: check both calls directly.
    page.wait_for_function("window.__plays.length === 3 && window.__plays.every(r => r.detached)"
                           " && window.__plays[2].stop === 0", timeout=5000)
    assert "再生" in play.text_content()
    assert not errors, errors
    print("Android-UA" if android else "iPhone-UA", page.evaluate("window.__plays"))
    page.close()


def main():
    app = (ROOT / "src/app.js").read_text(encoding="utf-8")
    with TemporaryDirectory() as tmp, serve() as url, sync_playwright() as pw:
        if os.getenv("BROWSER") == "webkit":
            browser = pw.webkit.launch(executable_path=os.getenv("WEBKIT_PATH"), headless=True)
        else:
            browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"), headless=True)
        page = browser.new_page()
        for rate in (44100, 48000):
            for changed in (False, True):
                result = offline_probe(page, app, rate, changed)
                print("OfflineAudioContext", result)
                assert result["unlocks"] == 1 and result["longest"] == 0, result
                assert result["maxErr"] < 0.003, result
            rapid = offline_probe(page, app, rate, changed=True, rapid=True)
            print("Rapid handoff", rapid)
            assert rapid["maxStep"] < 0.002 and abs(rapid["finalLevel"] - 0.2) < 1e-5, rapid
        page.close()
        wav = Path(tmp) / "tone.wav"
        tone(wav, seconds=8)
        for android in (False, True):
            run_ui(browser, url, wav, android)
        print("playback-swap-e2e: PASS", browser.version)
        browser.close()


if __name__ == "__main__":
    main()
