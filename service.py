#!/usr/bin/env python3
"""Install and manage snowqd as a LaunchAgent for the current macOS user."""
import argparse
import fcntl
import os
from pathlib import Path
import plistlib
import socket
import subprocess
import sys


ROOT = Path(__file__).resolve().parent
LABEL = "local.snowq.snowqd"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
DOMAIN = f"gui/{os.getuid()}"
TARGET = f"{DOMAIN}/{LABEL}"
CONFIG_KEYS = (
    "SNOWQ_ACCOUNT", "SNOWQ_USER", "SNOWQ_WAREHOUSE",
    "SNOWQ_DATABASE", "SNOWQ_SCHEMA", "SNOWQ_ROLE",
)


def loaded():
    return subprocess.run(
        ["launchctl", "print", TARGET], capture_output=True,
    ).returncode == 0


def launchctl(*args):
    subprocess.run(["launchctl", *args], check=True)


def stop():
    if loaded():
        launchctl("bootout", TARGET)


def start():
    if not PLIST.exists():
        raise RuntimeError("Install the service first: ./service.py install")
    launchctl("enable", TARGET)
    if loaded():
        launchctl("kickstart", TARGET)
    else:
        launchctl("bootstrap", DOMAIN, str(PLIST))


def check_unmanaged_daemon():
    error = "Stop the manually started daemon before installing the service."
    with (ROOT / "snowqd.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError(error) from None
        with socket.socket(socket.AF_UNIX) as probe:
            probe.settimeout(1)
            try:
                probe.connect(str(ROOT / "snowqd.sock"))
            except (ConnectionRefusedError, FileNotFoundError):
                pass
            else:
                raise RuntimeError(error)


def install():
    if not loaded():
        check_unmanaged_daemon()
    subprocess.run([str(ROOT / "start.sh"), "--setup"], cwd=ROOT, check=True)
    config = {
        "Label": LABEL,
        "ProgramArguments": [str(ROOT / "venv/bin/python"), "-u", str(ROOT / "snowqd.py")],
        "WorkingDirectory": str(ROOT),
        "EnvironmentVariables": {
            "HOME": str(Path.home()),
            **{key: os.environ[key] for key in CONFIG_KEYS if key in os.environ},
        },
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,
        "StandardOutPath": str(ROOT / "snowqd.out"),
        "StandardErrorPath": str(ROOT / "snowqd.out"),
    }
    stop()
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    with PLIST.open("wb") as f:
        os.fchmod(f.fileno(), 0o600)
        plistlib.dump(config, f)
    start()
    print(f"Installed {PLIST}")
    print("Autostart at login enabled; sign in to Snowflake in your browser.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "uninstall", "start", "stop", "restart", "status"))
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("LaunchAgent is only available on macOS")
    if os.getuid() == 0:
        parser.error("Run without sudo, as the logged-in user")
    try:
        if args.action == "install":
            install()
        elif args.action == "uninstall":
            stop()
            PLIST.unlink(missing_ok=True)
            print("Autostart disabled; virtual environment and logs left unchanged.")
        elif args.action == "stop":
            stop()
            print("Service stopped until the next login or start command.")
        elif args.action == "start":
            start()
        elif args.action == "restart":
            if loaded():
                launchctl("kickstart", "-k", TARGET)
            else:
                start()
        elif args.action == "status":
            return subprocess.run(["launchctl", "print", TARGET]).returncode != 0
    except (OSError, RuntimeError, subprocess.CalledProcessError) as e:
        print(f"snowq service: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
