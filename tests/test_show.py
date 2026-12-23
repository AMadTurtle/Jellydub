"""Tests for setup/show.py, which runs the installer's steps: their output has to be visible, live, and unable to hang."""
import os
import pty
import re
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest

SHOW = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "setup", "show.py")


class Show(unittest.TestCase):
    def setUp(self):
        fd, self.log = tempfile.mkstemp()
        os.close(fd)
        self.addCleanup(os.remove, self.log)

    def read_log(self):
        with open(self.log, encoding="utf-8") as f:
            return f.read()

    def terminal(self, script, until=None, then=None, seconds=20):
        """Runs it in a terminal and returns (exit code, everything drawn)."""
        pid, fd = pty.fork()
        if pid == 0:
            os.execv(sys.executable, [sys.executable, SHOW, self.log, "bash", "-c", script])
        seen, end = b"", time.time() + seconds
        while time.time() < end:
            if select.select([fd], [], [], 0.1)[0]:
                try:
                    data = os.read(fd, 65536)
                except OSError:
                    break
                if not data:
                    break
                seen += data
            if until and until in seen:
                then(pid, fd)
                until = None
        else:
            os.kill(pid, signal.SIGKILL)
            self.fail(f"still running after {seconds}s: {seen!r}")
        os.close(fd)
        return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), seen.decode()

    def test_exit_code_output_and_log(self):
        r = subprocess.run([sys.executable, SHOW, self.log, "bash", "-c", "echo one; echo two >&2; exit 7"], capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout), (7, "one\ntwo\n"))
        self.assertEqual(self.read_log(), "one\ntwo\n")

    def test_progress_bars_are_drawn_but_not_logged(self):
        code, seen = self.terminal(r"""[ -t 1 ] && echo terminal; for i in 10 50 100; do printf '\rmodel: %s%%|███  |' $i; sleep .05; done
                                       printf '\r\033[32mmodel: done\033[0m\n'""")
        self.assertEqual(code, 0)
        self.assertIn("50%|███", seen)
        self.assertEqual(self.read_log(), "terminal\nmodel: done\n")

    def test_output_comes_through_as_it_happens(self):
        times = []
        self.terminal("echo first; sleep 1.5; echo second", until=b"first", then=lambda *_: times.append(time.time()))
        self.assertGreater(time.time() - times[0], 1.2)

    def test_says_when_it_is_quiet(self):
        code, seen = self.terminal("echo hi; sleep 8; echo bye")
        self.assertRegex(seen, r"still working, 0:0\d")
        self.assertRegex(re.sub(r"\x1b\[[0-9;]*[mK]", "", seen), r"\rbye")
        self.assertEqual(self.read_log(), "hi\nbye\n")

    def test_nothing_can_wait_for_the_keyboard(self):
        code, seen = self.terminal("read -r x; echo a; read -r y < /dev/tty || echo no terminal; stty -echo 2>/dev/null; echo b", seconds=5)
        self.assertEqual(code, 0)
        self.assertIn("no terminal", seen)

    def test_ctrl_c_and_kill_stop_everything(self):
        for stop in (lambda pid, fd: os.write(fd, b"\x03"), lambda pid, fd: os.kill(pid, signal.SIGTERM)):
            code, _ = self.terminal("echo go; (sleep 291 &); timeout 300 sleep 292; echo no", until=b"go", then=stop)
            self.assertEqual(code, 130)
            self.assertEqual(subprocess.run(["pgrep", "-f", "sleep 29[12]"], capture_output=True).stdout, b"")

    def test_two_signals_at_once_still_stop_everything(self):
        """What Ctrl-C really does: the terminal sends one signal and the installer another, microseconds apart.
        Version 2.4 left the download running in more than half of these."""
        for n in range(24):
            def both(pid, _):
                first, second = (signal.SIGINT, signal.SIGTERM) if n % 2 else (signal.SIGTERM, signal.SIGINT)
                os.kill(pid, first)
                until = time.perf_counter() + n * 7e-6
                while time.perf_counter() < until:
                    pass
                os.kill(pid, second)
            code, _ = self.terminal("echo go; sleep 293; echo no", until=b"go", then=both)
            left = subprocess.run(["pgrep", "-f", "sleep 293"], capture_output=True).stdout
            if left:
                subprocess.run(["pkill", "-9", "-f", "sleep 293"])
            self.assertEqual((code, left), (130, b""), n)

    def test_a_service_left_running_does_not_hold_it_up(self):
        start = time.time()
        self.assertEqual(self.terminal("setsid sleep 6 & echo started")[0], 0)
        self.assertLess(time.time() - start, 4)


if __name__ == "__main__":
    unittest.main()
