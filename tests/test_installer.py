"""Rehearses install-ubuntu.sh from start to finish with stand-ins for downloads and services. The installer, its settings,
the build steps' order and the test dubs are real; apt, curl, git, uv, dotnet, systemctl and Ollama are not.
It writes to /opt/jellydub, /etc/systemd and /var/lib/jellyfin, so it only runs as root with JELLYDUB_SANDBOX=1, on a
throwaway machine."""
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "setup"))
import jellydub_setup as S  # noqa: E402

DATA, OPT = "/var/lib/jellyfin", "/opt/jellydub"
CONF = DATA + "/plugins/configurations/Jellyfin.Plugin.JellyDub.xml"
SPEACHES_UNIT = "/etc/systemd/system/jellydub-speaches.service"

VENV_PYTHON = r"""#!/bin/bash
# Stands in for a virtual environment's Python: runs the real worker with its test voice, and shrugs at the rest.
echo "PY $0 $*" >> $CALLS
if [[ "$1" == */jellydub.py ]]; then
  a=("$@"); for i in "${!a[@]}"; do [[ "${a[i]}" == --tts ]] && { echo "TTS ${a[i+1]}" >> $CALLS; a[i+1]=fake; }; done
  exec $REALPY "${a[@]}" --no-cast
fi
[[ "$1" == - ]] && cat > /dev/null
exit 0
"""
STUBS = {
    "python3": r"""#!/bin/bash
if [[ "$1 $2" == "-m venv" ]]; then
  mkdir -p "$3/bin"; printf '#!/bin/bash\nexit 0\n' > "$3/bin/pip"; cp $STUBS/uv "$3/bin/uv"; chmod +x "$3"/bin/*; exit 0
fi
exec $REALPY "$@"
""",
    "uv": r"""#!/bin/bash
echo "uv $*" >> $CALLS
echo "Resolved packages for: $*"
case "$1" in
  python) mkdir -p "$UV_PYTHON_INSTALL_DIR" ;;
  venv) d="${@: -1}"; mkdir -p "$d/bin"; cp $STUBS/venv-python "$d/bin/python" ;;
  sync) mkdir -p "$UV_PROJECT_ENVIRONMENT/bin" "$UV_PROJECT_ENVIRONMENT/lib"; touch "$UV_PROJECT_ENVIRONMENT/bin/python" ;;
esac
[[ -n "$FAIL_ON" && "$*" == *"$FAIL_ON"* ]] && { echo "error: the network is down"; exit 1; }
[[ -n "$HANG_ON" && "$*" == *"$HANG_ON"* ]] && sleep 300
exit 0
""",
    "venv-python": VENV_PYTHON,
    "apt-get": '#!/bin/bash\necho "apt-get $*" >> $CALLS\n[[ "$*" == *install* ]] && touch $STUBS/.apt\nexit 0\n',
    "dpkg-query": r"""#!/bin/bash
[[ "$*" == *jellyfin-server* ]] && { echo -n "12.4+ubu2604"; exit 0; }
[[ -f $STUBS/.apt ]] && echo -n "install ok installed"
""",
    "systemctl": '#!/bin/bash\necho "systemctl $*" >> $CALLS\nexit 0\n',
    "journalctl": "#!/bin/bash\nexit 0\n",
    "nvidia-smi": '#!/bin/bash\n[[ -n "$NO_GPU" ]] && exit 9\n[[ "$*" == *-L* ]] && echo "GPU 0: Test"\nif [[ "$*" == *memory.total* ]]; then echo "Test GPU, 8192, 7.5, 580"; elif [[ "$*" == *gpu=name* ]]; then echo "Test GPU"; fi\nexit 0\n',
    "lspci": "#!/bin/bash\nexit 0\n",
    "git": '#!/bin/bash\necho "git $*" >> $CALLS\n[[ "$1" == clone ]] && mkdir -p "${@: -1}/.git"\nexit 0\n',
    "curl": r"""#!/bin/bash
echo "curl $*" >> $CALLS
out=; for ((i=1; i<=$#; i++)); do [[ "${!i}" == -o ]] && { j=$((i+1)); out="${!j}"; }; done
[[ "$*" == *http_code* ]] && echo -n 200
if [[ "$*" == *dotnet-install.sh* ]]; then
  printf '#!/bin/bash\nmkdir -p "$4"; cp %s/dotnet "$4/dotnet"\n' $STUBS > "$out"
elif [[ -n "$out" && "$out" != /dev/null ]]; then echo stub > "$out"; fi
exit 0
""",
    "dotnet": r"""#!/bin/bash
echo "dotnet $*" >> $CALLS
[[ "$1" == --list-sdks ]] && echo "10.0.100 [/x]"
if [[ "$1" == publish ]]; then for ((i=1; i<=$#; i++)); do [[ "${!i}" == -o ]] && { j=$((i+1)); mkdir -p "${!j}"; echo dll > "${!j}/Jellyfin.Plugin.JellyDub.dll"; }; done; fi
exit 0
""",
}


