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
                if os.getsid(int(p)) == pid:
                    out.append(int(p))
            except OSError:
                pass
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

    def bail(*_):
        raise KeyboardInterrupt
    for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(s, bail)

    log, decode = Log(log_path), codecs.getincrementaldecoder("utf-8")("replace").decode
    started = heard = time.time()
    fresh, waiting = True, False                       # at the start of a line; "still working" is on screen
    try:
        while True:
            ready = select.select([ours], [], [], 0.25)[0]
            if ready:
                try:
                    data = os.read(ours, 65536)
                except OSError:                        # the terminal closes when everything using it is gone
                    data = b""
                if not data:
                    break
                if waiting:
                    os.write(1, b"\r\x1b[K")
                    waiting = False
                while data:
                    data, chunk = data[os.write(1, data):], data
                    log.add(decode(chunk[:len(chunk) - len(data)]))
                    fresh = chunk[-1:] == b"\n" if not data else False
                heard = time.time()
            elif child.poll() is not None:
                break                                  # finished; something it left running may still hold the terminal
            elif tty and fresh and time.time() - heard > QUIET:
                s = int(time.time() - started)
                os.write(1, f"\r\x1b[K\x1b[2m    still working, {s // 60}:{s % 60:02d}\x1b[0m".encode())
                waiting = True
        if waiting:
            os.write(1, b"\r\x1b[K")
        if not fresh:
            os.write(1, b"\n")
        code = child.wait()
        return code if code >= 0 else 128 - code
    except KeyboardInterrupt:
        for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            signal.signal(s, signal.SIG_IGN)
        stop(child)
        if waiting or not fresh:
            os.write(1, b"\r\n")
        return 130
    finally:
        log.close()


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
