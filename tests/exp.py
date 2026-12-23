import os, subprocess, sys, time
sys.path.insert(0, "tests"); os.environ["JELLYDUB_SANDBOX"] = "1"
import test_installer as T
T.sys.executable = "/usr/bin/python3"
t = T.Installer("test_uninstall"); t.setUp()
S = t.stubs; os.remove(S + "/sudo"); open(t.calls, "w").close(); os.chmod(t.calls, 0o666)
tar = "/tmp/main.tar.gz"
subprocess.run(["tar", "-czf", tar, "--exclude=.git", "--transform", "s,^\\.,Jellydub-main,", "-C", T.ROOT, "."], check=True)
c = open(S + "/curl").read(); open(S + "/curl", "w").write(c.replace("#!/bin/bash\n", f'#!/bin/bash\n[[ "$*" == *main.tar.gz* ]] && exec cat {tar}\n', 1))
env = f"PATH={S}:/usr/bin:/bin:/usr/sbin:/sbin STUBS={S} CALLS={t.calls} REALPY=/usr/bin/python3"
def sh(*a): return subprocess.run(["tmux", *a], capture_output=True, text=True).stdout
def show(l):
    print("=====", l, flush=True); print("\n".join(x for x in sh("capture-pane", "-p", "-t", "d").splitlines() if x.strip()), flush=True)
# an ordinary user with sudo, piping the script in, like the README says
subprocess.run("id tester >/dev/null 2>&1 || useradd -m tester; echo 'tester ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/tester; chmod 440 /etc/sudoers.d/tester; chmod -R a+rX " + T.ROOT, shell=True, check=True)
subprocess.run(["cp", T.ROOT + "/install.sh", "/tmp/install.sh"]); os.chmod("/tmp/install.sh", 0o755)
sh("-u", "new-session", "-d", "-s", "d", "-x", "100", "-y", "34", "su - tester")
time.sleep(1); sh("send-keys", "-t", "d", f"cat /tmp/install.sh | sudo env {env} bash", "Enter")
time.sleep(4); show("one-liner started")
for k in ("Tab", "Tab", "Enter"): sh("send-keys", "-t", "d", k); time.sleep(.6)
for n in range(5):
    time.sleep(8); show(f"{(n+1)*8}s in")
print(subprocess.run("ps -eo pid,ppid,pgid,sid,tty,stat,etime,args | grep -v 'ps -eo\\|\\[' | tail -25 | cut -c1-170; echo; tail -20 /var/log/jellydub-install.log | cut -c1-200", shell=True, capture_output=True, text=True).stdout)
