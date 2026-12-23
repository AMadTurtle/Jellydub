"""Tests for the installer's decisions and its setup screen (the screen ones need tmux)."""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "setup"))
import jellydub_setup as S  # noqa: E402


def server(gpu="Quadro RTX 4000", vram=8.0, free=500, installed=(), libraries=("Anime", "Movies")):
    return {"gpu": gpu, "vram": vram, "cuda_arch": "7.5", "driver": "", "root": "/opt/jellydub", "data": "/var/lib/jellyfin", "free": free,
            "installed": list(installed), "libraries": list(libraries)}


NO_GPU = dict(gpu="", vram=0.0)


def choose(args="", hw=None, config=None, last=None):
    hw = hw or server()
    a = S.options(shlex.split(args))
    c = S.initial_choices(hw, config or {}, last)
    S.apply_options(c, a, hw)
    c["run"] = {"SOUND_ONLY": int(a.sound_only)}
    return c, hw


def saved(args="", hw=None, config=None, last=None):
    c, hw = choose(args, hw, config, last)
    return {k: S.fmt(v) for k, v in S.settings(c, hw, config or {}).items()}


class Decisions(unittest.TestCase):
    def test_a_fresh_install_suits_the_hardware(self):
        self.assertEqual(S.quality_of(choose()[0]), 2)                                      # 8 GB: Great
        self.assertEqual(S.quality_of(choose(hw=server(vram=4))[0]), 1)
        self.assertEqual(S.quality_of(choose(hw=server(**NO_GPU))[0]), 0)
        self.assertEqual(choose(hw=server(libraries=("Kids", "Anime Shows")))[0]["libraries"], "Anime Shows")

    def test_running_again_changes_no_settings(self):
        """Whatever is set in Jellyfin survives an update, including values between slider steps."""
        for config in (
            {"TtsEngine": "speaches", "WhisperModel": "large-v3", "SeparateVocals": "true", "CastVoices": "true", "TranscribeWith": "speaches",
             "SpeachesUrl": "http://127.0.0.1:8011", "Expressiveness": "0.83", "Device": "auto", "Libraries": "Anime", "Voice": "am_adam",
             "LlmBackend": "ollama", "LlmModel": "llama3.1:8b", "ScriptFrom": "subtitles", "SpeachesTtsModel": "x/y",
             "SpeachesSttModel": "Systran/faster-whisper-large-v3"},
            {"TtsEngine": "kokoro", "WhisperModel": "medium", "BlendVoices": "false", "MatchEmphasis": "false", "LlmBackend": "custom",
             "LlmUrl": "http://10.0.0.5:9000", "LlmModel": "big", "SpeachesUrl": "http://10.0.0.6:8000", "TranscribeWith": "speaches",
             "SeparateVocals": "false", "CastVoices": "false", "Device": "cuda", "Libraries": "", "ScriptFrom": "whisper"},
        ):
            new = saved(config=config)
            for k, v in config.items():
                if k in new:
                    self.assertTrue(new[k] == v or S.same_number(new[k], float(v)) if re.match(r"^[\d.]+$", v) else new[k] == v, (k, v, new[k]))

    def test_someone_elses_servers_are_left_alone(self):
        config = {"LlmBackend": "ollama", "LlmUrl": "http://10.0.0.5:11434", "SpeachesUrl": "http://10.0.0.6:8000", "TranscribeWith": "speaches"}
        c, hw = choose(config=config)
        p = S.plan(c, hw)
        self.assertFalse(p["parts"]["ollama"] or p["parts"]["speaches"])
        self.assertNotIn("SpeachesUrl", saved(config=config))

    def test_chatterbox_survives_adding_speaches(self):
        """Before 2.2, --with-speaches silently replaced Chatterbox with Speaches' stock voices."""
        s = saved("--apply-recommended --with-speaches --with-ollama", config={"TtsEngine": "speaches", "WhisperModel": "large-v3"})
        self.assertEqual((s["TtsEngine"], s["TranscribeWith"], s["LlmBackend"]), ("chatterbox", "speaches", "ollama"))

    def test_a_gpu_that_shows_up_later_gets_used(self):
        config = {"Device": "cpu", "TtsEngine": "kokoro"}
        self.assertEqual(saved(config=config, last={"hw": {"gpu": ""}})["Device"], "cuda")
        self.assertEqual(saved(config=config, last={"hw": {"gpu": "RTX"}})["Device"], "cpu")          # chosen on purpose
        self.assertEqual(saved("--gpu", config=config, last={"hw": {"gpu": "RTX"}})["Device"], "cuda")

    def test_what_gets_installed(self):
        def parts(args, **kw):
            c, hw = choose(args, **kw)
            p = S.plan(c, hw)
            return {k for k, v in p["parts"].items() if v}, p
        self.assertEqual(parts("--quality quick")[0], {"main", "dotnet"})
        self.assertEqual(parts("--quality good")[0], {"main", "voice", "dotnet"})
        self.assertIn("speaker detection", parts("--quality good")[1]["models"])
        self.assertEqual(parts("--quality best")[0], {"main", "voice", "ollama", "dotnet"})
        self.assertIn("speaches", parts("--engine speaches")[0])
        self.assertIn("piper", parts("--engine piper")[1]["models"])
        everything = [*S.SIZES, *S.MODEL_SIZES]
        self.assertEqual(parts("--quality best", hw=server(installed=everything))[1]["download"], 0)

    def test_warnings(self):
        w = lambda args="", **kw: " ".join(S.plan(*choose(args, **kw))["warnings"])
        self.assertIn("Not enough disk", w(hw=server(free=5)))
        self.assertIn("hours per episode", w("--engine chatterbox", hw=server(**NO_GPU)))
        self.assertIn("doesn't fit", w("--llm-model qwen2.5:14b-instruct"))
        self.assertEqual(w("--quality best"), "")
        self.assertIn("Cloning works poorly", w("--no-demucs"))

    def test_sliders_and_presets(self):
        s = saved("--preset action --set voicepace=1.1 --set RoomTone=0")
        self.assertEqual((s["Expressiveness"], s["VoicePace"], s["RoomTone"], s["BlendVoices"]), ("0.85", "1.1", "0", "false"))
        self.assertEqual(saved("--set RoomTone=0.4", config={"BlendVoices": "false"})["BlendVoices"], "true")
        for bad in ("--set Nope=1", "--set VoicePace=9", "--set VoicePace=x", "--whisper-model turbo", "--speaches-port 99999", "--wat"):
            with self.assertRaises(SystemExit), open(os.devnull, "w") as null:
                err, sys.stderr = sys.stderr, null
                try:
                    S.options(shlex.split(bad))
                finally:
                    sys.stderr = err

    def test_sound_only_touches_only_the_sliders(self):
        s = saved("--sound-only --set DubVolume=2", config={"TtsEngine": "kokoro"})
        self.assertEqual(set(s) - set(S.DIALS), {"BlendVoices", "MatchEmphasis"})

    def test_settings_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "configurations", "x.xml")
            S.write_settings(path, {"A": True, "B": 0.30000000000000004, "C": "a\nb & <c>"})
            self.assertEqual(S.read_config(path), {"A": "true", "B": "0.3", "C": "a\nb & <c>"})
            os.chmod(path, 0o600)
            ET.parse(path)
            self.assertEqual(S.write_settings(path, {"A": True, "B": 0.3}), [])
            self.assertEqual(S.write_settings(path, {"A": False}), ["A"])
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual(S.read_config(path)["C"], "a\nb & <c>")

    def test_shell_values_are_quoted(self):
        c, hw = choose("--llm-model 'x; touch /tmp/pwned'")
        self.assertIn("LLM_MODEL='x; touch /tmp/pwned'", S.shell_vars(c, hw))


