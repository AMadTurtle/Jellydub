"""Uses the plugin inside a real Jellyfin: API, permissions, previews, a dub, and the settings page in Chrome.
Set JELLYFIN_URL to a brand-new server with the plugin installed, /media made by --make-media, and fake_worker.sh as /fake/python
(.github/workflows/build.yml shows how)."""
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.request

URL = os.environ.get("JELLYFIN_URL")
PLUGIN_ID = "6b0f5f8e-2a8c-4d4e-9c3f-5d1a7e2b9c41"


def make_media(folder):
    d = os.path.join(folder, "Test Show", "Season 01")
    os.makedirs(d)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc=d=90:s=320x180:r=10", "-f", "lavfi", "-i", "sine=d=90",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-metadata:s:a:0", "language=jpn",
                    os.path.join(d, "Test Show S01E01.mkv")], check=True)


def call(method, path, body=None, token=None, raw=False):
    auth = 'MediaBrowser Client="test", Device="test", DeviceId="test", Version="1"' + (f', Token="{token}"' if token else "")
    req = urllib.request.Request(URL + path, None if body is None else json.dumps(body).encode(), method=method,
                                 headers={"Authorization": auth, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    return data if raw else json.loads(data) if data else None


def until(what, check, seconds=90):
    end = time.time() + seconds
    while time.time() < end:
        try:
            r = check()
            if r:
                return r
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(1)
    raise AssertionError(f"waited {seconds}s for {what}")


@unittest.skipUnless(URL, "needs JELLYFIN_URL")
class RealJellyfin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        until("Jellyfin to start", lambda: call("GET", "/Startup/Configuration"), 180)
        call("POST", "/Startup/Configuration", {"UICulture": "en-US", "MetadataCountryCode": "US", "PreferredMetadataLanguage": "en"})
        call("GET", "/Startup/User")
        call("POST", "/Startup/User", {"Name": "admin", "Password": "pw-Admin1"})
        call("POST", "/Startup/RemoteAccess", {"EnableRemoteAccess": True, "EnableAutomaticPortMapping": False})
        call("POST", "/Startup/Complete")
        login = call("POST", "/Users/AuthenticateByName", {"Username": "admin", "Pw": "pw-Admin1"})
        cls.token, cls.user, cls.server = login["AccessToken"], login["User"]["Id"], login["ServerId"]
        call("POST", "/Library/VirtualFolders?name=Anime&collectionType=tvshows&paths=%2Fmedia&refreshLibrary=true", {"LibraryOptions": {}}, cls.token)
        cfg = call("GET", f"/Plugins/{PLUGIN_ID}/Configuration", token=cls.token)
        cls.defaults = dict(cfg)
        cfg.update(PythonPath="/fake/python", DubOnItemAdded=False)
        call("POST", f"/Plugins/{PLUGIN_ID}/Configuration", cfg, cls.token)
        def scanned():
            shows = [i for i in cls.api("GET", "Search?term=test+sh") if i["Kind"] == "Series"]
            episodes = shows and cls.api("GET", f"Items/{shows[0]['Id']}/Episodes")
            if not episodes:
                call("POST", "/Library/Refresh", token=cls.token)
                time.sleep(8)
            return episodes
        cls.episode = until("the episode to be scanned", scanned)[0]

    @classmethod
    def api(cls, method, path, body=None, **kw):
        return call(method, "/JellyDub/" + path, body, kw.pop("token", cls.token), **kw)

    def test_1_the_api(self):
        self.assertEqual(self.defaults["Expressiveness"], 0.6)
        self.assertEqual(len(self.api("GET", "Tuning")["sliders"]), 20)
        self.assertAlmostEqual(self.episode["Seconds"], 90, delta=2)
        self.assertIn(b"mountManual", self.api("GET", "web.js", raw=True, token=None))

    def test_2_only_admins(self):
        call("POST", "/Users/New", {"Name": "kid", "Password": "pw-Kid11"}, self.token)
        kid = call("POST", "/Users/AuthenticateByName", {"Username": "kid", "Pw": "pw-Kid11"})["AccessToken"]
        for token, code in ((None, 401), (kid, 403)):
            for method, path in (("GET", "Tuning"), ("GET", "Preview"), ("GET", "Preview/Audio"), ("POST", "Preview"), ("GET", "Status")):
                with self.assertRaises(urllib.error.HTTPError) as e:
                    self.api(method, path, {} if method == "POST" else None, token=token)
                self.assertEqual(e.exception.code, code, path)

    def test_3_preview(self):
        self.assertEqual(self.api("GET", "Preview")["State"], "None")
        settings = {**call("GET", f"/Plugins/{PLUGIN_ID}/Configuration", token=self.token), "PythonPath": "/bin/false", "DubVolume": -3, "CastSplit": 0.05}
        body = {"ItemId": self.episode["Id"], "StartSeconds": 500, "Seconds": 20, "Settings": settings}
        self.api("POST", "Preview", body)
        self.api("POST", "Preview", body)                                          # a newer one replaces it
        until("the preview", lambda: self.api("GET", "Preview")["State"] == "Done")   # /bin/false would have failed
        self.assertEqual(self.api("GET", "Preview/Audio", raw=True)[4:8], b"ftyp")
        with open("/tmp/jf/fake/calls") as f:
            last = f.read().splitlines()[-1]
        for arg in ("--clip-start=70", "--clip-seconds=20", "--dub-gain-db=-3", "--cast-merge=-0.05", "--expressiveness=0.6", "--bitrate 160k"):
            self.assertIn(arg, last)
        self.assertNotIn("--srt", last)
        self.assertEqual(call("GET", f"/Plugins/{PLUGIN_ID}/Configuration", token=self.token)["DubVolume"], 0)       # nothing was saved

    def test_4_preview_goes_first_and_the_page_works(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ.get("CHROME") or shutil.which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 412, "height": 900})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(URL + "/web/")
            page.wait_for_selector("input[type=password]:visible, .btnManual:visible", timeout=60000)
            if page.locator(".btnManual:visible").count():
                page.click(".btnManual")
            page.locator("form input[type=text]:visible").first.fill("admin")
            page.locator("form input[type=password]:visible").first.fill("pw-Admin1")
            page.locator("form button[type=submit]:visible").first.click()
            page.wait_for_url("**/web/#/home*", timeout=60000)
            for visit in (1, 2):                                                    # Jellyfin keeps old copies of pages around
                page.goto(URL + "/web/#/dashboard")
                page.reload()
                page.goto(URL + "/web/#/configurationpage?name=JellyDub")
                try:
                    page.wait_for_selector("#JellyDubConfigPage:not(.hide) .jdSlider", timeout=60000)
                except Exception:
                    if os.environ.get("SHOT"):
                        page.screenshot(path=os.environ["SHOT"], type="jpeg", quality=50)
                    raise AssertionError(f"visit {visit}: no sliders. At {page.url}\nPage says: {page.inner_text('body')[:1500]}\nErrors: {errors}\n"
                                         + page.evaluate("[...document.querySelectorAll('#JellyDubConfigPage')].map(e => e.className + ' | ' + Object.keys(e.dataset)).join('\\n')"))
            p = page.locator("#JellyDubConfigPage:not(.hide)")
            self.assertEqual(p.locator(".jdSlider").count(), 20)
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 412)
            p.locator("[data-preset=action]").click()
            p.locator(".jdTrySearch").fill("Test Show")
            p.locator(".jdHit", has_text="›").first.click()
            p.locator(".jdHit", has_text="S01E01").click()
            p.locator(".jdHear").click()
            p.locator(".jdTakes audio").wait_for(timeout=60000)
            if os.environ.get("SHOT"):
                p.locator(".jdPresets").scroll_into_view_if_needed()
                page.screenshot(path=os.environ["SHOT"], type="jpeg", quality=60)
            page.wait_for_function("document.querySelector('#JellyDubConfigPage:not(.hide) .jdTakes audio').readyState > 0")
            self.assertFalse(p.locator(".jdHearStop").is_visible())
            p.locator("button[type=submit]").click()
            until("the settings to be saved", lambda: call("GET", f"/Plugins/{PLUGIN_ID}/Configuration", token=self.token)["Expressiveness"] == 0.85, 20)
            self.assertEqual(call("GET", f"/Plugins/{PLUGIN_ID}/Configuration", token=self.token)["PythonPath"], "/fake/python")
            self.assertEqual([e for e in errors if "jellydub" in e.lower() or "jd" in e], [])
            browser.close()

    def test_5_a_real_dub(self):
        self.api("POST", f"Items/{self.episode['Id']}/Dub")
        until("the dub", lambda: any(j["State"] == "Done" for j in self.api("GET", "Status")))
        until("Jellyfin to list the new track", lambda: any(
            s.get("Language") == "eng" and s["Type"] == "Audio" for s in call("GET", f"/Items/{self.episode['Id']}?userId={self.user}", token=self.token)["MediaStreams"]))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--make-media"]:
        make_media(sys.argv[2])
    else:
        unittest.main()
