"""Worker tests: real ffmpeg, a made-up episode, a stand-in voice (a tone) and a stand-in language model.
Run:  python3 -m unittest discover -s tests     (needs numpy and ffmpeg)"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKER_DIR = os.path.join(ROOT, "Jellyfin.Plugin.JellyDub", "Worker")
WORKER = os.path.join(WORKER_DIR, "jellydub.py")
sys.path.insert(0, WORKER_DIR)
import jellydub as J  # noqa: E402


class FakeModel(BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        system, user = (m["content"] for m in body["messages"])
        if "preparing to adapt" in system:
            kind, out = "brief", {"summary": "A greeting.", "characters": [{"name": "Tanaka", "notes": "kind"}],
                                  "terms": [{"term": "Tanaka", "say": "tah-NAH-kah"}]}
        else:
            lines = json.loads(user[user.index("Lines:\n") + 7:])
            if "director" in system:
                kind, out = "direct", [{"id": d["id"], "style": "normal", "stress": ["number"]} for d in lines]
            else:
                kind, out = "adapt", [{"id": d["id"], "text": d["text"]} for d in lines]
                self.seen.append(("max", [d["max"] for d in lines]))
        self.seen.append((kind, body["temperature"], system))
        data = json.dumps({"choices": [{"message": {"content": json.dumps(out)}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class WorkerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="jdtest-")
        ass = ["[Script Info]", "ScriptType: v4.00+", "[V4+ Styles]", "Format: Name, Fontname", "Style: Default,Arial",
               "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
        for i in range(14):
            s = 1 + i * 4
            ass.append(f"Dialogue: 0,0:00:{s:05.2f},0:00:{s + 3:05.2f},Default,,0,0,0,,Line number {i}, Tanaka!")
        with open(os.path.join(cls.dir, "s.ass"), "w") as f:
            f.write("\n".join(ass) + "\n")
        cls.ep = os.path.join(cls.dir, "ep.mkv")
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=64x36:d=60:r=5",
                        "-f", "lavfi", "-i", "sine=frequency=100:duration=60", "-i", os.path.join(cls.dir, "s.ass"),
                        "-map", "0:v", "-map", "1:a", "-map", "2:0", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                        "-c:s", "ass", "-metadata:s:a:0", "language=jpn", "-metadata:s:s:0", "language=eng", cls.ep], check=True)
        cls.server = HTTPServer(("127.0.0.1", 0), FakeModel)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.llm = ["--llm-rewrite", "--llm-direct", "--llm-model", "m",
                   "--llm-url", f"http://127.0.0.1:{cls.server.server_port}"]
        cls.base = cls.render()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.dir, ignore_errors=True)

    n = 0

    @classmethod
    def run_worker(cls, *args, out=None):
        WorkerTest.n += 1
        out = out or os.path.join(cls.dir, f"o{WorkerTest.n}.mka")
        r = subprocess.run([sys.executable, WORKER, "--input", cls.ep, "--output", out, "--tts", "fake", "--no-cast",
                            "--script-from", "subtitles", "--work-dir", os.path.join(cls.dir, "work"), *args],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True)
        return r, out

    @classmethod
    def render(cls, *args):
        r, out = cls.run_worker(*args)
        assert r.returncode == 0, r.stderr[-1500:]
        return J.decode_mono(out)

    @staticmethod
    def level(x, freq, a, b):
        """dB of one frequency between two times. The dub voice is 330 Hz, the soundtrack 100 Hz."""
        y = x[int(a * J.SR):int(b * J.SR)]
        t = np.arange(len(y)) / J.SR
        return 20 * np.log10(2 * abs(np.mean(y * np.exp(-2j * np.pi * freq * t))) + 1e-9)

    @staticmethod
    def first_voice(x):
        n = int(0.02 * J.SR)
        t = np.arange(n) / J.SR
        for k in range(len(x) // n):
            if 2 * abs(np.mean(x[k * n:(k + 1) * n] * np.exp(-2j * np.pi * 330 * t))) > 0.03:
                return k * 0.02
        return None

    def test_dub_volume(self):
        d = self.level(self.render("--dub-gain-db", "-6"), 330, 1.3, 1.9) - self.level(self.base, 330, 1.3, 1.9)
        self.assertAlmostEqual(d, -6, delta=1)

    def test_music_volume(self):
        d = self.level(self.render("--bg-trim-db", "-10"), 100, 0.2, 0.8) - self.level(self.base, 100, 0.2, 0.8)
        self.assertAlmostEqual(d, -10, delta=1)

    def test_voice_timing(self):
        self.assertAlmostEqual(self.first_voice(self.base), 1.0, delta=0.06)
        self.assertAlmostEqual(self.first_voice(self.render("--offset-ms", "400")), 1.4, delta=0.06)
        self.assertAlmostEqual(self.first_voice(self.render("--offset-ms", "-400")), 0.6, delta=0.06)

    def test_pace(self):
        def spoken(x):
            return sum(self.level(x, 330, t, t + 0.05) > -35 for t in np.arange(1.0, 4.9, 0.05)) * 0.05
        self.assertAlmostEqual(spoken(self.render("--pace", "1.3")) / spoken(self.base), 1 / 1.3, delta=0.12)

    def test_duck_with_removed_voices(self):
        """The dip only happens while someone speaks."""
        def mix(duck):
            t = np.arange(8 * J.SR) / J.SR
            bg, dub = 0.1 * np.sin(2 * np.pi * 100 * t), 0.3 * np.sin(2 * np.pi * 330 * t) * (t < 4)
            p = [os.path.join(self.dir, n) for n in ("bg.wav", "dub.wav", f"duck{duck}.mka")]
            J.write_wav(p[0], bg.astype(np.float32))
            J.write_wav(p[1], dub.astype(np.float32))
            a = type("A", (), dict(bg_gain_db=None, bg_trim_db=0, no_blend=False, room=0.5, duck=duck, dub_gain_db=0,
                                   bitrate="160k", track_title="t"))
            J.final_mix(p[0], p[1], p[2], a, separated=True)
            x = J.decode_mono(p[2])
            self.assertAlmostEqual(len(x) / J.SR, 8, delta=0.05)
            return self.level(x, 100, 1, 3.5), self.level(x, 100, 6, 7.5)
        speech0, after0 = mix(0)
        speech1, after1 = mix(0.8)
        self.assertAlmostEqual(speech0, after0, delta=0.7)
        self.assertLess(speech1, speech0 - 5)
        self.assertAlmostEqual(after1, after0, delta=0.7)

    def test_nothing_is_cut_off_the_end(self):
        self.assertAlmostEqual(len(self.base) / J.SR, 60, delta=0.1)

    def test_room_tone_off_changes_nothing_but_the_echo(self):
        self.assertAlmostEqual(self.level(self.render("--room", "0"), 100, 0.2, 0.8), self.level(self.base, 100, 0.2, 0.8), delta=0.5)

    def test_emphasis_amount(self):
        def buzz(f, dur, amp):
            t = np.arange(int(dur * J.SR)) / J.SR
            return amp * sum(np.sin(2 * np.pi * f * k * t) / k for k in range(1, 6)) * 0.4
        clip = np.concatenate([buzz(120, 1, .1), buzz(120, .3, .16), buzz(120, 1, .1), buzz(120, .3, .3), buzz(120, .5, .1)])
        found = [len(J.analyze_delivery(clip.astype(np.float32), amount=a)["peaks"]) for a in (0.05, 0.5, 0.95)]
        self.assertEqual(found, sorted(found))
        self.assertLess(found[0], found[2])

    def test_rewriting_dials(self):
        def go(*a):
            FakeModel.seen.clear()
            self.render(*self.llm, *a)
            adapt = next(s for s in FakeModel.seen if s[0] == "adapt")
            return adapt[1], adapt[2], next(s for s in FakeModel.seen if s[0] == "max")[1][0]
        temp, _, room = go()
        self.assertEqual(temp, 0.3)                                      # unchanged from 2.1
        self.assertIn(room, (50, 51))                                    # 17 a second for 3 seconds
        temp, system, room = go("--rewrite-freedom", "0.05", "--chars-per-second", "12")
        self.assertTrue(temp < 0.2 and "Stay as close" in system and room in (35, 36))
        temp, system, _ = go("--rewrite-freedom", "0.9")
        self.assertTrue(temp > 0.6 and "Adapt freely" in system)

    def test_preview_clip_and_cache(self):
        cache, out = os.path.join(self.dir, "cache"), os.path.join(self.dir, "p.m4a")
        clip = ["--clip-start", "20", "--clip-seconds", "12", "--cache-dir", cache, *self.llm]
        FakeModel.seen.clear()
        r, _ = self.run_worker(*clip, out=out)
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])
        self.assertAlmostEqual(J.media_duration(out), 12, delta=0.2)
        self.assertAlmostEqual(self.first_voice(J.decode_mono(out)), 1.0, delta=0.1)   # line at 21 s
        self.assertTrue(FakeModel.seen)
        FakeModel.seen.clear()
        r, _ = self.run_worker(*clip, "--dub-gain-db", "-3", out=out)                   # only the mix changed
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])
        self.assertIn("Reusing the script", r.stderr)
        self.assertEqual(FakeModel.seen, [])
        r, _ = self.run_worker(*clip, "--rewrite-freedom", "0.9", out=out)              # the script changed
        self.assertTrue(any(s[0] == "adapt" for s in FakeModel.seen))
        for start in ("0", "4", "8", "12"):
            self.run_worker("--clip-start", start, "--clip-seconds", "8", "--cache-dir", cache, out=out)
            time.sleep(0.02)
        self.assertEqual(len(os.listdir(cache)), J.Cache.KEEP)

    def test_preview_where_nobody_speaks(self):
        r, _ = self.run_worker("--clip-start", "58", "--clip-seconds", "2")
        self.assertEqual(r.returncode, 1)
        self.assertIn("nobody speaks in this part", r.stderr)

    def test_failures_are_reported(self):
        r, out = self.run_worker("--llm-rewrite", "--llm-url", "http://127.0.0.1:1", "--llm-model", "m")
        self.assertEqual(r.returncode, 1)
        self.assertIn("can't reach the language model", r.stderr)
        self.assertFalse(os.path.exists(out))

    def test_out_of_range_dials_are_clamped(self):
        self.assertTrue(len(self.render("--pace", "0", "--max-speedup", "0.1")))

    def test_pronunciation_and_stress_text(self):
        seg = J.Segment(0, 3, "Gojo shouted at Tanaka.", style="question")
        pron = J.Pronouncer("Tanaka = tah-NAH-kah", [("Gojo", "GO-jo")])
        plan = {"stress": {1: 2}, "pauses": {0}}
        self.assertEqual(J.render_spoken(seg, plan, "markup", pron), "GO-jo, [shouted](+2) at tah-NAH-kah?")
        self.assertEqual(J.render_spoken(seg, plan, "none", pron), "GO-jo, shouted at tah-NAH-kah?")


if __name__ == "__main__":
    unittest.main()
