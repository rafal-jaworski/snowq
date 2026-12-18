import fcntl
import json
import os
from pathlib import Path
import plistlib
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
LABEL = "local.snowq.snowqd"


@unittest.skipUnless(sys.platform == "darwin", "macOS launchctl integration")
class ServiceTests(unittest.TestCase):
    def setUp(self):
        # Keep Unix socket paths below the macOS limit.
        self.temp = tempfile.TemporaryDirectory(prefix="sqsvc", dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.project = self.home / "project & snowq"
        self.project.mkdir()
        self.project = self.project.resolve()
        shutil.copy(ROOT / "service.py", self.project)
        (self.project / "start.sh").write_text(
            '#!/bin/sh\nprintf "%s" "$1" > setup-args\nexit "${SETUP_EXIT:-0}"\n'
        )
        (self.project / "start.sh").chmod(0o755)
        self.bin = self.home / "bin"
        self.bin.mkdir()
        launchctl = self.bin / "launchctl"
        launchctl.write_text(
            f"#!{sys.executable}\n"
            "import json, os, pathlib, sys\n"
            "state = pathlib.Path(os.environ['FAKE_STATE'])\n"
            "with open(os.environ['FAKE_CALLS'], 'a') as f:\n"
            "    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            "command = sys.argv[1]\n"
            "if command == os.environ.get('FAIL_COMMAND'):\n"
            "    sys.exit(9)\n"
            "if command == 'print':\n"
            "    print('state = running' if state.exists() else 'not loaded')\n"
            "    sys.exit(0 if state.exists() else 113)\n"
            "if command == 'bootstrap':\n"
            "    state.touch()\n"
            "elif command == 'bootout':\n"
            "    state.unlink()\n"
        )
        launchctl.chmod(0o755)
        self.env = {
            **os.environ,
            "HOME": str(self.home),
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "FAKE_STATE": str(self.home / "loaded"),
            "FAKE_CALLS": str(self.home / "calls.jsonl"),
            "SNOWQ_ACCOUNT": "account & co",
            "SNOWQ_USER": "test@example.com",
            "SNOWQ_ROLE": "reader",
        }
        self.plist = self.home / "Library/LaunchAgents" / f"{LABEL}.plist"
        self.target = f"gui/{os.getuid()}/{LABEL}"

    def run_service(self, action, expected=0):
        result = subprocess.run(
            [sys.executable, str(self.project / "service.py"), action],
            env=self.env, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result

    def calls(self):
        return [json.loads(line) for line in (self.home / "calls.jsonl").read_text().splitlines()]

    def test_install_preserves_paths_configuration_and_restart_policy(self):
        self.run_service("install")
        with self.plist.open("rb") as f:
            config = plistlib.load(f)
        self.assertEqual(config["Label"], LABEL)
        self.assertEqual(config["ProgramArguments"], [
            str(self.project / "venv/bin/python"), "-u", str(self.project / "snowqd.py"),
        ])
        self.assertEqual(config["WorkingDirectory"], str(self.project))
        self.assertEqual(config["EnvironmentVariables"]["SNOWQ_ACCOUNT"], "account & co")
        self.assertEqual(config["EnvironmentVariables"]["SNOWQ_ROLE"], "reader")
        self.assertEqual(config["EnvironmentVariables"]["HOME"], str(self.home))
        self.assertNotIn("FAKE_STATE", config["EnvironmentVariables"])
        self.assertTrue(config["RunAtLoad"])
        self.assertTrue(config["KeepAlive"])
        self.assertGreaterEqual(config["ThrottleInterval"], 10)
        self.assertEqual(config["StandardOutPath"], str(self.project / "snowqd.out"))
        self.assertEqual(config["StandardErrorPath"], str(self.project / "snowqd.out"))
        self.assertEqual(self.plist.stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.project / "setup-args").read_text(), "--setup")
        self.assertIn(["enable", self.target], self.calls())
        self.assertIn(["bootstrap", f"gui/{os.getuid()}", str(self.plist)], self.calls())

    def test_reinstall_reloads_existing_job(self):
        self.run_service("install")
        self.env["SNOWQ_ROLE"] = "new_role"
        with (self.project / "snowqd.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.run_service("install")
        self.assertIn(["bootout", self.target], self.calls())
        with self.plist.open("rb") as f:
            self.assertEqual(plistlib.load(f)["EnvironmentVariables"]["SNOWQ_ROLE"], "new_role")

    def test_service_lifecycle_keeps_autostart_until_uninstall(self):
        self.run_service("install")
        self.assertIn("running", self.run_service("status").stdout)
        self.run_service("start")
        self.assertIn(["kickstart", self.target], self.calls())
        self.run_service("restart")
        self.assertIn(["kickstart", "-k", self.target], self.calls())
        self.run_service("stop")
        self.assertTrue(self.plist.exists())
        self.run_service("status", expected=1)
        self.run_service("stop")
        self.run_service("start")
        self.run_service("uninstall")
        self.assertFalse(self.plist.exists())
        self.assertFalse((self.home / "loaded").exists())
        self.run_service("uninstall")

    def test_start_without_installation_explains_next_action(self):
        result = self.run_service("start", expected=1)
        self.assertIn("install", result.stderr)

    def test_failed_setup_does_not_install_or_load_service(self):
        self.env["SETUP_EXIT"] = "1"
        self.run_service("install", expected=1)
        self.assertFalse(self.plist.exists())
        self.assertFalse((self.home / "loaded").exists())

    def test_launchctl_failure_is_reported(self):
        self.env["FAIL_COMMAND"] = "bootstrap"
        result = self.run_service("install", expected=1)
        self.assertIn("bootstrap", result.stderr)
        self.assertFalse((self.home / "loaded").exists())

    def test_install_rejects_unmanaged_daemon_before_setup_or_configuration_changes(self):
        self.plist.parent.mkdir(parents=True)
        self.plist.write_bytes(b"existing configuration")
        with (self.project / "snowqd.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.run_service("install", expected=1)
            self.assertIn("Stop the manually started daemon", result.stderr)
            self.assertFalse((self.project / "setup-args").exists())
            self.assertEqual(self.plist.read_bytes(), b"existing configuration")
            self.assertFalse((self.home / "loaded").exists())

    def test_install_rejects_live_socket_from_daemon_without_lock(self):
        sock = self.project / "snowqd.sock"
        with socket.socket(socket.AF_UNIX) as daemon:
            daemon.bind(str(sock))
            daemon.listen()
            inode = sock.stat().st_ino
            result = self.run_service("install", expected=1)
            self.assertIn("Stop the manually started daemon", result.stderr)
            self.assertEqual(sock.stat().st_ino, inode)
            self.assertFalse((self.project / "setup-args").exists())
            self.assertFalse(self.plist.exists())

    def test_install_accepts_stale_lock_and_socket_after_crash(self):
        (self.project / "snowqd.lock").touch()
        with socket.socket(socket.AF_UNIX) as daemon:
            daemon.bind(str(self.project / "snowqd.sock"))
        self.run_service("install")
        self.assertTrue(self.plist.exists())


class SetupTests(unittest.TestCase):
    def test_setup_prepares_dependencies_without_starting_daemon(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            shutil.copy(ROOT / "start.sh", root)
            venv_bin = root / "venv/bin"
            venv_bin.mkdir(parents=True)
            for name in ("python", "pip"):
                executable = venv_bin / name
                executable.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$SETUP_CALLS"\n')
                executable.chmod(0o755)
            # A SQL health check would violate setup-only mode.
            client = root / "snowq"
            client.write_text('#!/bin/sh\ntouch "$SQL_CALLED"\nexit 99\n')
            client.chmod(0o755)
            # Bind through a short symlink because TMPDIR can exceed AF_UNIX's path limit.
            with tempfile.TemporaryDirectory(prefix="sqsetup", dir="/tmp") as short:
                link = Path(short) / "project"
                link.symlink_to(root, target_is_directory=True)
                with socket.socket(socket.AF_UNIX) as daemon:
                    daemon.bind(str(link / "snowqd.sock"))
                    result = subprocess.run(
                        ["bash", str(root / "start.sh"), "--setup"],
                        env={**os.environ, "SETUP_CALLS": str(root / "calls"), "SQL_CALLED": str(root / "sql-called")},
                        capture_output=True, text=True, timeout=5,
                    )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("snowflake-connector-python", (root / "calls").read_text())
            self.assertFalse((root / "snowqd.out").exists())
            self.assertFalse((root / "sql-called").exists())


@unittest.skipUnless(sys.platform == "darwin", "macOS service startup")
class StartupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="sqstart", dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        shutil.copy(ROOT / "start.sh", self.root)
        venv_bin = self.root / "venv/bin"
        venv_bin.mkdir(parents=True)
        pip = venv_bin / "pip"
        pip.write_text('#!/bin/sh\ntouch "$HOME/setup-called"\n')
        pip.chmod(0o755)
        python = venv_bin / "python"
        python.write_text(
            f"#!{sys.executable}\n"
            "import json, pathlib, socket, sys\n"
            "root = pathlib.Path(__file__).resolve().parents[2]\n"
            "(root / 'daemon-args').write_text(json.dumps(sys.argv[1:]))\n"
            "with socket.socket(socket.AF_UNIX) as s:\n"
            "    s.bind(str(root / 'snowqd.sock'))\n"
        )
        python.chmod(0o755)
        client = self.root / "snowq"
        client.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$HOME/health-checks"\n')
        client.chmod(0o755)
        service = self.root / "service.py"
        service.write_text(
            "import os, pathlib, socket, sys\n"
            "root = pathlib.Path(__file__).resolve().parent\n"
            "(root / 'service-action').write_text(sys.argv[1])\n"
            "if os.environ.get('FAIL_SERVICE'):\n"
            "    sys.exit(17)\n"
            "with socket.socket(socket.AF_UNIX) as s:\n"
            "    s.bind(str(root / 'snowqd.sock'))\n"
        )
        self.env = {**os.environ, "HOME": str(self.root)}

    def run_start(self):
        return subprocess.run(
            ["bash", str(self.root / "start.sh")], env=self.env,
            capture_output=True, text=True, timeout=8,
        )

    def install_service(self):
        plist = self.root / "Library/LaunchAgents" / f"{LABEL}.plist"
        plist.parent.mkdir(parents=True)
        plist.touch()

    def test_manual_start_prepares_dependencies_launches_daemon_and_checks_readiness(self):
        result = self.run_start()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.root / "setup-called").exists())
        self.assertEqual(json.loads((self.root / "daemon-args").read_text()), [str(self.root / "snowqd.py")])
        self.assertIn("SELECT 1", (self.root / "health-checks").read_text())
        self.assertFalse((self.root / "service-action").exists())

    def test_installed_service_start_delegates_without_launching_manual_daemon(self):
        self.install_service()
        result = self.run_start()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.root / "service-action").read_text(), "start")
        self.assertIn("SELECT 1", (self.root / "health-checks").read_text())
        self.assertFalse((self.root / "daemon-args").exists())
        self.assertFalse((self.root / "setup-called").exists())

    def test_failed_service_start_does_not_fall_back_to_manual_daemon(self):
        self.install_service()
        self.env["FAIL_SERVICE"] = "1"
        result = self.run_start()
        self.assertEqual(result.returncode, 17, result.stdout + result.stderr)
        self.assertFalse((self.root / "daemon-args").exists())
        self.assertFalse((self.root / "setup-called").exists())


if __name__ == "__main__":
    unittest.main()
