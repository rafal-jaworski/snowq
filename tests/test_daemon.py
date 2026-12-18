import fcntl
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]


class DaemonLifecycleTests(unittest.TestCase):
    def setUp(self):
        # AF_UNIX paths on macOS must fit in 104 bytes.
        self.temp = tempfile.TemporaryDirectory(prefix="sq", dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        shutil.copy(ROOT / "snowqd.py", self.root)
        package = self.root / "snowflake"
        package.mkdir()
        (package / "__init__.py").write_text("")
        (package / "connector.py").write_text(
            "from pathlib import Path\n"
            "class errors:\n"
            "    class ProgrammingError(Exception): pass\n"
            "    class OperationalError(Exception): pass\n"
            "    class InterfaceError(Exception): pass\n"
            "class Cursor:\n"
            "    description = [('VALUE',)]\n"
            "    rowcount = 1\n"
            "    def execute(self, sql): pass\n"
            "    def fetchall(self): return [(1,)]\n"
            "    def close(self): pass\n"
            "class Connection:\n"
            "    def cursor(self): return Cursor()\n"
            "    def close(self): Path(__file__).with_name('closed').touch()\n"
            "def connect(**kwargs): return Connection()\n"
        )
        self.processes = []
        self.addCleanup(self.stop_processes)
        self.sock = self.root / "snowqd.sock"

    def stop_processes(self):
        for process in self.processes:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)

    def start(self):
        process = subprocess.Popen(
            [sys.executable, str(self.root / "snowqd.py")],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.processes.append(process)
        return process

    def wait_ready(self, process):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.assertIsNone(process.poll(), "daemon exited before becoming ready")
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(0.2)
                try:
                    client.connect(str(self.sock))
                    client.sendall(json.dumps({"sql": "SELECT 1"}).encode())
                    client.shutdown(socket.SHUT_WR)
                    if json.loads(client.recv(65536))["ok"]:
                        return
                except (FileNotFoundError, ConnectionRefusedError, TimeoutError):
                    pass
            time.sleep(0.02)
        self.fail("daemon did not create its socket")

    def test_duplicate_process_cannot_replace_live_socket(self):
        first = self.start()
        self.wait_ready(first)
        inode = self.sock.stat().st_ino
        second = self.start()
        _, stderr = second.communicate(timeout=3)
        self.assertNotEqual(second.returncode, 0, stderr.decode())
        self.assertEqual(self.sock.stat().st_ino, inode)
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(3)
            client.connect(str(self.sock))
            client.sendall(json.dumps({"sql": "SELECT 1"}).encode())
            client.shutdown(socket.SHUT_WR)
            self.assertTrue(json.loads(client.recv(65536))["ok"])

    def test_lock_prevents_second_process_before_socket_is_created(self):
        with (self.root / "snowqd.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            process = self.start()
            _, stderr = process.communicate(timeout=3)
            self.assertNotEqual(process.returncode, 0, stderr.decode())
            self.assertFalse(self.sock.exists())
            self.assertFalse((self.root / "snowqd.log").exists())

    def test_live_socket_from_older_daemon_without_lock_is_preserved(self):
        with socket.socket(socket.AF_UNIX) as legacy:
            legacy.bind(str(self.sock))
            legacy.listen()
            inode = self.sock.stat().st_ino
            process = self.start()
            _, stderr = process.communicate(timeout=3)
            self.assertNotEqual(process.returncode, 0, stderr.decode())
            self.assertEqual(self.sock.stat().st_ino, inode)

    def test_sigterm_cleans_socket_and_connection_and_allows_restart(self):
        first = self.start()
        self.wait_ready(first)
        self.assertEqual(self.sock.stat().st_mode & 0o777, 0o600)
        first.terminate()
        first.communicate(timeout=3)
        self.assertEqual(first.returncode, 0)
        self.assertFalse(self.sock.exists())
        self.assertTrue((self.root / "snowflake/closed").exists())
        second = self.start()
        self.wait_ready(second)

    def test_start_removes_socket_left_by_crashed_daemon(self):
        first = self.start()
        self.wait_ready(first)
        first.kill()
        first.communicate(timeout=3)
        self.assertTrue(self.sock.exists())
        second = self.start()
        self.wait_ready(second)


if __name__ == "__main__":
    unittest.main()
