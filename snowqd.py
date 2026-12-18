#!/usr/bin/env python3
"""snowqd — a long-running process that maintains ONE Snowflake connection.
Signs in once (externalbrowser prompt at startup), keeps the session alive, and
handles queries from the `snowq` client over a Unix socket. Multiple clients can
connect concurrently; a lock serializes queries on the shared connection.
Runtime state (socket/log) and the virtual environment live alongside this file."""
import fcntl
import json
import os
import signal
import socket
import socketserver
import sys
import threading

import snowflake.connector

HOME = os.path.dirname(os.path.abspath(__file__))
SOCK = os.path.join(HOME, "snowqd.sock")
LOG = os.path.join(HOME, "snowqd.log")
LOCK = os.path.join(HOME, "snowqd.lock")

CONN_KW = dict(
    account=os.environ.get("SNOWQ_ACCOUNT", "rw35960-opendoor"),
    user=os.environ.get("SNOWQ_USER", "rafal.jaworski@opendoor.com"),
    authenticator="externalbrowser",
    client_session_keep_alive=True,
    client_store_temporary_credential=True,
)
for env_key, kw in [
    ("SNOWQ_WAREHOUSE", "warehouse"),
    ("SNOWQ_DATABASE", "database"),
    ("SNOWQ_SCHEMA", "schema"),
    ("SNOWQ_ROLE", "role"),
]:
    val = os.environ.get(env_key)
    if val:
        CONN_KW[kw] = val

_lock = threading.Lock()
_conn = None


def log(msg):
    with open(LOG, "a") as f:
        f.write(msg + "\n")


def get_conn():
    global _conn
    if _conn is None:
        _conn = snowflake.connector.connect(**CONN_KW)
        log("connected")
    return _conn


def _jsonable(v):
    return v if isinstance(v, (int, float, bool, type(None))) else str(v)


def run_sql(sql):
    global _conn
    with _lock:
        for attempt in (1, 2):
            try:
                cur = get_conn().cursor()
                try:
                    cur.execute(sql)
                    cols = [c[0] for c in cur.description] if cur.description else []
                    rows = cur.fetchall() if cur.description else []
                    rows = [[_jsonable(v) for v in r] for r in rows]
                    return {"ok": True, "columns": cols, "rows": rows, "rowcount": cur.rowcount}
                finally:
                    cur.close()
            except snowflake.connector.errors.ProgrammingError as e:
                # SQL error (compilation, invalid column): return immediately, without reconnecting.
                return {"ok": False, "error": str(e)}
            except (
                snowflake.connector.errors.OperationalError,
                snowflake.connector.errors.InterfaceError,
            ) as e:
                # Connection error / expired token: retry once (cached token, no browser prompt).
                if attempt == 1:
                    log(f"reconnect after: {e}")
                    try:
                        _conn.close()
                    except Exception:
                        pass
                    _conn = None
                    continue
                return {"ok": False, "error": str(e)}
            except Exception as e:
                return {"ok": False, "error": f"{type(e).__name__}: {e}"}


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            req = json.loads(self.rfile.read().decode("utf-8"))
            res = run_sql(req["sql"])
        except Exception as e:
            res = {"ok": False, "error": f"bad request: {e}"}
        self.wfile.write(json.dumps(res).encode("utf-8"))


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def main():
    # The file stays on disk; the OS releases the lock even if the process crashes.
    with open(LOCK, "a") as lock_file:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("snowqd is already running — refusing to start a second process")

        # Older versions do not use the lock: do not disconnect their clients.
        if os.path.exists(SOCK):
            with socket.socket(socket.AF_UNIX) as probe:
                probe.settimeout(1)
                try:
                    probe.connect(SOCK)
                except (ConnectionRefusedError, FileNotFoundError):
                    pass
                else:
                    sys.exit("snowqd is already running — stop the old process before starting the service")

        def terminate(signum, frame):
            raise SystemExit(0)

        signal.signal(signal.SIGTERM, terminate)
        try:
            if os.path.exists(SOCK):
                os.unlink(SOCK)
            log("starting — authenticating (externalbrowser)…")
            get_conn()  # Prompt NOW, once; then keep-alive + cached token.
            with Server(SOCK, Handler) as srv:
                os.chmod(SOCK, 0o600)
                log(f"listening on {SOCK}")
                srv.serve_forever()
        finally:
            if os.path.exists(SOCK):
                os.unlink(SOCK)
            if _conn is not None:
                _conn.close()


if __name__ == "__main__":
    main()