@unittest.skipUnless(os.environ.get("JELLYDUB_SANDBOX") and os.geteuid() == 0, "changes system folders; needs root and JELLYDUB_SANDBOX=1")
class Installer(unittest.TestCase):
    def setUp(self):
        subprocess.run("id jellyfin >/dev/null 2>&1 || useradd -r jellyfin", shell=True, check=True)
        self.wipe()
        self.addCleanup(self.wipe)
        os.makedirs(DATA + "/root/default/Anime")
        os.makedirs(DATA + "/plugins")
        self.stubs = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.stubs, True)
        os.chmod(self.stubs, 0o755)
        for name, text in STUBS.items():
            with open(os.path.join(self.stubs, name), "w") as f:
                f.write(text)
            os.chmod(f.name, 0o755)
        self.calls = os.path.join(self.stubs, "calls")
        open(self.calls, "w").close()
        os.chmod(self.calls, 0o666)                       # the test dubs run as the jellyfin user
        self.env = {**os.environ, "PATH": self.stubs + ":" + os.environ["PATH"], "STUBS": self.stubs, "CALLS": self.calls,
                    "REALPY": sys.executable, "FAIL_ON": "", "HANG_ON": "", "NO_GPU": ""}

    @staticmethod
    def wipe():
        for d in (DATA, OPT):
            shutil.rmtree(d, ignore_errors=True)
        for f in (SPEACHES_UNIT, "/usr/local/bin/jellydub", "/etc/systemd/system/jellyfin.service.d/jellydub.conf",
                  "/etc/systemd/system/ollama.service.d/jellydub.conf"):
            if os.path.exists(f):
                os.remove(f)

    def add_ollama(self):
        path = os.path.join(self.stubs, "ollama")
        with open(path, "w") as f:
            f.write('#!/bin/bash\necho "ollama $*" >> $CALLS\n')
        os.chmod(path, 0o755)

    def install(self, *args, ok=True, script=ROOT + "/install-ubuntu.sh", **env):
        open(self.calls, "w").close()
        r = subprocess.run([script, *args], env={**self.env, **env}, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300)
        with open("/var/log/jellydub-install.log") as f:
            log = f.read()
        self.assertEqual(r.returncode == 0, ok, r.stdout + r.stderr + log[-3000:])
        with open(self.calls) as f:
            self.did = f.read()
        return r.stdout + r.stderr

    def steps(self, text):
        return re.findall(r"✓ (.+?) \(took", text)

    def test_first_run_then_again_then_changes(self):
        text = self.install("-y")
        self.assertIn("media you legally own", text)
        # It shows what it finds, what it's doing, and what the tools it runs are saying.
        for shown in ("Jellyfin 12.4.0", "GPU: Test GPU", "[2/8] Speech recognition and mixing", "→ PyTorch", "Resolved packages for: pip install",
                      "→ a short test dub with Chatterbox", "Settings changed: "):
            self.assertIn(shown, text)
        everything = self.steps(text)
        self.assertEqual(everything, ["System packages", "Speech recognition and mixing", "Voice cloning and speaker detection",
                                      "Downloading the models", "Building the plugin", "Saving your settings", "Trying it out", "Restarting Jellyfin"])
        c = S.read_config(CONF)
        self.assertEqual((c["TtsEngine"], c["WhisperModel"], c["Device"], c["Libraries"], c["ScriptFrom"]), ("chatterbox", "large-v3", "cuda", "Anime", "auto"))
        self.assertEqual(re.findall("TTS (.+)", self.did), ["kokoro", "chatterbox"])                 # real test dubs were made
        self.assertGreater(os.path.getsize(OPT + "/sample.mka"), 1000)
        version = re.search(r"<AssemblyVersion>(.+?)<", open(ROOT + "/Jellyfin.Plugin.JellyDub/Jellyfin.Plugin.JellyDub.csproj").read()).group(1)
        self.assertTrue(os.path.isfile(f"{DATA}/plugins/JellyDub_{version}/Jellyfin.Plugin.JellyDub.dll"))
        self.assertEqual(shutil.which("jellydub"), "/usr/local/bin/jellydub")

        # Running it again does next to nothing and keeps what was changed in Jellyfin.
        S.write_settings(CONF, {"Expressiveness": 0.77, "TrackTitle": "Mine"})
        text = self.install("-y")
        self.assertEqual(self.steps(text), ["Saving your settings", "Restarting Jellyfin"])
        self.assertIn("Already here, so skipped:\n  ✓ System packages\n  ✓ Speech recognition and mixing", text)
        c = S.read_config(CONF)
        self.assertEqual((c["Expressiveness"], c["TrackTitle"]), ("0.77", "Mine"))
        self.assertNotIn("uv ", self.did)

        # Changing one thing installs that thing. Run from the copy the installer kept.
        self.assertEqual(self.steps(self.install("setup", "-y", "--whisper-model", "medium", script="/usr/local/bin/jellydub")),
                         ["Downloading the models", "Saving your settings", "Trying it out", "Restarting Jellyfin"])
        self.assertEqual(S.read_config(CONF)["WhisperModel"], "medium")

        # Sliders only.
        self.assertEqual(self.steps(self.install("sound", "-y", "--preset", "clear", script="/usr/local/bin/jellydub")),
                         ["Saving the sound settings", "Restarting Jellyfin"])
        self.assertEqual((S.read_config(CONF)["DubVolume"], S.read_config(CONF)["WhisperModel"]), ("3", "medium"))
        self.assertIn("Building the plugin", self.install("-y", "--repair", "--skip-tests"))

    def test_speaches_and_language_model(self):
        self.add_ollama()
        with self.assertRaises(AssertionError):                                                      # the stand-in Ollama can't answer
            self.install("-y", "--with-speaches", "--llm-model", "qwen2.5:3b-instruct")
        steps = self.steps(self.install("-y", "--skip-tests"))
        self.assertEqual(steps, ["Saving your settings", "Restarting Jellyfin"])                      # remembered from the first try
        with open(SPEACHES_UNIT) as f:
            self.assertIn("--host 127.0.0.1 --port 8010", f.read())
        c = S.read_config(CONF)
        self.assertEqual((c["TranscribeWith"], c["SpeachesUrl"], c["LlmBackend"], c["LlmModel"], c["TtsEngine"]),
                         ("speaches", "http://127.0.0.1:8010", "ollama", "qwen2.5:3b-instruct", "chatterbox"))

    def test_without_a_gpu(self):
        self.install("-y", NO_GPU="1")
        self.assertIn("whl/cpu", self.did)
        self.assertNotIn("nvidia-cublas", self.did)
        self.assertFalse(os.path.exists(OPT + "/venv-voice"))
        self.assertEqual(S.read_config(CONF)["TtsEngine"], "kokoro")

    def test_a_failure_says_why_and_the_next_run_carries_on(self):
        text = self.install("-y", ok=False, FAIL_ON="chatterbox-tts")
        self.assertIn("Chatterbox wouldn't install.", text)
        self.assertIn("the network is down", text)
        self.assertNotIn("Stopped unexpectedly", text)
        self.assertNotIn("Speech recognition and mixing", self.steps(self.install("-y")))

    def test_stopping_it_stops_everything(self):
        p = subprocess.Popen([ROOT + "/install-ubuntu.sh", "-y"], env={**self.env, "HANG_ON": "chatterbox-tts"}, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for _ in range(200):
            if os.path.exists(self.calls) and "chatterbox-tts" in open(self.calls).read():
                break
            time.sleep(0.1)
        p.send_signal(signal.SIGTERM)
        self.assertIn("Run it again to carry on", p.communicate(timeout=10)[0])
        time.sleep(0.5)
        self.assertEqual(subprocess.run(["pgrep", "-f", "sleep 300"], capture_output=True).stdout, b"")

    def test_not_enough_disk_or_bad_options_change_nothing(self):
        for args in (["-y", "--set", "Nope=1"], ["-y", "--engine", "nope"]):
            r = subprocess.run([ROOT + "/install-ubuntu.sh", *args], env=self.env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0)
            self.assertNotIn("Stopped unexpectedly", r.stderr)
            self.assertFalse(os.path.exists(OPT))

    def test_uninstall(self):
        self.install("-y", "--skip-tests")
        dub = DATA + "/root/default/Anime/Show.English AI Dub.en.mka"
        open(dub, "w").close()
        run = lambda answer: subprocess.run(["/usr/local/bin/jellydub", "uninstall"], env=self.env, input=answer, capture_output=True, text=True)
        self.assertIn("Nothing was removed", run("no\n").stdout)
        self.assertTrue(os.path.exists(OPT))
        r = run("yes\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(OPT) or os.path.exists(DATA + "/jellydub-models") or os.path.exists("/usr/local/bin/jellydub"))
        self.assertEqual([d for d in os.listdir(DATA + "/plugins") if d.startswith("JellyDub")], [])
        self.assertTrue(os.path.exists(dub) and os.path.exists(CONF))

    def test_one_line_install(self):
        """install.sh, piped into bash, from a download like GitHub's."""
        tar = os.path.join(self.stubs, "main.tar.gz")
        subprocess.run(["tar", "-czf", tar, "--exclude=.git", "--transform", "s,^\\.,Jellydub-main,", "-C", ROOT, "."], check=True)
        with open(os.path.join(self.stubs, "curl")) as f:
            real = f.read()
        with open(os.path.join(self.stubs, "curl"), "w") as f:
            f.write(real.replace("#!/bin/bash\n", f'#!/bin/bash\n[[ "$*" == *main.tar.gz* ]] && exec cat {tar}\n', 1))
        with open(ROOT + "/install.sh") as f:
            r = subprocess.run(["bash", "-s", "--", "-y", "--quality", "quick", "--skip-tests"], stdin=f, env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(S.read_config(CONF)["WhisperModel"], "small")


@unittest.skipUnless(os.environ.get("JELLYDUB_SANDBOX") and os.geteuid() == 0 and shutil.which("tmux") and shutil.which("sudo"),
                     "changes system folders; needs root, JELLYDUB_SANDBOX=1, tmux and sudo")
class InATerminal(Installer):
    """What a person sees: an ordinary user, a real terminal, the real sudo, and the command from the README."""

    def setUp(self):
        super().setUp()
        subprocess.run("id jdtester >/dev/null 2>&1 || useradd -m jdtester", shell=True, check=True)
        rule = "/etc/sudoers.d/jdtester"
        with open(rule, "w") as f:
            f.write("jdtester ALL=(ALL) NOPASSWD: ALL\nDefaults:jdtester !env_reset, !secure_path\n" if b"sudo-rs" not in subprocess.run(
                ["sudo", "--version"], capture_output=True).stdout else "jdtester ALL=(ALL) NOPASSWD: ALL\n")
        os.chmod(rule, 0o440)
        self.addCleanup(os.remove, rule)
        # sudo drops the environment, so the stand-ins get it from a wrapper around the real installer.
        src = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, src, True)
        subprocess.run(f"cd {ROOT} && tar -c --exclude=.git . | tar -x -C {src}", shell=True, check=True)
        os.rename(src + "/install-ubuntu.sh", src + "/real.sh")
        keep = "".join(f"export {k}={shlex.quote(self.env[k])}\n" for k in ("PATH", "STUBS", "CALLS", "REALPY", "FAIL_ON", "HANG_ON", "NO_GPU"))
        with open(src + "/install-ubuntu.sh", "w") as f:
            f.write(f"#!/bin/bash\n{keep}exec \"$(dirname \"$0\")/real.sh\" \"$@\"\n")
        os.chmod(f.name, 0o755)
        self.source = src
        self.tar = os.path.join(self.stubs, "main.tar.gz")
        self.pack()
        shutil.copy(ROOT + "/install.sh", self.stubs + "/install.sh")
        os.chmod(self.stubs + "/install.sh", 0o644)
        self.name = "jd" + os.path.basename(self.stubs)
        subprocess.run(["tmux", "-u", "new-session", "-d", "-s", self.name, "-x", "90", "-y", "50", "su - jdtester -s /bin/bash"], check=True)
        self.addCleanup(subprocess.run, ["tmux", "kill-session", "-t", self.name], capture_output=True)
        time.sleep(1)

    def pack(self):
        subprocess.run(["tar", "-czf", self.tar, "--transform", "s,^\\.,Jellydub-main,", "-C", self.source, "."], check=True)

    def type(self, *keys):
        for k in keys:
            subprocess.run(["tmux", "send-keys", "-t", self.name, k], check=True)
            time.sleep(0.15)

    def see(self):
        return subprocess.run(["tmux", "capture-pane", "-p", "-S", "-500", "-t", self.name], capture_output=True, text=True).stdout

    def wait(self, text, seconds=30):
        end = time.time() + seconds
        while time.time() < end:
            if text in self.see():
                return self.see()
            time.sleep(0.2)
        self.fail(f"{text!r} never showed up:\n{self.see()}\n" + subprocess.run(
            "ps -eo pid,ppid,pgid,sid,tty,stat,args | grep -i 'jelly\\|sudo\\|install' | cut -c1-150", shell=True, capture_output=True, text=True).stdout)

    def run_line(self, line):
        self.type(f"export JELLYDUB_SOURCE=file://{self.tar}; clear; {line}; echo CODE $?", "Enter")

    def test_the_command_from_the_readme(self):
        with open(ROOT + "/README.md") as f:
            self.assertIn("main/install.sh | bash\n", f.read())
        self.run_line(f"cat {self.stubs}/install.sh | bash")
        self.wait("Quality")
        self.type("Tab", "Tab")
        self.wait("[ Install ]")
        self.type("Enter")
        text = self.wait("CODE", 90)
        self.assertIn("CODE 0", text)
        self.assertIn("JellyDub is ready.", text)
        self.assertIn("→ PyTorch", text)
        self.assertEqual(S.read_config(CONF)["TtsEngine"], "chatterbox")

    def test_piped_into_sudo_it_explains_instead_of_freezing(self):
        self.run_line(f"cat {self.stubs}/install.sh | sudo bash")
        text = self.wait("CODE")
        self.assertIn("install.sh | bash", text)
        self.assertIn("CODE 1", text)
        self.assertFalse(os.path.exists(OPT))

    def test_ctrl_c_while_it_works(self):
        with open(self.source + "/install-ubuntu.sh") as f:
            text = f.read()
        with open(self.source + "/install-ubuntu.sh", "w") as f:
            f.write(text.replace("export HANG_ON=''", "export HANG_ON=chatterbox-tts"))
        self.pack()
        self.run_line(f"cat {self.stubs}/install.sh | bash -s -- -y")
        self.wait("→ Chatterbox and PyTorch")
        self.wait("still working", 15)                                          # says so when a tool goes quiet
        self.type("C-c")
        self.wait("Stopped. Run it again to carry on")
        self.wait("CODE")
        self.assertEqual(subprocess.run(["pgrep", "-f", "sleep 300"], capture_output=True).stdout, b"")


# The rehearsals above don't need repeating in a terminal.
for _name in [n for n in dir(Installer) if n.startswith("test_")]:
    setattr(InATerminal, _name, None)


if __name__ == "__main__":
    unittest.main()
