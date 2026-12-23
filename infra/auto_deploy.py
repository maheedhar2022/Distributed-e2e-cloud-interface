"""EC2 host-side deployment timer. Install once, independently of app releases."""
import argparse
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
from urllib.request import urlopen

REPO = "maheedhar2022/Distributed-e2e-cloud-interface"
API = "https://api.github.com/repos/" + REPO
LIVE = Path("/opt/relaygrid")
STATE = Path("/opt/relaygrid-deploy")
SCRIPT = STATE / "updater.py"
REV = ".relaygrid-revision"
UNITS = ("relaygrid@api.service", "relaygrid@worker.service")
SERVICE = "relaygrid-deploy"
HEALTH = "http://127.0.0.1:8000/api/v1/health"


def system(*args):
    return subprocess.check_output(["systemctl", *args], text=True, timeout=90).strip()


def inspect_host():
    for unit, role in zip(UNITS, ("api", "worker")):
        def prop(key):
            return system("show", unit, "-p", key, "--value")
        if (prop("ActiveState") != "active" or prop("WorkingDirectory") != str(LIVE)
                or prop("User") != "relaygrid" or "/etc/relaygrid.env" not in prop("EnvironmentFiles")
                or str(LIVE / "venv/bin/python") not in prop("ExecStart")
                or "run_" + role + ".py" not in prop("ExecStart")):
            names = system("list-units", "--type=service", "--no-legend", "--plain")
            print("Candidate services:", [s.split()[0] for s in names.splitlines()
                                           if re.search("relaygrid|eventhub|gunicorn|waitress", s, re.I)])
            raise SystemExit("Unexpected systemd configuration: " + unit + ". No changes made.")
    if not LIVE.is_symlink() or not (LIVE / "run_api.py").is_file() or (LIVE / ".git").exists():
        raise SystemExit("Expected the installer-managed /opt/relaygrid symlink.")
    for program in ("python3.11", "runuser"):
        if not shutil.which(program):
            raise SystemExit("Missing " + program)


def get(url, limit):
    with urlopen(url, timeout=25) as response:
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("Response too large")
        return data


def tip():
    sha = json.loads(get(API + "/git/ref/heads/main", 65536))["object"]["sha"]
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("Invalid main revision")
    return sha


def unpack(data, dest):
    total = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for entry in archive:
            _, _, name = entry.name.partition("/")
            if not entry.isfile() or not name:
                continue
            if name not in {"run_api.py", "run_worker.py", "requirements.txt"}:
                if not name.startswith(("app/", "templates/", "static/", "simulators/")):
                    continue
                if name.startswith("simulators/") and not name.endswith(".py"):
                    continue
            if any(part.startswith(".") or not part for part in name.split("/")):
                raise ValueError("Unsafe archive path")
            total += entry.size
            if total > 64000000:
                raise ValueError("Application too large")
            path = dest / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as out:
                shutil.copyfileobj(archive.extractfile(entry), out)
    for required in ("app/__init__.py", "run_api.py", "run_worker.py", "templates/portal.html",
                     "static/js/portal.js", "requirements.txt"):
        if not (dest / required).is_file():
            raise ValueError("Incomplete release: " + required)


def prepare(dest, sha):
    unpack(get(API + "/tarball/" + sha, 32000000), dest)
    (dest / REV).write_text(sha + "\n")
    deps = (dest / "requirements.txt").read_text().splitlines()
    prod = [line for line in deps if not line.startswith(("moto", "pytest", "locust", "gunicorn"))]
    (dest / "runtime.txt").write_text("\n".join(prod) + "\n")
    env = dest / "venv"
    env.mkdir()
    shutil.chown(env, user="relaygrid")

    def run(*args):
        subprocess.run(["runuser", "-u", "relaygrid", "--", *args], cwd=dest, check=True,
                       env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/nonexistent",
                            "PYTHONPYCACHEPREFIX": str(env / "cache")}, timeout=300)

    run("python3.11", "-m", "venv", str(env))
    python = str(env / "bin/python")
    run(python, "-m", "pip", "install", "--no-cache-dir", "-r", "runtime.txt")
    run(python, "-m", "compileall", "-q", "app", "run_api.py", "run_worker.py")
    run(python, "-c", "import run_api, run_worker")


