"""Things that have to agree across the C#, the settings page, the worker and the installer, and fail silently when they don't."""
import json
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN = os.path.join(ROOT, "Jellyfin.Plugin.JellyDub")


def read(*p):
    with open(os.path.join(*p), encoding="utf-8") as f:
        return f.read()


class Consistency(unittest.TestCase):
    config = read(PLUGIN, "Configuration", "PluginConfiguration.cs")
    page = read(PLUGIN, "Configuration", "configPage.html")
    runner = read(PLUGIN, "Services", "WorkerRunner.cs")
    worker = read(PLUGIN, "Worker", "jellydub.py")
    tuning = json.loads(read(PLUGIN, "Configuration", "tuning.json"))
    props = dict(re.findall(r"public \w+ (\w+) \{ get; set; \} = (.+?);", config))

    def test_sliders_match_the_settings_and_reach_the_worker(self):
        groups = {g["id"] for g in self.tuning["groups"]}
        for d in self.tuning["sliders"]:
            with self.subTest(d["key"]):
                self.assertEqual(float(self.props[d["key"]]), d["default"])
                self.assertTrue(d["min"] <= d["default"] <= d["max"] and d["group"] in groups)
                steps = (d["default"] - d["min"]) / d["step"]
                self.assertAlmostEqual(steps, round(steps), places=6)
                if "arg" in d:
                    self.assertRegex(self.runner, re.escape(f'"{d["arg"]}"') + r"(\); a\.Add\(|, -?)c\." + d["key"] + r"\b")
                    self.assertIn(f'add_argument("{d["arg"]}"', self.worker)
                if "offSwitch" in d:
                    self.assertIn(d["offSwitch"], self.props)

    def test_worker_defaults_match_the_sliders(self):
        for d in self.tuning["sliders"]:
            m = re.search(re.escape(f'add_argument("{d.get("arg")}"') + r".*?default=([-\d.]+)[,)]", self.worker, re.S) if "arg" in d else None
            if m and d["key"] != "AudioBitrate":
                with self.subTest(d["key"]):
                    self.assertEqual(float(m.group(1)), d["default"])

    def test_presets_use_real_sliders_in_range(self):
        sound = {g["id"] for g in self.tuning["groups"] if g["sound"]}
        dials = {d["key"]: d for d in self.tuning["sliders"] if d["group"] in sound}
        for p in self.tuning["presets"]:
            for k, v in p["values"].items():
                with self.subTest(p["id"] + " " + k):
                    self.assertTrue(dials[k]["min"] <= v <= dials[k]["max"])

    def test_settings_page_covers_every_setting(self):
        lists = " ".join(re.findall(r"const (?:text|bool)Fields = \[(.*?)\];", self.page, re.S))
        fields = re.findall(r"'(\w+)'", lists)
        ids = re.findall(r'id="(\w+)"', self.page)
        self.assertEqual([f for f in fields if ids.count(f) != 1], [])
        self.assertEqual([f for f in fields if f not in self.props], [])
        drawn = {d["key"] for d in self.tuning["sliders"]} | {d.get("offSwitch") for d in self.tuning["sliders"]}
        self.assertEqual(sorted(set(self.props) - set(fields) - drawn), [])

    def test_runner_options_exist_in_the_worker(self):
        for arg in re.findall(r'"(--[a-z-]+)"', self.runner):
            self.assertIn(f'"{arg}"', self.worker, arg)

    def test_versions_agree(self):
        v = re.search(r"<AssemblyVersion>(.+?)<", read(PLUGIN, "Jellyfin.Plugin.JellyDub.csproj")).group(1)
        self.assertIn(f"<FileVersion>{v}<", read(PLUGIN, "Jellyfin.Plugin.JellyDub.csproj"))
        self.assertIn(f'version: "{v}"', read(ROOT, "build.yaml"))
        short = v.removesuffix(".0.0")
        self.assertIn(f'__version__ = "{short}"', self.worker)
        self.assertIn(f"- **{short}**:", read(ROOT, "README.md"))
        self.assertIn(f'"{v}":', read(ROOT, "make-manifest.sh"))


if __name__ == "__main__":
    unittest.main()
