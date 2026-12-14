"""Real browser smoke test: file upload -> analysis -> WAV export.
Set BROWSER=webkit for Safari-engine coverage, BROWSER=mobile for an iPhone-sized
touch run, BROWSER=mobile-se for a compact iPhone viewport, BROWSER=mobile-mini
for a 320px-wide mobile viewport, BROWSER=mobile-long
to exercise long-file memory handling, or BROWSER=pwa-offline to verify offline use.
BROWSER=mobile-share-fallback, BROWSER=mobile-share-cancel and BROWSER=mobile-share-success simulate iOS share-sheet outcomes.
BROWSER=mobile-mp3, BROWSER=mobile-m4a and BROWSER=mobile-aac cover compressed audio; these modes require FFmpeg.
BROWSER=mobile-android exercises Android UA paths in Chromium; no mode proves physical iOS or Android behavior.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import tempfile
import uuid
import math, struct, wave, os
import shutil, subprocess
import ssl
import mimetypes
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from threading import Thread
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

ROOT=Path(__file__).resolve().parents[1]
@contextmanager
def serve(https=False,sw_fixture=None):
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self,*args,**kwargs):super().__init__(*args,directory=str(ROOT),**kwargs)
        def log_message(self,*args):pass
        def do_GET(self):
            body=sw_fixture.get(self.path) if sw_fixture else None
            if body:
                # Only this temporary HTTPS server changes, never the working tree.
                self.send_response(200)
                self.send_header('Content-Type','text/javascript' if self.path=='/sw.js' else 'text/html')
                self.send_header('Cache-Control','no-store')
                self.send_header('Content-Length',str(len(body)))
                self.end_headers();self.wfile.write(body)
                return
            super().do_GET()
        def guess_type(self,path):
            if path.endswith(('.js','.mjs')): return 'text/javascript'
            return mimetypes.guess_type(path)[0] or 'application/octet-stream'
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    if https:
        # Chromium accepts this test-only TLS endpoint; no certificate is
        # installed in or trusted by the host operating system.
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
        key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        subject=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,'localhost')])
        cert=(x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(datetime.now(timezone.utc)-timedelta(minutes=1))
            .not_valid_after(datetime.now(timezone.utc)+timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName('localhost')]),critical=False)
            .sign(key,hashes.SHA256()))
        cert_path=Path(tempfile.gettempdir())/f'pitch-e2e-{uuid.uuid4().hex}-cert.pem'
        key_path=Path(tempfile.gettempdir())/f'pitch-e2e-{uuid.uuid4().hex}-key.pem'
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.TraditionalOpenSSL,serialization.NoEncryption()))
        tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert_path,key_path)
        server.socket=tls.wrap_socket(server.socket,server_side=True)
    thread=Thread(target=server.serve_forever,daemon=True);thread.start()
    try:yield f'{"https" if https else "http"}://localhost:{server.server_port}/'
    finally:
        server.shutdown();server.server_close()
        if https:
            cert_path.unlink(missing_ok=True);key_path.unlink(missing_ok=True)

def tone(path,rate=24000,seconds=1.4,hz=220):
    with wave.open(str(path),'wb') as f:
        f.setnchannels(1);f.setsampwidth(2);f.setframerate(rate)
        samples=(int(0.25*32767*math.sin(2*math.pi*hz*i/rate)) for i in range(int(rate*seconds)))
        f.writeframes(b''.join(struct.pack('<h',s) for s in samples))

def make_m4a_header(path,duration_sec,moov_at_end=False,padding_bytes=0):
    def atom(name,payload):return struct.pack('>I4s',len(payload)+8,name)+payload
    movie_header=bytearray(100)
    struct.pack_into('>I',movie_header,12,1000)  # mvhd timescale
    struct.pack_into('>I',movie_header,16,duration_sec*1000)
    ftyp=atom(b'ftyp',b'M4A \x00\x00\x00\x00isom')
    moov=atom(b'moov',atom(b'mvhd',movie_header))
    if padding_bytes:
        mdat_header=struct.pack('>I4s',padding_bytes+8,b'mdat')
        prefix=ftyp+mdat_header if moov_at_end else ftyp+moov+mdat_header
        with path.open('wb') as output:
            output.write(prefix)
            output.seek(padding_bytes-1,1);output.write(b'\x00')
            if moov_at_end:output.write(moov)
        return
    mdat=atom(b'mdat',bytes(64*1024))
    path.write_bytes(ftyp+(mdat+moov if moov_at_end else moov))

def make_long_compressed_fixtures(folder):
    long_m4a=folder/'long-header.m4a';make_m4a_header(long_m4a,600)
    long_m4a_tail=folder/'long-header-tail.m4a';make_m4a_header(long_m4a_tail,600,moov_at_end=True)
    # A 167-second file is just below the decoded-only cap on common 44.1/48k
    # contexts; the 48 MiB compressed input buffer pushes the real peak over it.
    compressed_peak=folder/'compressed-buffer-peak.m4a';make_m4a_header(compressed_peak,167,padding_bytes=48*1024*1024)
    # MPEG-1 Layer III, 44.1 kHz stereo, with a Xing frame count for ten minutes.
    mp3=bytearray(834);mp3[:4]=bytes((0xff,0xfb,0x90,0x64));mp3[36:40]=b'Xing'
    struct.pack_into('>II',mp3,40,1,23_000)
    mp3[417:421]=bytes((0xff,0xfb,0x90,0x64))
    long_mp3=folder/'long-header.mp3';long_mp3.write_bytes(mp3)
    high_frame=bytes((0xff,0xfb,0xe0,0x64))+bytes(1040)  # 320 kbit/s, 44.1 kHz
    low_frame=bytes((0xff,0xfb,0x10,0x64))+bytes(100)    # 32 kbit/s, 44.1 kHz
    long_mp3_vbr=folder/'long-header-no-xing-vbr.mp3';long_mp3_vbr.write_bytes(high_frame*1100+low_frame*11_000)
    # ADTS AAC: 100-byte stereo frames at 44.1 kHz; ten thousand frames exceed
    # the iPhone working-set estimate while remaining a small test fixture.
    frame=bytearray(100);frame[:7]=bytes((0xff,0xf1,0x50,0x80,0x0c,0x9f,0xfc))
    long_aac=folder/'long-header.aac';long_aac.write_bytes(frame*10_000)
    return long_m4a,long_m4a_tail,compressed_peak,long_mp3,long_mp3_vbr,long_aac

def tone_sequence(path,rate=24000,seconds=1.8,frequencies=(220,247,262)):
    frames=int(rate*seconds);segment_frames=frames//len(frequencies);phase=0.0
    samples=[]
    for i in range(frames):
        hz=frequencies[min(len(frequencies)-1,i//segment_frames)]
        samples.append(struct.pack('<h',round(0.25*32767*math.sin(phase))))
        phase=(phase+2*math.pi*hz/rate)%(2*math.pi)
    with wave.open(str(path),'wb') as f:
        f.setnchannels(1);f.setsampwidth(2);f.setframerate(rate);f.writeframes(b''.join(samples))

def prepare_mobile_download(page):
    page.locator('#exportBtn').tap()
    page.wait_for_function("document.querySelector('#exportBtn').dataset.exportAction === 'download'",timeout=45000)

def main():
    browser_name=os.environ.get('BROWSER','chromium').lower()
    sw_fixture={}
    with TemporaryDirectory() as temp,serve(https=browser_name=='pwa-offline',sw_fixture=sw_fixture) as url,sync_playwright() as pw:
        mobile_modes=('mobile','mobile-android','mobile-se','mobile-mini','mobile-long','mobile-cycle','mobile-share-fallback','mobile-share-cancel','mobile-share-success','mobile-mp3','mobile-m4a','mobile-aac','webkit')
        mobile_share_modes=('mobile-share-fallback','mobile-share-cancel','mobile-share-success')
        expected_seconds=75.2 if browser_name=='mobile-long' else 1.4
        wav=Path(temp)/'tone.wav';tone(wav,seconds=expected_seconds)
        oversized_wav=Path(temp)/'oversized.wav'
        header=bytearray(44)
        struct.pack_into('<4sI4s4sIHHIIHH4sI',header,0,
            b'RIFF',57_600_036,b'WAVE',b'fmt ',16,1,2,48_000,192_000,4,16,b'data',57_600_000)
        oversized_wav.write_bytes(header)
        extensible_wav=Path(temp)/'oversized-extensible.wav'
        extensible_header=bytearray(68)
        struct.pack_into('<4sI4s4sIHHIIHHHHI',extensible_header,0,
            b'RIFF',57_600_060,b'WAVE',b'fmt ',40,0xfffe,2,48_000,192_000,4,16,22,16,3)
        struct.pack_into('<IHH8B',extensible_header,44,1,0,16,128,0,0,170,0,56,155,113)
        struct.pack_into('<4sI',extensible_header,60,b'data',57_600_000)
        extensible_wav.write_bytes(extensible_header)
        unknown_wav=Path(temp)/'unknown-subformat.wav'
        unknown_header=bytearray(44)
        struct.pack_into('<4sI4s4sIHHIIHH4sI',unknown_header,0,
            b'RIFF',52,b'WAVE',b'fmt ',16,6,1,48_000,48_000,1,8,b'data',16)
        unknown_wav.write_bytes(unknown_header)
        combined_oversized_wav=Path(temp)/'combined-oversized.wav'
        ref_bytes=196*48_000*4
        ref_header=bytearray(44)
        struct.pack_into('<4sI4s4sIHHIIHH4sI',ref_header,0,
            b'RIFF',36+ref_bytes,b'WAVE',b'fmt ',16,1,2,48_000,192_000,4,16,b'data',ref_bytes)
        combined_oversized_wav.write_bytes(ref_header)
        long_compressed=make_long_compressed_fixtures(Path(temp))
        audio_file=wav
        if browser_name in ('mobile-mp3','mobile-m4a','mobile-aac'):
            ffmpeg=os.environ.get('FFMPEG_PATH') or shutil.which('ffmpeg')
            if not ffmpeg:
                raise RuntimeError('MP3/M4A/AAC browser coverage requires FFmpeg (set FFMPEG_PATH or add ffmpeg to PATH)')
            audio_file=Path(temp)/('tone.mp3' if browser_name=='mobile-mp3' else 'tone.m4a' if browser_name=='mobile-m4a' else 'tone.aac')
            encode_args=[ffmpeg,'-y','-hide_banner','-loglevel','error','-i',str(wav),'-vn']
            if browser_name=='mobile-mp3':
                encode_args += ['-c:a','libmp3lame','-b:a','128k']
            elif browser_name=='mobile-m4a':
                encode_args += ['-c:a','aac','-b:a','128k','-movflags','+faststart']
            else:
                encode_args += ['-c:a','aac','-b:a','128k','-f','adts']
            encode_args.append(str(audio_file))
            encoded=subprocess.run(encode_args,capture_output=True,text=True)
            assert encoded.returncode==0 and audio_file.is_file(), f'could not create {audio_file.suffix} fixture: {encoded.stderr}'
        if browser_name=='webkit':
            browser=pw.webkit.launch(headless=True, executable_path=os.environ.get('WEBKIT_PATH'))
        else:
            chromium_path=os.environ.get('CHROMIUM_PATH')
            launch_args=dict(headless=True,args=['--no-sandbox','--disable-dev-shm-usage','--autoplay-policy=no-user-gesture-required'])
            if browser_name=='mobile-android':
                launch_args['args'][-1]='--autoplay-policy=user-gesture-required'
            if browser_name=='pwa-offline':
                launch_args['args'].append('--ignore-certificate-errors')
            if chromium_path:
                launch_args['executable_path']=chromium_path
            browser=pw.chromium.launch(**launch_args)
        context_args=dict(accept_downloads=True,ignore_https_errors=browser_name=='pwa-offline')
        if browser_name=='webkit':
            # Playwright's Windows WebKit shell is not iOS Safari, but still
            # gives useful responsive-layout and API-availability coverage.
            context_args.update(
                viewport={'width':390,'height':844},
                device_scale_factor=3,
                is_mobile=True,
                has_touch=True,
                user_agent=(
                    'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) '
                    'AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 '
                    'Mobile/15E148 Safari/604.1'
                ),
            )
        elif browser_name in mobile_modes:
            # Chromium supplies working Web Audio on this host while the iPhone
            # user agent exercises the app's iOS memory-first code paths.
            context_args.update(
                viewport=({'width':375,'height':667} if browser_name=='mobile-se' else
                          {'width':320,'height':568} if browser_name=='mobile-mini' else
                          {'width':390,'height':844}),
                device_scale_factor=2 if browser_name in ('mobile-se','mobile-mini') else 3,
                is_mobile=True,
                has_touch=True,
                user_agent=(
                    'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) '
                    'AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 '
                    'Mobile/15E148 Safari/604.1'
                ),
            )
        if browser_name=='mobile-android':
            context_args['user_agent']=('Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 '
                '(KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36')
        context=browser.new_context(**context_args)
        page=context.new_page()
        if browser_name=='webkit':
            # Keep this E2E deterministic: WebKit's native share sheet is an
            # OS surface, so exercise its fresh-gesture download fallback.
            page.add_init_script("Object.defineProperty(navigator,'share',{value:undefined,configurable:true}); Object.defineProperty(navigator,'canShare',{value:undefined,configurable:true});")
        if browser_name in mobile_modes:
            page.add_init_script("""(() => {
                const Native = window.AudioContext || window.webkitAudioContext;
                if (!Native) return;
                window.__testDecodeAudioCalls = 0;
                window.__testDecodeAudioSettled = 0;
                const nativeDecode = Native.prototype.decodeAudioData;
                Native.prototype.decodeAudioData = function(...args) {
                    window.__testDecodeAudioCalls++;
                    const result = nativeDecode.apply(this,args);
                    if (result && typeof result.then === 'function') {
                        result.then(() => window.__testDecodeAudioSettled++, () => window.__testDecodeAudioSettled++);
                    }
                    return result;
                };
                window.__testDocumentHidden = false;
                Object.defineProperty(document, 'hidden', {
                    configurable:true,
                    get:() => window.__testDocumentHidden
                });
                window.__testAudioContexts = [];
                const Tracked = function(...args) {
                    const context = new Native(...args);
                    window.__testAudioContexts.push(context);
                    return context;
                };
                Tracked.prototype = Native.prototype;
                window.AudioContext = Tracked;
            })();""")
        if browser_name in mobile_modes and browser_name not in mobile_share_modes:
            page.add_init_script("Object.defineProperty(navigator, 'share', {configurable:true, value:undefined}); Object.defineProperty(navigator, 'canShare', {configurable:true, value:undefined});")
        if browser_name in mobile_share_modes:
            share_error='NotAllowedError' if browser_name=='mobile-share-fallback' else 'AbortError' if browser_name=='mobile-share-cancel' else None
            page.add_init_script(f"""(() => {{
                window.__testShareEnabled = false;
                window.__testShareCalls = 0;
                window.__testSharedFiles = [];
                Object.defineProperty(navigator, 'canShare', {{ configurable:true, value:() => window.__testShareEnabled }});
                Object.defineProperty(navigator, 'share', {{ configurable:true, value:async (data) => {{
                    window.__testShareCalls++;
                    window.__testSharedFiles = (data.files || []).map(file => file.name);
                    if ('{share_error}' !== 'None') throw new DOMException('simulated share result', '{share_error}');
                }} }});
            }})();""")
        errors=[]
        console_errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.on('console',lambda m: console_errors.append(m.text) if m.type=='error' else None)
        page.goto(url,wait_until='load',timeout=30000)
        pwa_state=page.evaluate("""async () => {
            const viewport=document.querySelector('meta[name="viewport"]')?.content || '';
            const manifestUrl=document.querySelector('link[rel="manifest"]')?.href;
            const manifestResponse=manifestUrl && await fetch(manifestUrl);
            const manifest=manifestResponse?.ok ? await manifestResponse.json() : null;
            const icons=manifest ? await Promise.all(manifest.icons.map(async icon => ({
                src:icon.src,sizes:icon.sizes,ok:(await fetch(new URL(icon.src,manifestUrl))).ok
            }))) : [];
            const appleIcon=document.querySelector('link[rel="apple-touch-icon"]')?.href;
            return {viewport,themeColor:document.querySelector('meta[name="theme-color"]')?.content,manifestOk:!!manifest,manifest,icons,appleIconOk:appleIcon ? (await fetch(appleIcon)).ok : false};
        }""")
        assert 'user-scalable=no' not in pwa_state['viewport'] and 'maximum-scale=1' not in pwa_state['viewport'], f'page zoom is restricted on mobile: {pwa_state["viewport"]}'
        assert pwa_state['manifestOk'], f'PWA manifest is missing or invalid: {pwa_state}'
        assert pwa_state['manifest'].get('display')=='standalone' and pwa_state['manifest'].get('start_url')=='./' and pwa_state['manifest'].get('scope')=='./', f'PWA install settings are incorrect: {pwa_state["manifest"]}'
        assert pwa_state['manifest'].get('name')=='ボーカルピッチエディタ' and pwa_state['manifest'].get('background_color')==pwa_state['themeColor']==pwa_state['manifest'].get('theme_color'), f'PWA launch appearance is inconsistent: {pwa_state}'
        assert len(pwa_state['icons'])>=2 and all(icon['ok'] for icon in pwa_state['icons']), f'PWA icons are missing: {pwa_state["icons"]}'
        assert pwa_state['appleIconOk'], 'iOS home-screen icon is missing'
        if browser_name=='webkit':
            webkit_state=page.evaluate("""() => ({
                title:document.title,
                viewport:[innerWidth,innerHeight],
                pageWidth:document.documentElement.scrollWidth,
                audioConstructor:!!(window.AudioContext||window.webkitAudioContext),
                uploadVisible:getComputedStyle(document.querySelector('#emptyUploadCard')).display!=='none'
            })""")
            webkit_state['hasAudioContext']=bool(webkit_state.pop('audioConstructor'))
            assert webkit_state['title']=='ボーカルピッチエディタ', f'WebKit app shell failed: {webkit_state}'
            assert webkit_state['viewport']==[390,844], f'WebKit mobile viewport mismatch: {webkit_state}'
            assert webkit_state['pageWidth']<=webkit_state['viewport'][0], f'WebKit horizontal overflow: {webkit_state}'
            assert webkit_state['uploadVisible'], f'WebKit upload surface missing: {webkit_state}'
            if not webkit_state['hasAudioContext']:
                assert not errors, f'WebKit shell JS errors: {errors}'
                print(f'browser-e2e: PARTIAL PASS (webkit mobile shell; Web Audio unavailable in this host: {webkit_state})')
                browser.close()
                return
        if browser_name=='pwa-offline':
            page.wait_for_function("navigator.serviceWorker?.controller !== null",timeout=15000)
            page.evaluate("navigator.serviceWorker.ready")
            page.wait_for_function("document.querySelector('#appVersion').textContent.includes('バージョン')",timeout=10000)
            original=page.evaluate("async () => (await caches.keys()).filter(k=>k.startsWith('vocal-pitch-editor-'))")
            assert len(original)==1 and page.locator('#updateBanner').is_hidden(), 'first install must not show an update notice'
            # Simulate an interrupted deployment: new HTML reaches the server
            # while the active worker still owns the old JS. Do not mix them.
            sw_fixture['/']=(ROOT/'index.html').read_bytes().replace(b'<html ',b'<html data-release="next" ',1)
            page.reload(wait_until='load')
            assert not page.locator('html').get_attribute('data-release'), 'mixed new HTML with the installed JS'
            sw_fixture['/index.html']=sw_fixture['/']
            updated=original[0]+'-test'
            sw_fixture['/sw.js']=(ROOT/'sw.js').read_text(encoding='utf-8').replace(original[0],updated,1).encode()
            page.evaluate("async () => { const reg=await navigator.serviceWorker.ready; await reg.update(); }")
            page.wait_for_function("!document.querySelector('#updateBanner').hidden && navigator.serviceWorker.controller?.state==='activated'",timeout=15000)
            active=page.evaluate("async () => (await caches.keys()).filter(k=>k.startsWith('vocal-pitch-editor-'))")
            assert active==[updated], f'new cache did not replace the old shell: {active}'
            page.locator('#updateLaterBtn').click()
            context.set_offline(True)
            page.reload(wait_until='load',timeout=15000)
            page.wait_for_selector('#fileInput',state='attached',timeout=5000)
            assert page.locator('#emptyUpload').is_visible(), 'cached app shell did not render offline'
            assert page.locator('html').get_attribute('data-release')=='next', 'new offline shell was not activated'
            offline_pwa=page.evaluate("""async () => {
                const manifest=await (await fetch('./manifest.webmanifest')).json();
                const icon=await fetch('./icon-512.png');
                return {theme:manifest.theme_color,background:manifest.background_color,iconOk:icon.ok};
            }""")
            assert offline_pwa['theme']==pwa_state['themeColor']==offline_pwa['background'] and offline_pwa['iconOk'], f'offline PWA assets are stale or incomplete: {offline_pwa}; online={pwa_state}'
        did_pitch_edit=False
        if browser_name in mobile_modes:
            metrics=page.evaluate("""() => ({
                width: innerWidth,
                height: innerHeight,
                documentWidth: document.documentElement.scrollWidth,
                touchPoints: navigator.maxTouchPoints,
                essentialButtonsVisible: ['backBtn','playBtn','undoBtn','exportBtn'].every(id => {
                    const r=document.getElementById(id).getBoundingClientRect();
                    return r.width>0 && r.left>=0 && r.right<=innerWidth;
                })
            })""")
            expected_viewport=((375,667) if browser_name=='mobile-se' else
                               (320,568) if browser_name=='mobile-mini' else
                               (390,844))
            assert (metrics['width'],metrics['height'])==expected_viewport, f'mobile viewport mismatch: {metrics}'
            assert metrics['documentWidth']<=metrics['width'], f'horizontal overflow on mobile: {metrics}'
            assert metrics['touchPoints']>0 or browser_name=='webkit', f'touch input unavailable: {metrics}'
            assert metrics['essentialButtonsVisible'], f'essential mobile controls are not visible: {metrics}'
            # Replaces the old scroll-chevron requirement. A clipped, offscreen,
            # overlapping or undersized thumb control is not an acceptable pass.
            def check_targets(selector):
                # A translated frame can round a 44px box to 43.99994.
                # Measure the settled geometry without relaxing the minimum.
                page.evaluate('''() => Promise.all(document.getAnimations()
                    .filter(a=>a.animationName==='lift').map(a=>a.finished.catch(()=>{})))''')
                failures=page.locator(selector).evaluate_all("""els => els.flatMap(el => {
                    const r = el.getBoundingClientRect();
                    return r.width>=44 && r.height>=44 && r.left>=0 && r.right<=innerWidth
                        ? [] : [{id:el.id || el.textContent, width:r.width, height:r.height, left:r.left}];
                })""")
                assert not failures, f'undersized or clipped controls: {failures}'
            def check_deck():
                check_targets('#topbar button, #bottomBar button')
                assert page.evaluate("""() => {
                    const bars = ['topbar','bottomBar'].map(id => document.getElementById(id));
                    const [head,dock] = bars.map(el => el.getBoundingClientRect());
                    const roll = document.getElementById('rollCanvas').getBoundingClientRect();
                    const keys = ['playBtn','inspPlay','modeNoteBtn','modeLineBtn','splitBtn','viewBtn'];
                    const rects = keys.map(id => document.getElementById(id).getBoundingClientRect());
                    return bars.every(el => el.scrollWidth <= el.clientWidth)
                        && head.top>=0 && head.bottom<=roll.top && roll.bottom<=dock.top+1 && dock.bottom<=innerHeight
                        && rects.every((r,i) => r.top>=dock.top && r.bottom<=dock.bottom
                            && (!i || r.left >= rects[i-1].right));
                }"""), 'header or thumb dock scrolls, overlaps, or obscures the roll'
            check_deck()
            page.locator('#viewBtn').tap()
            page.wait_for_selector('#viewPanel[open]')
            check_targets('#viewPanel button:not([hidden])')
            full=page.locator('#fullscreenBtn')
            if browser_name=='mobile-android':
                assert full.is_visible() and full.locator('.toolLabel').count()==1, 'Android fullscreen button missing its label'
            else:
                assert full.is_hidden(), 'unavailable fullscreen button takes display-panel space on iOS'
            page.locator('#viewPanel [data-close]').tap()
            page.wait_for_function("document.querySelector('#viewBtn').getAttribute('aria-expanded')==='false'")
            if browser_name=='mobile-mini':
                page.emulate_media(reduced_motion='reduce')
                motion=page.evaluate("""() => ({
                    spinner:getComputedStyle(document.querySelector('.spinner')).animationName,
                    inspector:getComputedStyle(document.querySelector('#inspector')).transitionProperty
                })""")
                assert motion=={'spinner':'none','inspector':'none'}, f'reduced-motion preference was not respected: {motion}'
                page.emulate_media(reduced_motion='no-preference')
            assert page.locator('#backBtn').is_enabled() and page.locator('#backBtn').get_attribute('aria-label')=='ボーカル音源を選択', 'initial audio picker is not clearly accessible'
            unavailable_controls=page.locator('#topbar button:not(#backBtn), #bottomBar button').evaluate_all("els => els.filter(el => el.getAttribute('tabindex') !== '-1').map(el => el.id)")
            assert not unavailable_controls, f'editor-only controls remain in initial keyboard/VoiceOver order: {unavailable_controls}'
            assert page.locator('#emptyUploadBtn').get_attribute('aria-label')=='ボーカル音源を選択', 'empty-state picker has no descriptive accessible name'
            page.evaluate('document.activeElement.blur()')
            page.keyboard.press('Tab')
            assert page.evaluate('document.activeElement.id')=='backBtn', 'keyboard focus did not start at the audio picker'
            page.keyboard.press('Tab')
            assert page.evaluate('document.activeElement.id')=='emptyUploadBtn', 'empty-state file picker is not the next keyboard action'
            assert page.locator('#rollCanvas').get_attribute('tabindex')=='-1', 'empty pitch canvas is reachable before a track is loaded'
            unnamed_buttons=page.locator('#topbar button:not([aria-label]), #bottomBar button:not([aria-label])').evaluate_all("els => els.filter(el => !(el.getAttribute('title') || el.querySelector('.toolLabel')?.textContent?.trim())).map(el => el.id)")
            assert not unnamed_buttons, f'mobile toolbar has unnamed buttons: {unnamed_buttons}'
            assert page.locator('#interactionGuide').get_attribute('aria-live')=='polite', 'interaction guide is not announced'
            assert page.locator('#rollCanvas').get_attribute('tabindex')=='-1', 'empty pitch canvas should not be in the keyboard focus order'
            assert page.locator('#rollCanvas').get_attribute('aria-describedby')=='a11yStatus', 'pitch canvas is not linked to live pitch details'
            assert page.locator('#inspClose').get_attribute('aria-label')=='選択ノートの詳細を閉じる', 'inspector close button has no descriptive accessible name'
            assert page.locator('#accessibleNoteNav').get_attribute('hidden') is not None, 'note navigation is exposed before analysis'
            assert page.locator('#a11yPreviousNote').get_attribute('aria-label')=='前のノートを選択'
            assert page.locator('#a11yNextNote').get_attribute('aria-label')=='次のノートを選択'
            page.locator('#modeLineBtn').tap()
            assert page.locator('#modeLineBtn').get_attribute('aria-pressed')=='true', 'line tool state was not exposed'
            page.locator('#modeNoteBtn').tap()
            assert page.locator('#modeNoteBtn').get_attribute('aria-pressed')=='true', 'note tool state was not exposed'
        if browser_name=='mobile-mini':
            # A tiny WAV header declaring five minutes of stereo PCM would
            # otherwise make decodeAudioData allocate a >600 MiB AudioBuffer.
            page.locator('#fileInput').set_input_files(str(oversized_wav))
            page.wait_for_function("document.querySelector('#toast').style.display === 'block' && document.querySelector('#loadingScreen').style.display === 'none'",timeout=5000)
            guard_state=page.evaluate("""() => ({
                toast:document.querySelector('#toast').textContent,
                loading:document.querySelector('#loadingScreen').style.display,
                uploadVisible:!document.querySelector('#emptyUpload').classList.contains('hidden'),
                disabled:document.querySelector('#exportBtn').disabled,
                pickerAvailable:!document.querySelector('#backBtn').disabled,
                canvasTabIndex:document.querySelector('#rollCanvas').tabIndex,
                fileName:document.querySelector('#fileNameLabel').textContent,
                decodeCalls:window.__testDecodeAudioCalls
            })""")
            assert 'iPhone' in guard_state['toast'] and 'WAV' in guard_state['toast'], f'oversized WAV was not rejected before decode: {guard_state}'
            assert page.locator('#toast').get_attribute('role')=='alert' and page.locator('#toast').get_attribute('aria-live')=='assertive', 'audio import failure is not announced assertively'
            assert guard_state['uploadVisible'] and guard_state['disabled'] and not guard_state['fileName'], f'failed WAV import did not return to a clean upload state: {guard_state}'
            assert guard_state['pickerAvailable'] and guard_state['canvasTabIndex']==-1, f'failed WAV import left an inaccessible recovery state: {guard_state}'
            assert guard_state['decodeCalls']==0, f'oversized WAV reached decodeAudioData: {guard_state}'
            assert len(console_errors)==1 and 'decodeAudioFile' in console_errors[0], f'oversized WAV rejection did not report one expected import error: {console_errors}'
            console_errors.clear()
            page.locator('#fileInput').set_input_files(str(extensible_wav))
            page.wait_for_function("document.querySelector('#toast').style.display === 'block' && document.querySelector('#loadingScreen').style.display === 'none'",timeout=5000)
            extensible_calls=page.evaluate('window.__testDecodeAudioCalls')
            assert extensible_calls==0, f'oversized WAVE_FORMAT_EXTENSIBLE PCM reached decodeAudioData: {extensible_calls}'
            assert len(console_errors)==1 and 'decodeAudioFile' in console_errors[0], f'extensible WAV preflight did not report one expected error: {console_errors}'
            console_errors.clear()
            page.locator('#fileInput').set_input_files(str(unknown_wav))
            page.wait_for_function('window.__testDecodeAudioSettled === 1',timeout=5000)
            page.wait_for_function("document.querySelector('#toast').textContent.includes('Unable to decode audio data')",timeout=5000)
            unknown_state=page.evaluate("""() => ({
                calls:window.__testDecodeAudioCalls,
                uploadVisible:!document.querySelector('#emptyUpload').classList.contains('hidden'),
                loading:document.querySelector('#loadingScreen').style.display,
                exportDisabled:document.querySelector('#exportBtn').disabled
            })""")
            assert unknown_state['calls']==1, f'unknown WAV subformat was misclassified as PCM by the preflight: {unknown_state}'
            assert unknown_state['uploadVisible'] and unknown_state['loading']=='none' and unknown_state['exportDisabled'], f'unsupported WAV did not fail cleanly through Web Audio: {unknown_state}'
            assert console_errors and any('EncodingError' in message for message in console_errors), f'unknown WAV was not sent to the Web Audio decoder: {console_errors}'
            console_errors.clear()
            for compressed_file in long_compressed:
                decode_calls_before=page.evaluate('window.__testDecodeAudioCalls')
                page.locator('#fileInput').set_input_files(str(compressed_file))
                page.wait_for_function("(n) => document.querySelector('#loadingScreen').style.display === 'none' && (document.querySelector('#toast').textContent.includes('iPhoneのメモリ上限に近いため') || window.__testDecodeAudioCalls > n)",arg=decode_calls_before,timeout=10000)
                compressed_state=page.evaluate("""() => ({
                    calls:window.__testDecodeAudioCalls,
                    uploadVisible:!document.querySelector('#emptyUpload').classList.contains('hidden'),
                    loading:document.querySelector('#loadingScreen').style.display,
                    exportDisabled:document.querySelector('#exportBtn').disabled
                })""")
                assert compressed_state['calls']==decode_calls_before, f'long compressed audio reached decodeAudioData before the iPhone memory preflight: {compressed_file.suffix} {compressed_state}'
                assert compressed_state['uploadVisible'] and compressed_state['loading']=='none' and compressed_state['exportDisabled'], f'long compressed audio rejection left a stale editor session: {compressed_file.suffix} {compressed_state}'
                assert len(console_errors)==1 and 'decodeAudioFile' in console_errors[0], f'long compressed audio rejection was not reported: {compressed_file.suffix} {console_errors}'
                console_errors.clear()
        if browser_name in mobile_modes:
            with page.expect_file_chooser(timeout=6000) as chooser:
                page.locator('#emptyUploadBtn').tap()
            chooser.value.set_files(str(audio_file))
        else:
            page.locator('#fileInput').set_input_files(str(audio_file))
        try:
            page.wait_for_function("document.querySelector('#exportBtn').disabled === false",timeout=45000)
        except PlaywrightTimeoutError:
            state=page.evaluate("""() => ({
                loading: document.querySelector('#loadingStatus')?.textContent || '',
                file: document.querySelector('#fileNameLabel')?.textContent || '',
                toast: document.querySelector('#toast')?.textContent || '',
                exportDisabled: document.querySelector('#exportBtn')?.disabled,
                userAgent: navigator.userAgent
            })""")
            raise AssertionError(
                f'analysis timeout: state={state}; pageErrors={errors}; consoleErrors={console_errors}'
            )
        assert audio_file.name in page.locator('#fileNameLabel').inner_text()
        if browser_name in mobile_modes:
            check_deck()
            page.locator('#toolsBtn').tap()
            check_targets('#toolsPanel button')
            page.locator('#toolsPanel [data-close]').tap()
            assert page.locator('#modeLineBtn').get_attribute('tabindex') is None, 'editor controls did not return to the VoiceOver/keyboard order after analysis'
            assert page.locator('#backBtn').is_enabled(), 'audio picker became unavailable after analysis'
            assert page.locator('#rollCanvas').get_attribute('tabindex')=='0', 'analyzed pitch canvas is not keyboard reachable'
        if browser_name in mobile_modes:
            assert page.locator('#fileInput').evaluate('(input) => input.value') == '', 'main file picker value was not cleared after selection'
        assert not errors, f'JS errors: {errors}'
        assert not console_errors, f'Console errors: {console_errors}'
        if browser_name in ('mobile','mobile-android','mobile-se','mobile-mini','mobile-cycle','mobile-mp3','mobile-m4a','mobile-aac'):
            # A short iPhone-UA guide exercises the combined-memory guard,
            # transferred mono analysis PCM, and full-rate reference playback.
            if browser_name=='mobile-mini':
                page.locator('#refFileInput').set_input_files(str(combined_oversized_wav))
                page.wait_for_function("document.querySelector('#refBtn').disabled === false && document.querySelector('#toast').style.display === 'block'",timeout=5000)
                ref_guard=page.evaluate("""() => ({
                    toast:document.querySelector('#toast').textContent,
                    decodeCalls:window.__testDecodeAudioCalls,
                    vocalStillLoaded:!document.querySelector('#exportBtn').disabled,
                    referenceDisabled:document.querySelector('#refPlayBtn').disabled
                })""")
                assert 'iPhone' in ref_guard['toast'] and 'WAV' in ref_guard['toast'], f'combined audio-memory preflight did not reject reference WAV: {ref_guard}'
                assert page.locator('#toast').get_attribute('role')=='alert' and page.locator('#toast').get_attribute('aria-live')=='assertive', 'reference import failure is not announced assertively'
                assert ref_guard['decodeCalls']==2, f'reference WAV reached decodeAudioData despite combined memory limit: {ref_guard}'
                assert ref_guard['vocalStillLoaded'] and ref_guard['referenceDisabled'], f'reference preflight damaged the current vocal session: {ref_guard}'
                assert len(console_errors)==1 and 'loadReference' in console_errors[0], f'reference memory guard did not report one expected error: {console_errors}'
                console_errors.clear()
                reference_decode_calls=page.evaluate('window.__testDecodeAudioCalls')
                page.locator('#refFileInput').set_input_files(str(long_compressed[0]))
                page.wait_for_function("document.querySelector('#toast').textContent.includes('iPhoneのメモリ上限に近いため')",timeout=5000)
                compressed_ref=page.evaluate("""() => ({
                    calls:window.__testDecodeAudioCalls,
                    vocalLoaded:!document.querySelector('#exportBtn').disabled,
                    referenceDisabled:document.querySelector('#refPlayBtn').disabled
                })""")
                assert compressed_ref['calls']==reference_decode_calls and compressed_ref['vocalLoaded'] and compressed_ref['referenceDisabled'], f'long compressed reference reached decoding or replaced the vocal session: {compressed_ref}'
                assert len(console_errors)==1 and 'loadReference' in console_errors[0], f'long compressed reference rejection was not reported: {console_errors}'
                console_errors.clear()
            reference_file=audio_file if browser_name in ('mobile-mp3','mobile-m4a','mobile-aac') else wav
            page.locator('#toolsBtn').tap()
            with page.expect_file_chooser(timeout=6000) as chooser:
                page.locator('#refBtn').tap()
            chooser.value.set_files(str(reference_file))
            page.wait_for_function("document.querySelector('#refPlayBtn').disabled === false",timeout=30000)
            assert not errors, f'JS errors after reference analysis: {errors}'
            if browser_name not in ('mobile-mp3','mobile-m4a','mobile-aac'):
                assert page.locator('#applyAllBtn').is_disabled(), 'matching vocal/reference pitch offered a no-op bulk correction'
                assert '一致' in page.locator('#toast').text_content(), 'matching reference did not explain why bulk correction is unavailable'
            page.locator('#refPlayBtn').tap()
            page.wait_for_function("document.querySelector('#refPlayBtn').textContent.includes('⏸')",timeout=5000)
            page.locator('#refPlayBtn').tap()
            page.wait_for_function("document.querySelector('#refPlayBtn').textContent.includes('▶')",timeout=5000)
        if browser_name in mobile_modes:
            # Select the fixture's centered A3 note through the real canvas
            # pointer path, make a small correction, and restore it with Undo.
            assert page.locator('#accessibleNoteNav').get_attribute('hidden') is None, 'analyzed notes are missing VoiceOver navigation'
            page.locator('#a11yNextNote').focus()
            nav_box=page.locator('#accessibleNoteNav').bounding_box()
            assert nav_box and nav_box['width']>=120 and nav_box['height']>=60 and nav_box['x']>=0, f'keyboard-focused assistive controls are not visibly reachable: {nav_box}'
            page.keyboard.press('Enter')
            page.wait_for_function("document.querySelector('#inspector').classList.contains('show')",timeout=5000)
            assert page.locator('#a11yStatus').text_content().startswith('ノート 1 / '), 'VoiceOver next-note control did not announce the selected note position'
            focused_edge=page.evaluate("""() => ({
                active:document.activeElement.id,
                nextDisabled:document.querySelector('#a11yNextNote').disabled,
                nextAriaDisabled:document.querySelector('#a11yNextNote').getAttribute('aria-disabled'),
                navFocused:document.querySelector('#accessibleNoteNav').matches(':focus-within'),
                navTop:document.querySelector('#accessibleNoteNav').getBoundingClientRect().top,
                panelBottom:document.querySelector('#inspector').getBoundingClientRect().bottom
            })""")
            assert focused_edge['active']=='a11yNextNote' and not focused_edge['nextDisabled'] and focused_edge['nextAriaDisabled']=='true' and focused_edge['navFocused'] and focused_edge['navTop']>=focused_edge['panelBottom'], f'edge-note selection dropped VoiceOver focus or obscured the inspector: {focused_edge}'
            assistive_layout=page.evaluate("""() => {
                const nav=document.querySelector('#accessibleNoteNav').getBoundingClientRect();
                const panel=document.querySelector('#inspector').getBoundingClientRect();
                return {navTop:nav.top,panelBottom:panel.bottom,separated:nav.top>=panel.bottom};
            }""")
            assert assistive_layout['separated'], f'focused VoiceOver navigation obscured the mobile pitch inspector: {assistive_layout}'
            canvas=page.locator('#rollCanvas')
            canvas.focus()
            canvas.press('ArrowRight')
            page.wait_for_function("document.querySelector('#inspector').classList.contains('show')",timeout=5000)
            assert page.locator('#a11yStatus').text_content().startswith('ノート '), 'keyboard note selection was not announced with its position'
            assert page.locator('#rollCanvas').get_attribute('aria-describedby')=='a11yStatus', 'selected pitch description is disconnected from the focused canvas'
            keyboard_offset=page.locator('#inspOffset').inner_text()
            canvas.press('ArrowUp')
            page.wait_for_function("document.querySelector('#undoBtn').disabled === false",timeout=5000)
            assert page.locator('#inspOffset').inner_text()!=keyboard_offset, 'keyboard pitch correction did not change the selected note'
            page.locator('#undoBtn').tap()
            page.wait_for_function("document.querySelector('#undoBtn').disabled === true",timeout=5000)
            if browser_name in ('mobile','mobile-android','mobile-se','mobile-mini'):
                # Verify actual previous/next navigation across separate notes,
                # including the screen-reader focus layout on compact phones.
                sequence=Path(temp)/'three-notes.wav';tone_sequence(sequence)
                page.locator('#fileInput').set_input_files(str(sequence))
                page.wait_for_function("!document.querySelector('#accessibleNoteNav').hidden && document.querySelector('#rollCanvas').tabIndex === 0",timeout=15000)
                page.locator('#a11yNextNote').focus();page.keyboard.press('Enter')
                assert page.locator('#a11yStatus').text_content().startswith('ノート 1 / 3、'), 'VoiceOver navigation did not select the first of three notes'
                page.keyboard.press('Enter')
                assert page.locator('#a11yStatus').text_content().startswith('ノート 2 / 3、'), 'VoiceOver next-note action did not advance through the sequence'
                page.keyboard.press('Enter')
                assert page.locator('#a11yStatus').text_content().startswith('ノート 3 / 3、'), 'VoiceOver next-note action did not reach the final note'
                assert page.evaluate("document.activeElement.id === 'a11yNextNote' && document.querySelector('#a11yNextNote').getAttribute('aria-disabled') === 'true' && document.querySelector('#accessibleNoteNav').matches(':focus-within')"), 'last-note navigation dropped VoiceOver focus instead of announcing the unavailable next action'
                page.locator('#a11yPreviousNote').focus();page.keyboard.press('Enter')
                assert page.locator('#a11yStatus').text_content().startswith('ノート 2 / 3、'), 'VoiceOver previous-note action did not return to the prior note'
                page.keyboard.press('Enter')
                assert page.locator('#a11yStatus').text_content().startswith('ノート 1 / 3、'), 'VoiceOver previous-note action did not return to the first note'
                assert page.evaluate("document.activeElement.id === 'a11yPreviousNote' && document.querySelector('#a11yPreviousNote').getAttribute('aria-disabled') === 'true' && document.querySelector('#accessibleNoteNav').matches(':focus-within')"), 'first-note navigation dropped VoiceOver focus instead of announcing the unavailable previous action'
                sequence_layout=page.evaluate("""() => {
                    const nav=document.querySelector('#accessibleNoteNav').getBoundingClientRect();
                    const panel=document.querySelector('#inspector').getBoundingClientRect();
                    return {width:document.documentElement.scrollWidth,viewport:innerWidth,navTop:nav.top,panelBottom:panel.bottom,separated:nav.top>=panel.bottom};
                }""")
                assert sequence_layout['width']<=sequence_layout['viewport'] and sequence_layout['separated'], f'compact VoiceOver note navigation overlaps controls or overflows: {sequence_layout}'
                canvas.focus()
                page.locator('#inspClose').tap()
                page.wait_for_function("getComputedStyle(document.querySelector('#inspector')).display === 'none' && document.querySelector('#inspector').getAttribute('aria-hidden') === 'true' && !document.querySelector('#inspector').classList.contains('show')",timeout=5000)
                page.locator('#fileInput').set_input_files(str(audio_file))
                page.wait_for_function("!document.querySelector('#accessibleNoteNav').hidden && document.querySelector('#rollCanvas').tabIndex === 0",timeout=15000)
            canvas_box=canvas.bounding_box()
            assert canvas_box and canvas_box['width']>0 and canvas_box['height']>0
            canvas.tap(position={'x':canvas_box['width']/2,'y':canvas_box['height']/2})
            page.wait_for_function("document.querySelector('#inspector').classList.contains('show')",timeout=5000)
            check_deck()
            check_targets('#inspector .head button, #inspector .quick button, #inspector .rowBtns button')
            assert page.locator('#inspPlay').is_enabled(), 'selected note does not enable Solo'
            page.locator('#inspMore').tap()
            check_targets('#inspDetails button, #inspDetails select, #inspDetails input')
            page.locator('#inspMore').tap()
            assert page.evaluate("""() => {
                const panel=document.querySelector('#inspector').getBoundingClientRect();
                const roll=document.querySelector('#rollCanvas').getBoundingClientRect();
                return roll.bottom<=panel.top+1 && panel.bottom<=document.querySelector('#bottomBar').getBoundingClientRect().top+1;
            }"""), 'the compact editor hides the pitch roll or transport'
            if browser_name=='mobile-mini':
                fine_layout=page.locator('#inspector .rowBtns button').evaluate_all("els => ({rows:new Set(els.map(el => Math.round(el.getBoundingClientRect().top))).size, widths:els.map(el => el.getBoundingClientRect().width)})")
                assert fine_layout['rows']==2 and min(fine_layout['widths'])>=44, f'320px pitch fine controls do not use two usable rows: {fine_layout}'
            fine_before=page.locator('#inspOffset').inner_text()
            page.locator('#inspector .rowBtns button').nth(4).tap()
            page.wait_for_function("document.querySelector('#inspOffset').textContent.includes('+10¢')",timeout=3000)
            page.locator('#undoBtn').tap()
            page.wait_for_function("(before) => document.querySelector('#inspOffset').textContent === before",arg=fine_before,timeout=5000)
            canvas.tap(position={'x':canvas_box['width']/2,'y':canvas_box['height']/2})
            page.wait_for_function("document.querySelector('#inspector').classList.contains('show')",timeout=5000)
            inspector_box=page.locator('#inspector').bounding_box()
            assert inspector_box and inspector_box['y']>=0 and inspector_box['y']+inspector_box['height']<=metrics['height'], f'mobile pitch inspector exceeds viewport: {inspector_box}'
            portrait_size={'width':metrics['width'],'height':metrics['height']}
            page.set_viewport_size({'width':portrait_size['height'],'height':portrait_size['width']})
            page.wait_for_function('(size) => innerWidth === size.width && innerHeight === size.height',arg={'width':portrait_size['height'],'height':portrait_size['width']},timeout=5000)
            page.wait_for_function("() => { const c=document.querySelector('#rollCanvas'), w=document.querySelector('#rollWrap'), d=Math.min(devicePixelRatio||1,2); return c.width===Math.round(w.clientWidth*d) && c.height===Math.round(w.clientHeight*d); }",timeout=5000)
            if browser_name=='mobile-android':
                # Synthetic CSS insets, not a physical display cut-out.
                page.evaluate("""() => {
                    document.documentElement.style.setProperty('--safe-left','44px');
                    document.documentElement.style.setProperty('--safe-right','32px');
                    window.dispatchEvent(new Event('resize'));
                }""")
                assert page.evaluate("""() => ['topbar','rollCanvas','inspector'].every(id=>{
                    const r=document.getElementById(id).getBoundingClientRect();
                    return r.left>=44 && r.right<=innerWidth-32;
                })"""), 'landscape controls crossed synthetic safe-area boundaries'
            check_deck()
            landscape_metrics=page.evaluate("() => ({width:innerWidth,height:innerHeight,documentWidth:document.documentElement.scrollWidth})")
            assert landscape_metrics['documentWidth']<=landscape_metrics['width'], f'horizontal overflow after mobile rotation: {landscape_metrics}'
            landscape_inspector=page.locator('#inspector').bounding_box()
            inspector_style=page.locator('#inspector').evaluate("el => ({maxHeight:getComputedStyle(el).maxHeight,clientHeight:el.clientHeight,scrollHeight:el.scrollHeight,rollTop:document.querySelector('#rollWrap').getBoundingClientRect().top})")
            assert landscape_inspector and landscape_inspector['y']>=0 and landscape_inspector['y']+landscape_inspector['height']<=landscape_metrics['height'], f'inspector escaped the landscape viewport: {landscape_inspector}; {landscape_metrics}; {inspector_style}'
            for step in ('10','50'):
                landscape_step=page.locator(f'#inspector [data-d="{step}"]')
                landscape_step.scroll_into_view_if_needed()
                adjustment_box=landscape_step.bounding_box()
                assert adjustment_box and adjustment_box['y']>=0 and adjustment_box['y']+adjustment_box['height']<=landscape_metrics['height'], f'pitch adjustment {step} is unreachable in landscape: {adjustment_box}'
            # +50 cents moves 220 Hz to 226.4 Hz, several zero-crossing
            # resolution steps away from the source (a +10 cent edit is not).
            landscape_adjustment=page.locator('#inspector [data-d="50"]')
            initial_offset=page.locator('#inspOffset').inner_text()
            landscape_adjustment.tap()
            page.wait_for_function("document.querySelector('#undoBtn').disabled === false",timeout=5000)
            corrected_offset=page.locator('#inspOffset').inner_text()
            assert corrected_offset!=initial_offset, f'touch pitch edit had no effect: {initial_offset}'
            if browser_name=='mobile-android':
                page.evaluate("document.documentElement.style.removeProperty('--safe-left');document.documentElement.style.removeProperty('--safe-right')")
            page.set_viewport_size(portrait_size)
            page.wait_for_function('(size) => innerWidth === size.width && innerHeight === size.height',arg=portrait_size,timeout=5000)
            did_pitch_edit=True
            # Render the edited pitch and prove that it reaches exported PCM.
            if browser_name in mobile_modes: prepare_mobile_download(page)
            with page.expect_download(timeout=45000) as edited_info:
                if browser_name in mobile_modes: page.locator('#exportBtn').tap()
                else: page.locator('#exportBtn').click()
            edited_target=Path(temp)/'edited.wav'
            edited_info.value.save_as(edited_target)
            assert page.locator('#exportBtn .toolLabel').count()==1, 'export button label markup was lost after export'
            with wave.open(str(edited_target),'rb') as edited_wav:
                edited_rate=edited_wav.getframerate()
                edited_raw=edited_wav.readframes(edited_wav.getnframes())
            edited_pcm=[int.from_bytes(edited_raw[i:i+3],'little',signed=True) for i in range(0,len(edited_raw),3)]
            lo=int(edited_rate*0.25);hi=min(len(edited_pcm)-1,int(edited_rate*1.1))
            crossings=sum(1 for i in range(lo,hi) if edited_pcm[i]<=0<edited_pcm[i+1])
            edited_hz=crossings*edited_rate/(hi-lo)
            # Require the corrected pitch itself. A lower bound alone also
            # accepted a silenced note, whose dither noise crosses zero often.
            expected_hz=220*2**(50/1200)
            assert abs(edited_hz-expected_hz)<2.5, f'touch pitch edit did not reach exported PCM: {edited_hz:.1f} Hz (expected {expected_hz:.1f} Hz)'
            if browser_name in ('mobile-android','mobile-mini'):
                prepare_mobile_download(page)
            page.locator('#undoBtn').tap()
            page.wait_for_function("document.querySelector('#undoBtn').disabled === true",timeout=5000)
            assert page.locator('#exportBtn').get_attribute('data-export-action') is None, 'Undo retained a stale WAV'

        # Measure the post-Undo output too; it must return near the 220 Hz source.
        if did_pitch_edit:
            if browser_name in mobile_modes: prepare_mobile_download(page)
            with page.expect_download(timeout=45000) as restored_info:
                if browser_name in mobile_modes: page.locator('#exportBtn').tap()
                else: page.locator('#exportBtn').click()
            restored_target=Path(temp)/'restored.wav'
            restored_info.value.save_as(restored_target)
            with wave.open(str(restored_target),'rb') as restored_wav:
                restored_rate=restored_wav.getframerate()
                restored_raw=restored_wav.readframes(restored_wav.getnframes())
            restored_pcm=[int.from_bytes(restored_raw[i:i+3],'little',signed=True) for i in range(0,len(restored_raw),3)]
            lo=int(restored_rate*0.25);hi=min(len(restored_pcm)-1,int(restored_rate*1.1))
            crossings=sum(1 for i in range(lo,hi) if restored_pcm[i]<=0<restored_pcm[i+1])
            restored_hz=crossings*restored_rate/(hi-lo)
            assert abs(restored_hz-220)<3, f'Undo export did not restore source pitch: {restored_hz:.1f} Hz'
            assert page.locator('#inspOffset').inner_text()==initial_offset, 'touch Undo did not restore pitch'

            # Split the same note through the toolbar and canvas hit target,
            # then undo so playback/export still cover a continuous note.
            page.locator('#splitBtn').scroll_into_view_if_needed()
            page.locator('#splitBtn').tap()
            page.wait_for_function("document.querySelector('#splitBtn').classList.contains('armed')",timeout=3000)
            canvas_box=canvas.bounding_box()
            canvas.tap(position={'x':canvas_box['width']*0.4,'y':canvas_box['height']/2})
            page.wait_for_function("document.querySelector('#toast').style.display === 'block'",timeout=3000)
            split_message=page.locator('#toast').text_content()
            assert 'ノートを分割しました' in split_message, f'touch split failed: {split_message.encode("unicode_escape")}'
            assert page.locator('#toast').get_attribute('role')=='status' and page.locator('#toast').get_attribute('aria-live')=='polite', 'successful edits did not restore polite status announcements'
            page.wait_for_function("document.querySelector('#undoBtn').disabled === false",timeout=5000)
            page.locator('#undoBtn').tap()
            page.wait_for_function("document.querySelector('#undoBtn').disabled === true",timeout=5000)

            if browser_name in ('mobile','mobile-android','mobile-se','mobile-mini'):
                # Two actual touch points exercise the pinch-to-zoom handler;
                # the canvas image must be redrawn at the new time scale.
                cdp=context.new_cdp_session(page)
                pinch_x=canvas_box['x']+canvas_box['width']/2
                # Put the first finger over the detected note and move it
                # diagonally; the pinch must not leak into a pitch drag.
                pinch_y=canvas_box['y']+canvas_box['height']*0.5
                signature="""() => {
                    const c=document.querySelector('#rollCanvas'),x=c.getContext('2d').getImageData(0,0,c.width,c.height).data;
                    let h=2166136261; for(let i=0;i<x.length;i+=4){h^=x[i];h=Math.imul(h,16777619)} return h>>>0;
                }"""
                before_zoom=page.evaluate(signature)
                cdp.send('Input.dispatchTouchEvent',{'type':'touchStart','touchPoints':[{'x':pinch_x-22,'y':pinch_y,'id':1},{'x':pinch_x+22,'y':pinch_y,'id':2}]})
                cdp.send('Input.dispatchTouchEvent',{'type':'touchMove','touchPoints':[{'x':pinch_x-45,'y':pinch_y,'id':1},{'x':pinch_x+45,'y':pinch_y,'id':2}]})
                assert page.evaluate(signature)!=before_zoom, 'pinch cancellation fixture did not zoom'
                cdp.send('Input.dispatchTouchEvent',{'type':'touchCancel','touchPoints':[]})
                assert page.evaluate(signature)==before_zoom, 'interrupted pinch did not restore its starting viewport'
                cdp.send('Input.dispatchTouchEvent',{'type':'touchStart','touchPoints':[{'x':pinch_x-22,'y':pinch_y,'id':1},{'x':pinch_x+22,'y':pinch_y,'id':2}]})
                cdp.send('Input.dispatchTouchEvent',{'type':'touchMove','touchPoints':[{'x':pinch_x-55,'y':pinch_y-35,'id':1},{'x':pinch_x+55,'y':pinch_y,'id':2}]})
                cdp.send('Input.dispatchTouchEvent',{'type':'touchEnd','touchPoints':[]})
                page.wait_for_timeout(100)
                after_zoom=page.evaluate(signature)
                assert after_zoom!=before_zoom, 'two-finger pinch did not redraw the pitch canvas'
                assert page.locator('#undoBtn').is_disabled(), 'pinch gesture leaked into a note edit'
                # OS interruptions can cancel a touch after a partial note
                # drag. Cancellation must restore the original state without
                # leaving an Undo entry or a stuck drag cursor/state.
                canvas_box=canvas.bounding_box()
                # x=40% is a known note hit target (also used by the split
                # gesture above); the canvas midpoint may lie after a short
                # fixture note and exercise only empty-space panning.
                cancel_x=canvas_box['x']+canvas_box['width']*.4
                cancel_y=canvas_box['y']+canvas_box['height']/2
                before_cancel=page.evaluate(signature)
                cdp.send('Input.dispatchTouchEvent',{'type':'touchStart','touchPoints':[{'x':cancel_x,'y':cancel_y,'id':3}]})
                cdp.send('Input.dispatchTouchEvent',{'type':'touchMove','touchPoints':[{'x':cancel_x,'y':cancel_y-45,'id':3}]})
                during_cancel=page.evaluate(signature)
                assert during_cancel!=before_cancel, 'touch interruption fixture did not move the canvas or note'
                cdp.send('Input.dispatchTouchEvent',{'type':'touchCancel','touchPoints':[]})
                page.wait_for_timeout(100)
                assert page.locator('#undoBtn').is_disabled(), 'cancelled touch created an Undo entry'
                after_cancel=page.evaluate(signature)
                assert after_cancel==before_cancel, 'cancelled touch left a partial note or pan edit behind'
                assert page.evaluate("!!document.querySelector('#rollCanvas').matches(':active')") is False, 'canvas remained active after cancelled touch'
                # A horizontal swipe beginning on a note changes into a pan
                # after the drag threshold. Cancelling that gesture must put
                # the viewport back where it started, even though the pan
                # origin is shifted to keep the note finger-anchored.
                for interruption in ('visibilitychange','pagehide','orientationchange','lostpointercapture'):
                    before_interrupt=page.evaluate(signature)
                    page.evaluate("""({x,y,id}) => {
                        const c=document.querySelector('#rollCanvas');
                        const emit=(type,clientX) => c.dispatchEvent(new PointerEvent(type,{bubbles:true,pointerId:id,pointerType:'touch',clientX,clientY:y}));
                        emit('pointerdown',x); emit('pointermove',x-25); emit('pointermove',x-45);
                    }""",{'x':cancel_x,'y':cancel_y,'id':10})
                    during_interrupt=page.evaluate(signature)
                    assert during_interrupt!=before_interrupt, f'{interruption} fixture did not start a moved gesture'
                    if interruption=='visibilitychange':
                        page.evaluate("window.__testDocumentHidden=true; document.dispatchEvent(new Event('visibilitychange'))")
                    elif interruption=='orientationchange':
                        page.evaluate("window.dispatchEvent(new Event('orientationchange'))")
                    elif interruption=='lostpointercapture':
                        page.evaluate("document.querySelector('#rollCanvas').dispatchEvent(new PointerEvent('lostpointercapture',{pointerId:10,pointerType:'touch'}))")
                    else:
                        page.evaluate("window.dispatchEvent(new Event('pagehide'))")
                    # No unconditional pointercancel: that would mask missing interruption handlers.
                    page.wait_for_timeout(250 if interruption=='orientationchange' else 100)
                    after_interrupt=page.evaluate(signature)
                    if interruption!='orientationchange':
                        assert after_interrupt==before_interrupt, f'{interruption} left a partial pitch or pan edit behind'
                    if interruption=='orientationchange':
                        geometry=page.evaluate("""() => {const c=document.querySelector('#rollCanvas'),r=c.getBoundingClientRect();return {canvas:[c.width,c.height],rect:[r.width,r.height],viewport:[innerWidth,innerHeight]}}""")
                        assert geometry['rect']==[canvas_box['width'],canvas_box['height']], f'orientationchange left a stale canvas size: {geometry}'
                    assert page.locator('#undoBtn').is_disabled(), f'{interruption} created an Undo entry'
                    if interruption=='visibilitychange':
                        page.evaluate("window.__testDocumentHidden=false; document.dispatchEvent(new Event('visibilitychange'))")
        if browser_name=='mobile-long':
            assert 'iPhone省メモリ解析' in page.locator('#fileNameLabel').text_content(), 'long iPhone analysis did not select downsampled memory mode'
        final_expected_hz=220
        if browser_name=='mobile-cycle':
            # Replace a session with a decoded guide and completed edits. The
            # old guide and undo state must be released before the new song is
            # used, and the new export must contain only the replacement tone.
            page.locator('#refFileInput').set_input_files(str(wav))
            page.wait_for_function("document.querySelector('#refPlayBtn').disabled === false",timeout=30000)
            page.locator('#refPlayBtn').tap()
            page.wait_for_function("document.querySelector('#refPlayBtn').textContent.includes('⏸')",timeout=5000)
            page.locator('#refPlayBtn').tap()
            page.wait_for_function("document.querySelector('#refPlayBtn').textContent.includes('▶')",timeout=5000)
            # Interrupt a formant drag between input and change, with controls
            # still open and the prior song's export prepared.
            canvas.tap(position={'x':canvas_box['width']*.4,'y':canvas_box['height']/2})
            page.wait_for_selector('#inspector.show',timeout=3000)
            page.locator('#inspMore').tap()
            page.locator('#formantRange').evaluate("r=>{r.value='2';r.dispatchEvent(new Event('input'))}")
            page.locator('#splitBtn').tap()
            prepare_mobile_download(page)
            replacement=Path(temp)/'replacement.wav'
            tone(replacement,seconds=expected_seconds,hz=330)
            page.locator('#fileInput').set_input_files(str(replacement))
            page.wait_for_function("document.querySelector('#fileNameLabel').textContent.includes('replacement.wav') && document.querySelector('#exportBtn').disabled === false",timeout=45000)
            assert page.locator('#exportBtn').get_attribute('data-export-action') is None, 'prior WAV survived session replacement'
            assert page.locator('#refPlayBtn').is_disabled(), 'old reference audio remained enabled after replacement'
            assert page.locator('#undoBtn').is_disabled(), 'old edit history remained available after replacement'
            assert not errors, f'JS errors after replacing the audio session: {errors}'
            assert not console_errors, f'Console errors after replacing the audio session: {console_errors}'
            assert page.locator('#inspector').is_hidden() and not page.locator('#a11yStatus').text_content(), 'old inspector survived import'
            assert page.locator('#splitBtn').get_attribute('aria-pressed')=='false', 'split remained armed on a different song'
            canvas.focus();canvas.press('ArrowRight')
            page.wait_for_selector('#inspector.show',timeout=3000)
            new_note=page.locator('#inspNote').text_content()
            page.locator('#inspMore').tap()
            page.locator('#formantRange').evaluate("r=>{r.value='1';r.dispatchEvent(new Event('input'));r.dispatchEvent(new Event('change'))}")
            page.locator('#undoBtn').tap()
            assert page.locator('#inspNote').text_content()==new_note=='E4', 'formant Undo restored notes from the previous song'
            final_expected_hz=330
            page.locator('#fileInput').set_input_files(str(replacement))
            page.wait_for_function("document.querySelector('#fileNameLabel').textContent.includes('replacement.wav') && document.querySelector('#exportBtn').disabled === false",timeout=45000)
            assert page.locator('#refPlayBtn').is_disabled(), 'reference audio returned after selecting the same source again'
        # Import intentionally leaves the full-song AudioBuffer unmaterialized
        # to reduce iPhone peak memory. Exercise Play so the lazy playback path
        # is covered by the browser test rather than only by static inspection.
        if browser_name in mobile_modes: page.locator('#playBtn').tap()
        else: page.locator('#playBtn').click()
        page.wait_for_function("document.querySelector('#playBtn').textContent.includes('停止')",timeout=10000)
        if browser_name in mobile_modes:
            page.evaluate("window.__testDocumentHidden=true; document.dispatchEvent(new Event('visibilitychange'))")
            page.wait_for_function("document.querySelector('#playBtn').textContent.includes('再生')",timeout=5000)
            hidden_state=page.evaluate("() => ({hidden:document.hidden,playLabel:document.querySelector('#playBtn').textContent.trim(),context:window.__testAudioContexts?.at(-1)?.state})")
            assert hidden_state['hidden'] and hidden_state['context'] in ('running','suspended'), f'background transition left invalid playback state: {hidden_state}'
            page.evaluate("window.__testDocumentHidden=false; document.dispatchEvent(new Event('visibilitychange'))")
            page.wait_for_function("window.__testAudioContexts?.at(-1)?.state === 'running'",timeout=5000)
            page.locator('#playBtn').tap()
            page.wait_for_function("document.querySelector('#playBtn').textContent.includes('停止')",timeout=10000)
        if browser_name in ('mobile-android','mobile-mini'):
            page.evaluate("window.dispatchEvent(new Event('pagehide'))")
            assert '再生' in page.locator('#playBtn').text_content(), 'pagehide left the active source playing'
            old_count=page.evaluate("async () => {await window.__testAudioContexts.at(-1).close(); return window.__testAudioContexts.length;}")
            page.evaluate("window.dispatchEvent(new Event('pageshow'))")
            page.locator('#playBtn').tap()
            page.wait_for_function("n=>window.__testAudioContexts.length===n+1 && window.__testAudioContexts.at(-1).state==='running' && document.querySelector('#playBtn').textContent.includes('停止')",arg=old_count,timeout=5000)
        if browser_name in mobile_modes: page.locator('#playBtn').tap()
        else: page.locator('#playBtn').click()
        page.wait_for_function("document.querySelector('#playBtn').textContent.includes('再生')",timeout=10000)
        if browser_name in ('mobile','mobile-android','mobile-se','mobile-mini'):
            page.set_viewport_size({'width':844,'height':390})
            page.wait_for_function("document.querySelector('#rollCanvas').clientWidth > 500",timeout=5000)
            page.wait_for_timeout(250)
            landscape=page.evaluate("""() => ({
                cssWidth:document.querySelector('#rollCanvas').clientWidth,
                canvasWidth:document.querySelector('#rollCanvas').width,
                dpr:Math.min(devicePixelRatio || 1,2),
                pageWidth:document.documentElement.scrollWidth,
                viewportWidth:innerWidth
            })""")
            assert abs(landscape['canvasWidth']-landscape['cssWidth']*landscape['dpr']) <= 2, f'canvas backing store stale in landscape: {landscape}'
            assert landscape['pageWidth'] <= landscape['viewportWidth'], f'horizontal overflow in landscape: {landscape}'
            page.set_viewport_size({'width':390,'height':844})
            page.wait_for_function("document.querySelector('#rollCanvas').clientWidth < 500",timeout=5000)
            page.wait_for_timeout(250)
        if browser_name in mobile_modes:
            recovered=page.evaluate("""async () => {
                const context=window.__testAudioContexts?.at(-1);
                if (!context) return {available:false};
                await context.suspend();
                window.dispatchEvent(new Event('pageshow'));
                const deadline=Date.now()+3000;
                while(context.state!=='running' && Date.now()<deadline)
                    await new Promise(resolve=>setTimeout(resolve,20));
                return {available:true,state:context.state};
            }""")
            assert recovered.get('available') and recovered.get('state')=='running', f'AudioContext did not recover on pageshow: {recovered}'
        assert not errors, f'JS errors after playback: {errors}'
        assert not console_errors, f'Console errors after playback: {console_errors}'
        # Exercise the actual export UI and validate WAV container/length.
        if browser_name in mobile_share_modes:
            page.evaluate("window.__testShareEnabled=true; window.__testShareCalls=0; window.__testSharedFiles=[]")
        if browser_name=='mobile-share-cancel':
            unexpected_downloads=[]
            page.on('download',lambda download: unexpected_downloads.append(download.suggested_filename))
            page.locator('#exportBtn').tap()
            page.wait_for_function("document.querySelector('#exportBtn').dataset.exportAction === 'share'",timeout=45000)
            assert page.evaluate('window.__testShareCalls')==0, 'share was attempted before the fresh user tap'
            page.locator('#exportBtn').tap()
            page.wait_for_function("document.querySelector('#toast').style.display === 'block' && document.querySelector('#toast').textContent.includes('共有をキャンセルしました')",timeout=45000)
            page.wait_for_timeout(100)
            share_state=page.evaluate("() => ({calls:window.__testShareCalls,files:window.__testSharedFiles})")
            assert share_state['calls']==1 and share_state['files']==['tone_edited.wav'], f'native share cancellation was not handled: {share_state}'
            assert not page.locator('#exportBtn').is_disabled(), 'export button stayed disabled after cancelling share'
            assert not unexpected_downloads, f'cancelled share unexpectedly triggered a download: {unexpected_downloads}'
            assert not errors and not console_errors, f'share cancellation raised browser errors: {errors}; {console_errors}'
            assert page.locator('#exportBtn').get_attribute('data-export-action')=='download', 'cancel discarded the prepared WAV'
            # Fall through to the common fresh-tap download and PCM validation.
        elif browser_name=='mobile-share-fallback':
            page.locator('#exportBtn').tap()
            page.wait_for_function("document.querySelector('#exportBtn').dataset.exportAction === 'share'",timeout=45000)
            assert page.evaluate('window.__testShareCalls')==0, 'share was attempted before the fresh user tap'
            page.locator('#exportBtn').tap()
            page.wait_for_function("document.querySelector('#exportBtn').dataset.exportAction === 'download'",timeout=5000)
            page.wait_for_function("!document.querySelector('#exportBtn').disabled",timeout=5000)
        elif browser_name=='mobile-share-success':
            page.locator('#exportBtn').tap()
            page.wait_for_function("document.querySelector('#exportBtn').dataset.exportAction === 'share'",timeout=45000)
            page.locator('#exportBtn').tap()
            page.wait_for_function("!document.querySelector('#exportBtn').disabled && !document.querySelector('#exportBtn').dataset.exportAction",timeout=5000)
            share_state=page.evaluate("() => ({calls:window.__testShareCalls,files:window.__testSharedFiles})")
            assert share_state['calls']==1 and share_state['files']==['tone_edited.wav'], f'native share success was not handled: {share_state}'
            assert page.locator('#toast').text_content()=='共有を終了しました', 'native share completion was reported as a completed file export'
            assert not errors and not console_errors, f'share success raised browser errors: {errors}; {console_errors}'
            print(f'browser-e2e: PASS ({browser_name} native share success)')
            browser.close()
            return
        elif browser_name in mobile_modes:
            prepare_mobile_download(page)
        with page.expect_download(timeout=45000) as info:
            page.locator('#exportBtn').tap() if browser_name in mobile_modes else page.locator('#exportBtn').click()
        if browser_name=='mobile-share-fallback':
            share_state=page.evaluate("() => ({calls:window.__testShareCalls,files:window.__testSharedFiles})")
            assert share_state['calls']==1 and share_state['files']==['tone_edited.wav'], f'native share was not attempted: {share_state}'
        download=info.value
        assert page.locator('#exportBtn .toolLabel').count()==1, 'export button label markup was lost after export'
        target=Path(temp)/'export.wav';download.save_as(target)
        with wave.open(str(target),'rb') as f:
            assert f.getnchannels()==1
            assert f.getsampwidth()==3
            # Web Audio decodes into the AudioContext's native sample rate.
            # The editor deliberately exports at that decoded rate, so a
            # 24 kHz fixture commonly becomes 48 kHz in Chromium.
            out_rate=f.getframerate()
            assert 22050 <= out_rate <= 192000
            duration_tolerance=0.08 if audio_file.suffix.lower() in ('.mp3','.m4a','.aac') else 2/out_rate
            assert abs((f.getnframes()/out_rate)-expected_seconds) < duration_tolerance
            raw=f.readframes(f.getnframes())
        pcm=[int.from_bytes(raw[i:i+3],'little',signed=True) for i in range(0,len(raw),3)]
        lo=int(out_rate*0.25);hi=min(len(pcm)-1,int(out_rate*1.1))
        crossings=sum(1 for i in range(lo,hi) if pcm[i]<=0<pcm[i+1])
        exported_hz=crossings*out_rate/(hi-lo)
        assert abs(exported_hz-final_expected_hz)<3, f'export pitch/session mismatch: expected {final_expected_hz} Hz, measured {exported_hz:.1f} Hz'
        assert not errors, f'JS errors after export: {errors}'
        assert not console_errors, f'Console errors after export: {console_errors}'
        if browser_name=='mobile-mini':
            # Tapping the last note in landscape reveals a card at the finger
            # location. A compatibility click must NOT adjust it by ten cents.
            page.set_viewport_size({'width':568,'height':320})
            edge=Path(temp)/'edge.wav'
            tone_sequence(edge,seconds=7.2,frequencies=(330,440,220))
            with page.expect_file_chooser(timeout=6000) as chooser:
                page.locator('#backBtn').tap()
            chooser.value.set_files(str(edge))
            page.wait_for_function("document.querySelector('#fileNameLabel').textContent==='edge.wav' && !document.querySelector('#exportBtn').disabled",timeout=15000)
            canvas.tap(position={'x':455,'y':155})
            page.wait_for_selector('#inspector.show')
            assert page.locator('#a11yStatus').text_content().startswith('ノート 3 / 3、'), 'did not select the final note'
            assert page.locator('#undoBtn').is_disabled() and page.locator('#inspOffset').text_content()=='0¢', 'a selection tap leaked into a new inspector control'
            assert page.evaluate("""() => {
                const c=document.querySelector('#rollCanvas'),ctx=c.getContext('2d');
                const px=ctx.getImageData(0,0,c.width,c.height).data;
                // The selected note has a bright border. Exclude the ruler.
                for (let i=c.width*64*4; i<px.length; i+=4) {
                    if (px[i]>245 && px[i+1]>245 && px[i+2]>245) return true;
                }
                return false;
            }"""), 'landscape card pushed the selected note outside the roll'
            page.locator('#inspector [data-d="100"]').tap()
            assert page.locator('#inspOffset').text_content()=='+100¢', 'semitone touch control failed'
            page.locator('#undoBtn').tap()
            page.locator('#redoBtn').tap()
            assert page.locator('#inspOffset').text_content()=='+100¢', 'semitone redo failed'
            page.locator('#undoBtn').tap()
            # Split must disarm when Line is chosen. Dragging on a detected
            # pitch must create an editable stroke, not just pan the surface.
            page.locator('#splitBtn').tap()
            page.locator('#modeLineBtn').tap()
            assert page.locator('#splitBtn').get_attribute('aria-pressed')=='false'
            page.locator('#viewBtn').tap()
            page.locator('#fitAllBtn').tap()
            page.locator('#viewPanel [data-close]').tap()
            box=canvas.bounding_box()
            x,y=box['x']+100,box['y']+26 + (box['height']-26)*8.5/19
            for kind,points in [('touchStart',[{'x':x,'y':y}]),('touchMove',[{'x':x+30,'y':y-18}]),('touchEnd',[])]:
                cdp.send('Input.dispatchTouchEvent',{'type':kind,'touchPoints':points})
            assert page.locator('#undoBtn').is_enabled(), 'a line stroke was misinterpreted as a pan'
            page.locator('#undoBtn').tap()
            page.locator('#modeNoteBtn').tap()
            assert not errors and not console_errors, f'compact editing errors: {errors}; {console_errors}'
            # Replacing an active session with a WAV rejected by the iPhone
            # preflight must discard stale metadata and leave a recovery path.
            decode_calls_before_failure=page.evaluate('window.__testDecodeAudioCalls')
            page.locator('#fileInput').set_input_files(str(oversized_wav))
            page.wait_for_function("document.querySelector('#toast').getAttribute('role') === 'alert' && document.querySelector('#loadingScreen').style.display === 'none'",timeout=5000)
            failed_replacement=page.evaluate("() => ({file:document.querySelector('#fileNameLabel').textContent,exportDisabled:document.querySelector('#exportBtn').disabled,playDisabled:document.querySelector('#playBtn').disabled,pickerEnabled:!document.querySelector('#backBtn').disabled,canvasTabIndex:document.querySelector('#rollCanvas').tabIndex,noteNavHidden:document.querySelector('#accessibleNoteNav').hidden,decodeCalls:window.__testDecodeAudioCalls})")
            assert not failed_replacement['file'] and failed_replacement['exportDisabled'] and failed_replacement['playDisabled'], f'failed replacement retained stale audio metadata or actions: {failed_replacement}'
            assert failed_replacement['pickerEnabled'] and failed_replacement['canvasTabIndex']==-1 and failed_replacement['noteNavHidden'], f'failed replacement did not return to a clean accessible picker state: {failed_replacement}'
            assert failed_replacement['decodeCalls']==decode_calls_before_failure, f'oversized replacement reached Web Audio decode: {failed_replacement}'
            assert len(console_errors)==1 and 'decodeAudioFile' in console_errors[0], f'expected one reported oversized replacement: {console_errors}'
        print(f'browser-e2e: PASS ({browser_name} upload -> Worker analysis -> lazy playback -> WAV export)')
        browser.close()

if __name__=='__main__':main()