def healthy(sha=None):
    try:
        health = json.loads(get(HEALTH, 65536))
        if health.get("status") != "healthy" or (sha and health.get("revision") not in (None, sha)):
            return False
        for unit in UNITS:
            if system("is-active", unit) != "active":
                return False
            pid = int(system("show", unit, "-p", "MainPID", "--value"))
            if Path("/proc/%d/cwd" % pid).resolve() != LIVE.resolve():
                return False
        return True
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def switch(dest):
    link = STATE / "next"
    link.unlink(missing_ok=True)
    link.symlink_to(dest)
    os.replace(link, LIVE)
    system("restart", *UNITS)


def activate(dest, sha):
    old = LIVE.resolve()
    try:
        switch(dest)
        for _ in range(15):
            time.sleep(2)
            if healthy(sha):
                time.sleep(3)
                if healthy(sha):
                    return
        raise RuntimeError("New release failed checks")
    except BaseException:
        switch(old)
        print("Restored", old, flush=True)
        raise


def deploy():
    inspect_host()
    sha = tip()
    marker = LIVE / REV
    if marker.is_file() and marker.read_text().strip() == sha:
        return
    failed = STATE / "failed"
    if failed.exists() and failed.read_text() == sha:
        print("Skipping rejected release", sha)
        return
    if not healthy():
        raise RuntimeError("Existing services not healthy. No changes made.")
    old = LIVE.resolve()
    dest = Path(tempfile.mkdtemp(prefix="release-", dir=STATE))
    try:
        dest.chmod(0o755)
        prepare(dest, sha)
        if old != LIVE.resolve() or not healthy() or tip() != sha:
            print("Source or server changed while preparing. Will recheck next cycle.")
            return
        try:
            activate(dest, sha)
        except Exception:
            failed.write_text(sha)
            raise
        failed.unlink(missing_ok=True)
        print("Deployed", sha, flush=True)
        for path in STATE.glob("release-*"):
            if path not in (dest, old) and not path.is_symlink() and (path / REV).is_file():
                shutil.rmtree(path)
    finally:
        if LIVE.resolve() != dest:
            shutil.rmtree(dest)


def install():
    inspect_host()
    if not healthy():
        raise SystemExit("Expected healthy API on 127.0.0.1:8000 and running worker.")
    print("Tracking", REPO, "main", tip(), flush=True)
    STATE.mkdir(mode=0o755, exist_ok=True)
    shutil.copyfile(__file__, STATE / "new.py")
    os.replace(STATE / "new.py", SCRIPT)
    units = Path("/etc/systemd/system")
    (units / (SERVICE + ".service")).write_text(f"""[Unit]
Description=Deploy RelayGrid upstream main
After=network-online.target

[Service]
Type=oneshot
UMask=0022
ExecStart=/usr/bin/python3 {SCRIPT} deploy
TimeoutStartSec=15min
PrivateTmp=yes
ProtectHome=yes
""")
    (units / (SERVICE + ".timer")).write_text("""[Unit]
Description=Check RelayGrid main every two minutes

[Timer]
OnActiveSec=10s
OnUnitInactiveSec=2min
AccuracySec=5s

[Install]
WantedBy=timers.target
""")
    system("daemon-reload")
    system("enable", "--now", SERVICE + ".timer")
    print("Timer enabled. Check sudo journalctl -u relaygrid-deploy -n 30")


def bootstrap(host, key):
    if not re.fullmatch(r"[\w][\w.-]*@[\w][\w.-]*", host) or not key.is_file():
        raise SystemExit("Expected user@server and the path to an existing private key.")
    # One SSH session. The private key stays on the client.
    command = ('set -eu; f=$(mktemp); trap \'rm -f "$f"\' EXIT; '
               'cat > "$f"; sudo -n python3 "$f" install')
    subprocess.run(["ssh", "-o", "ConnectTimeout=10", "-i", str(key), host, command],
                   input=Path(__file__).read_bytes(), check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["setup", "install", "deploy"])
    parser.add_argument("--host")
    parser.add_argument("--key", type=Path)
    args = parser.parse_args()
    if args.action == "setup":
        if not args.host:
            parser.error("Provide --host user@server")
        if not args.key:
            if os.name != "nt":
                parser.error("Provide --key /path/to/key.pem")
            from tkinter import Tk, filedialog
            window = Tk()
            window.withdraw()
            filename = filedialog.askopenfilename(title="Select the EC2 private key for " + args.host,
                                                  filetypes=[("EC2 key", "*.pem"), ("All files", "*")])
            window.destroy()
            if not filename:
                raise SystemExit("Cancelled. No changes made.")
            args.key = Path(filename)
        bootstrap(args.host, args.key)
    elif args.action == "install":
        install()
    else:
        deploy()
