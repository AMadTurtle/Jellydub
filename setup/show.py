#!/usr/bin/env python3
"""show.py LOG COMMAND...: runs a command, shows everything it prints as it prints it, and keeps a copy in LOG.

The command gets a terminal of its own, so downloads draw their normal progress bars, but it is cut off from the
real one: nothing in it can grab the keyboard, wait for a hidden question, or get suspended for trying (sudo-rs on
Ubuntu 26.04 does that). When a command goes quiet for a while, a "still working" line shows it's alive.
Ctrl-C or a kill stops everything the command started. Standard library only."""
import codecs
import fcntl
import os
import re
import select
import signal
import subprocess
import sys
import termios
import time

QUIET = 6                                              # seconds without output before saying so
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b[()][A-Z0-9]|\x1b[=>78]|\x1b\][^\x07]*\x07")
BAR = re.compile(r"[█▏▎▍▌▋▊▉━╸╺⠀-⣿]|\d+%\|")


def session(pid):
    """Every process the command started, including ones that moved to their own process group (timeout does)."""
    out = []
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                with open(f"/proc/{p}/stat") as f:
                    state, _, _, sid = f.read().rpartition(")")[2].split()[:4]
            except OSError:
                continue
            if int(sid) == pid and state != "Z":
                out.append(int(p))
    return out


def stop(child):
    for sig, wait in ((signal.SIGTERM, 3), (signal.SIGKILL, 1)):
        for p in session(child.pid):
            try:
                os.kill(p, sig)
            except OSError:
                pass
        end = time.time() + wait
        while time.time() < end and session(child.pid):
            child.poll()
            time.sleep(0.05)


class Log:
    """The log keeps finished lines only, without colours or progress bars."""

    def __init__(self, path):
        self.f = open(path, "a", encoding="utf-8", buffering=1)
        self.rest, self.last = "", None

    def add(self, text):
        *lines, self.rest = (self.rest + text).split("\n")
        self.rest = self.rest[-20000:]
        for raw in lines:
            line = ANSI.sub("", raw.rstrip("\r")).split("\r")[-1].rstrip()
            if line and line != self.last and not BAR.search(line):
                self.f.write(line + "\n")
                self.last = line

    def close(self):
        self.add("\n")
        self.f.close()


def main(log_path, *command):
    # Signals only set a flag. Ctrl-C arrives twice (from the terminal and from the installer), and raising an
    # exception for the second one used to interrupt the clean-up after the first.
    stopping = []
    for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(s, lambda *_: stopping.append(1))
    tty = os.isatty(1)
    if tty:
        ours, theirs = os.openpty()

        def resize(*_):
            fcntl.ioctl(theirs, termios.TIOCSWINSZ, fcntl.ioctl(1, termios.TIOCGWINSZ, b"\0" * 8))
        resize()
        signal.signal(signal.SIGWINCH, resize)
    else:
        ours, theirs = os.pipe()
    child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=theirs, stderr=theirs, start_new_session=True)
    if not tty:
        os.close(theirs)

    log, decode = Log(log_path), codecs.getincrementaldecoder("utf-8")("replace").decode
    started = heard = time.time()
    fresh, waiting = True, False                       # at the start of a line; "still working" is on screen
    is_open = True
    while not stopping:
        if is_open and select.select([ours], [], [], 0.25)[0]:
            try:
                data = os.read(ours, 65536)
            except OSError:                            # the terminal closes when everything using it is gone
                data = b""
            if not data:
                is_open = False
                continue
            if waiting:
                os.write(1, b"\r\x1b[K")
                waiting = False
            log.add(decode(data))
            fresh = data[-1:] == b"\n"
            while data:
                data = data[os.write(1, data):]
            heard = time.time()
        elif child.poll() is not None:
            break                                      # finished; something it left running may still hold the terminal
        elif not is_open:
            time.sleep(0.1)
        elif tty and fresh and time.time() - heard > QUIET:
            s = int(time.time() - started)
            os.write(1, f"\r\x1b[K\x1b[2m    still working, {s // 60}:{s % 60:02d}\x1b[0m".encode())
            waiting = True
    if stopping:
        stop(child)
    if waiting:
        os.write(1, b"\r\x1b[K")
    elif not fresh:
        os.write(1, b"\n")
    log.close()
    if stopping:
        return 130
    return child.returncode if child.returncode >= 0 else 128 - child.returncode


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
