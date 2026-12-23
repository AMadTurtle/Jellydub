"""Opens the settings page in Chrome against a stand-in Jellyfin and uses it like a person would.
Needs playwright for Python and Chrome (CHROME=/path/to/chrome); skipped without them."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN = os.path.join(ROOT, "Jellyfin.Plugin.JellyDub")
CHROME = os.environ.get("CHROME") or shutil.which("google-chrome") or shutil.which("chromium")
SHOTS = os.environ.get("SHOTS")


def read(*p):
    with open(os.path.join(PLUGIN, *p), encoding="utf-8") as f:
        return f.read()


def default_config():
    """The C# defaults, as Jellyfin would serve them."""
    out = {}
    for typ, name, val in re.findall(r"public (\w+) (\w+) \{ get; set; \} = (.+?);", read("Configuration", "PluginConfiguration.cs")):
        out[name] = {"bool": lambda v: v == "true", "int": int, "double": float}.get(typ, lambda v: "" if v == "string.Empty" else json.loads(v))(val)
    return out


# How Jellyfin shows a plugin page: put the markup in a container, run its scripts, fire pageshow.
SHELL = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1"><style>
body{background:#101010;color:rgba(255,255,255,.87);font:16px/1.4 "Noto Sans",sans-serif;margin:0;padding:0 16px}
.fieldDescription{opacity:.75;font-size:.9em}.inputContainer,.selectContainer{margin-bottom:1.4em}
select,textarea,.emby-input,input[type=text],input[type=password]{width:100%;box-sizing:border-box;padding:.5em;background:#292929;color:inherit;border:1px solid #444;font:inherit}
.raised{background:#303030;color:inherit;border:0;padding:.8em 1.2em;border-radius:.2em;font:inherit}.button-submit{background:#00a4dc}.block{width:100%}
.checkboxContainer{display:flex;gap:.6em;margin-bottom:1em}</style><div id=host></div><script>
window.sent=[];window.alerts=[];const cfg=__CFG__;
const call=o=>fetch(o.url,{method:o.type,body:o.data,headers:{Authorization:'MediaBrowser Token="tok"'}}).then(r=>{if(!r.ok)throw r;return r.text().then(t=>o.dataType==='json'?JSON.parse(t):t)});
window.ApiClient={accessToken:()=>'tok',getUrl:(p,q)=>'/'+p+(q&&Object.keys(q).length?'?'+new URLSearchParams(q):''),ajax:call,
 getPluginConfiguration:()=>Promise.resolve(JSON.parse(JSON.stringify(cfg))),updatePluginConfiguration:(id,c)=>{sent.push(JSON.parse(JSON.stringify(c)));Object.assign(cfg,c);return Promise.resolve({})}};
window.Dashboard={showLoadingMsg(){},hideLoadingMsg(){},alert:m=>alerts.push(m),processPluginConfigurationUpdateResult(){}};
window.openPage=html=>{const d=new DOMParser().parseFromString(html,'text/html').querySelector('.pluginConfigurationPage');const src=[...d.querySelectorAll('script')].map(s=>{s.remove();return s.textContent});
 host.append(d);src.forEach(t=>{const s=document.createElement('script');s.textContent=t;d.append(s)});d.dispatchEvent(new CustomEvent('pageshow'))};
fetch('/page').then(r=>r.text()).then(openPage)</script>"""


class FakeJellyfin(BaseHTTPRequestHandler):
    config, previews, polls, tuning_ok, audio = {}, [], 0, True, b""

    def log_message(self, *a):
        pass

    def answer(self, body, kind="application/json", code=200):
        body = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        c, u = type(self), urlparse(self.path)
        if u.path == "/":
            self.answer(SHELL.replace("__CFG__", json.dumps(c.config)), "text/html")
        elif u.path == "/page":
            self.answer(read("Configuration", "configPage.html"), "text/html")
        elif u.path == "/JellyDub/web.js":
            self.answer(read("Web", "jellydub-web.js"), "application/javascript")
        elif self.headers.get("Authorization") != 'MediaBrowser Token="tok"':
            self.answer("no", code=401)
        elif u.path == "/JellyDub/Tuning":
            self.answer(read("Configuration", "tuning.json") if c.tuning_ok else "x", code=200 if c.tuning_ok else 500)
        elif u.path == "/JellyDub/Status":
            self.answer([])
        elif u.path == "/JellyDub/Search":
            q = parse_qs(u.query)["term"][0]
            self.answer([{"Id": "s1", "Label": q + " <i>show</i>", "Kind": "Series", "Seconds": 0}])
        elif u.path == "/JellyDub/Items/s1/Episodes":
            self.answer([{"Id": "e1", "Label": "Test Show S01E01 - <b>Pilot</b>", "Kind": "Episode", "Seconds": 1420}])
        elif u.path == "/JellyDub/Preview":
            c.polls += 1
            self.answer([{"State": "Queued", "WaitingFor": "Other Show"}, {"State": "Running", "Stage": "tts", "Progress": 42},
                         {"State": "Done"}][min(c.polls - 1, 2)])
        elif u.path == "/JellyDub/Preview/Audio":
            self.answer(c.audio, "audio/mp4")
        else:
            self.answer("no", code=404)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"] or 0)))
        type(self).previews.append(body)
        type(self).polls = 0
        self.answer({"State": "Queued"})


@unittest.skipUnless(sync_playwright and CHROME, "needs playwright and Chrome")
class SettingsPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        d = tempfile.mkdtemp()
        f = os.path.join(d, "a.m4a")
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "sine=d=1", "-c:a", "aac", f], check=True)
        with open(f, "rb") as h:
            FakeJellyfin.audio = h.read()
        shutil.rmtree(d)
        cls.server = HTTPServer(("127.0.0.1", 0), FakeJellyfin)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.server.shutdown()
        cls.server.server_close()

    def open(self, width=390, tuning_ok=True, **config):
        FakeJellyfin.config = {**default_config(), "Unknown": "keep me", **config}
        FakeJellyfin.tuning_ok, FakeJellyfin.previews = tuning_ok, []
        ctx = self.browser.new_context(viewport={"width": width, "height": 844}, has_touch=width < 600)
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        self.errors = []
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.goto(f"http://127.0.0.1:{self.server.server_port}/")
        page.wait_for_selector(".jdSlider" if tuning_ok else ".jdErr", state="attached")
        page.wait_for_timeout(200)
        return page

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def save(self, page):
        page.click("button[type=submit]")
        page.wait_for_function("sent.length > 0")
        return page.evaluate("sent[sent.length - 1]")

    def test_saving_untouched_changes_nothing(self):
        odd = {"ItemAddedDelaySeconds": 45, "MaxSpeedup": 1.33, "TimeoutMinutes": 200}       # between slider steps
        page = self.open(**odd)
        self.assertEqual(self.save(page), FakeJellyfin.config)

    def test_slider_box_reset_and_preset(self):
        page = self.open()
        page.eval_on_selector("#jd_Expressiveness", "e => { e.value = 0.8; e.dispatchEvent(new Event('input')) }")
        self.assertEqual(page.input_value("[data-key=Expressiveness] .jdNum"), "80")
        self.assertEqual(page.inner_text(".jdPresetHelp"), "Your own mix.")
        page.fill("[data-key=VoicePace] .jdNum", "9")
        page.press("[data-key=VoicePace] .jdNum", "Enter")
        self.assertEqual(page.evaluate("sent.length"), 0)                                    # Enter doesn't save the form
        self.assertEqual(page.input_value("[data-key=VoicePace] .jdNum"), "1.30")            # held to its range
        page.click("[data-key=VoicePace] .jdReset")
        page.click("[data-preset=clear]")
        c = self.save(page)
        self.assertEqual((c["DubVolume"], c["MusicVolume"], c["Expressiveness"], c["VoicePace"]), (3, -4, 0.6, 0.95))
        self.assertEqual(page.get_attribute("[data-preset=clear]", "aria-pressed"), "true")

    def test_old_on_off_settings_become_zero_and_back(self):
        page = self.open(BlendVoices=False, MatchEmphasis=False)
        self.assertEqual(page.input_value("[data-key=RoomTone] .jdNum"), "0")
        c = self.save(page)
        self.assertEqual((c["BlendVoices"], c["RoomTone"], c["MatchEmphasis"]), (False, 0, False))
        page.fill("[data-key=RoomTone] .jdNum", "30")
        page.press("[data-key=RoomTone] .jdNum", "Tab")
        page.evaluate("sent.length = 0")
        c = self.save(page)
        self.assertEqual((c["BlendVoices"], c["RoomTone"]), (True, 0.3))

    def test_unused_sliders_say_so(self):
        page = self.open(TtsEngine="kokoro", LlmBackend="off")
        self.assertIn("only Chatterbox", page.inner_text("[data-key=AccentControl] .jdWhy"))
        self.assertIn("language model", page.inner_text("[data-key=LineLength] .jdWhy"))
        page.select_option("#TtsEngine", "chatterbox")
        self.assertFalse(page.is_visible("[data-key=AccentControl] .jdWhy"))

    def test_hear_it(self):
        page = self.open(LlmApiKey="secret")
        self.assertTrue(page.is_disabled(".jdHear"))
        page.fill(".jdTrySearch", "test")
        page.wait_for_selector(".jdHit")
        self.assertEqual(page.locator(".jdHit").all_inner_texts(), ["test <i>show</i> ›"])                 # names are never treated as HTML
        page.click(".jdHit")
        page.click(".jdHit:has-text('S01E01 - <b>Pilot</b>')")
        page.click("[data-preset=action]")
        page.click(".jdHear")
        page.wait_for_function("document.querySelector('.jdTryStatus').textContent.includes('Other Show')")
        page.wait_for_function("document.querySelector('.jdTryStatus').textContent.includes('Recording the voices… 42%')")
        page.wait_for_selector(".jdTakes audio", timeout=8000)
        self.assertEqual(page.evaluate("sent.length"), 0)                                    # trying isn't saving
        sent = FakeJellyfin.previews[0]
        self.assertEqual((sent["ItemId"], sent["StartSeconds"], sent["Settings"]["Expressiveness"], sent["Settings"]["Unknown"]), ("e1", 180, 0.85, "keep me"))
        page.click("[data-preset=calm]")
        page.click(".jdHear")
        page.wait_for_function("document.querySelectorAll('.jdTakes audio').length === 2", timeout=8000)
        self.assertEqual([t.split("\n")[0] for t in page.locator(".jdTakes .fieldDescription").all_inner_texts()], ["Now: Calm", "Earlier: Action"])
        if SHOTS:
            page.screenshot(path=os.path.join(SHOTS, "hear.png"))

    def test_sliders_that_fail_to_load_are_not_wiped(self):
        page = self.open(tuning_ok=False, Expressiveness=0.9)
        self.assertIn("Could not load the sliders", page.inner_text(".jdSoundSliders"))
        self.assertEqual(self.save(page)["Expressiveness"], 0.9)

    def test_fits_a_phone(self):
        page = self.open(TtsEngine="chatterbox")
        page.eval_on_selector_all("details", "d => d.forEach(e => e.open = true)")
        self.assertTrue(page.is_visible(".jdDisclaimer a"))
        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 390)
        if SHOTS:
            page.screenshot(path=os.path.join(SHOTS, "phone.png"), full_page=True)


if __name__ == "__main__":
    unittest.main()