@unittest.skipUnless(shutil.which("tmux"), "needs tmux")
class SetupScreen(unittest.TestCase):
    """Drives the real screen in a real terminal."""

    def start(self, cols=60, rows=24, args="", config=None):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        os.makedirs(os.path.join(self.dir, "data", "root", "default", "Anime"))
        conf = os.path.join(self.dir, "c.xml")
        if config:
            S.write_settings(conf, config)
        self.answers = os.path.join(self.dir, "answers.json")
        self.name = "jd" + os.path.basename(self.dir)
        cmd = f"LC_ALL=C.UTF-8 {sys.executable} {ROOT}/setup/jellydub_setup.py choose {self.answers} {self.dir}/data {conf} {args}; echo EXIT $?; sleep 60"
        subprocess.run(["tmux", "-u", "new-session", "-d", "-s", self.name, "-x", str(cols), "-y", str(rows), cmd], check=True)
        self.addCleanup(subprocess.run, ["tmux", "kill-session", "-t", self.name], capture_output=True)
        return self.wait("JellyDub" if cols >= 38 else "Make this")

    def see(self):
        return subprocess.run(["tmux", "capture-pane", "-p", "-t", self.name], capture_output=True, text=True).stdout

    def wait(self, text):
        for _ in range(100):
            if text in self.see():
                return self.see()
            time.sleep(0.05)
        self.fail(f"{text!r} never showed up:\n{self.see()}")

    def keys(self, *keys):
        for k in keys:
            subprocess.run(["tmux", "send-keys", "-t", self.name, k], check=True)
            time.sleep(0.06)
        return self.see()

    def result(self):
        self.wait("EXIT 0")
        with open(self.answers) as f:
            return json.load(f)["choices"]

    def test_all_the_way_through(self):
        self.start()
        self.keys("Right", "Right", "Right", "Right")                                         # quality: Best
        self.assertRegex(self.see(), r"Quality +Best")
        self.keys("Tab", "Right", "Down", "Right", "Right")                                   # sound: Action, then dub voices +2
        self.assertRegex(self.see(), r"Preset +Custom")
        self.assertRegex(self.see(), r"Dub voices +3 dB")
        self.keys("Tab")
        review = self.wait("What will be there")
        self.assertIn("[ Install ]", review)
        self.assertLess(review.index("media you legally own"), review.index("[ Install ]"))
        self.assertIn("stops anything", self.keys(*["Down"] * 12))                           # the rest can be scrolled to
        self.keys(*["Up"] * 12)
        self.keys("Enter")
        c = self.result()
        self.assertEqual((c["llm"], c["dials"]["DubVolume"], c["dials"]["Expressiveness"]), ("qwen2.5:7b-instruct", 3, 0.85))

    def test_libraries_can_be_typed(self):
        self.start(rows=40)
        self.keys(*["Down"] * 8)
        self.assertIn("Found: Anime.", self.see())
        self.keys("Enter")
        self.keys(*["BSpace"] * 5, "K", "i", "d", "s", ",", "Space", "é", "Enter")
        self.assertRegex(self.see(), r"Libraries to dub +Kids, é")

    def test_quitting_changes_nothing(self):
        self.start()
        self.keys("Right", "q")
        self.assertIn("Nothing was changed", self.wait("EXIT 3"))
        self.assertFalse(os.path.exists(self.answers))

    def test_every_size_draws(self):
        for cols, rows in ((38, 14), (45, 20), (80, 24), (140, 50), (20, 8)):
            self.start(cols, rows)
            seen = self.keys("Tab", *["Down"] * 25, "Tab", "Tab", *["Down"] * 12)
            self.assertNotIn("Traceback", seen)
            self.assertNotIn("EXIT", seen)

    def test_sound_only(self):
        self.start(config={"TtsEngine": "kokoro"}, args="--sound-only")
        self.keys("Down", "Right", *["Down"] * 30)
        self.assertIn("Save these", self.see())
        self.keys("Enter")
        self.assertEqual(self.result()["dials"]["DubVolume"], 1)


if __name__ == "__main__":
    unittest.main()
