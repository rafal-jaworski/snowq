# snowq

The `snowq` client sends SQL over a local Unix socket to `snowqd`, which maintains
a single Snowflake connection. Requires Python 3.9+.

## Start automatically on macOS

Run this from the directory where you intend to keep snowq:

```sh
./service.py install
```

The installer creates a virtual environment, installs the connector, and starts
the service immediately. Complete the first Snowflake sign-in in your browser.
The command registers the service with macOS; it does not wait for authentication
to finish.

This is a **user LaunchAgent**, not a root LaunchDaemon: it starts when you log in
to macOS, runs without an open terminal, and restarts automatically after a crash
(with at least 30 seconds between launches). Do not use `sudo`.
Browser-based sign-in requires a user session. Snowflake may reopen the browser
when cached credentials expire.

```sh
./service.py status       # launchd state; "running" does not confirm Snowflake sign-in
./service.py stop         # stop until the next login or start command
./service.py start        # start the service again
./service.py restart      # restart the process
./service.py uninstall    # stop and remove autostart; keep the virtual environment and logs
```

The configuration is stored in
`~/Library/LaunchAgents/local.snowq.snowqd.plist`. Installation saves the current
values of `SNOWQ_ACCOUNT`, `SNOWQ_USER`, `SNOWQ_WAREHOUSE`, `SNOWQ_DATABASE`,
`SNOWQ_SCHEMA`, and `SNOWQ_ROLE` from your shell. For example:

```sh
SNOWQ_ROLE=ANALYST SNOWQ_WAREHOUSE=COMPUTE_WH ./service.py install
```

Run `install` again after changing the configuration; `restart` alone does not
update it. Reinstalling replaces the saved settings with values from your current
shell. Run `uninstall` before moving or deleting the project directory, and
`install` again after moving it: the plist contains absolute paths.

The socket, lock file, and logs stay in the project directory: `snowqd.sock`,
`snowqd.lock`, `snowqd.log`, and `snowqd.out` (stdout/stderr). Only the owner can
access the socket.

If a manually started daemon is already running, stop it before installing the
service. The installer checks the process lock and live socket, and refuses to
replace an unmanaged daemon. The older process may not use the lock that prevents
multiple instances, so the socket check also protects older versions.

## Start manually

```sh
./start.sh
./snowq "SELECT 1"
./snowq --table "SELECT CURRENT_USER(), CURRENT_ROLE()"
```

`start.sh` remains available. If the service is installed, it starts it through
launchd instead of creating a separate process. `./start.sh --setup` only prepares
dependencies; it does not start the daemon or sign in to Snowflake.

## Tests

```sh
python3 -B -m unittest discover -s tests -v
```

Tests do not connect to Snowflake or install a user service: they use temporary
directories, a fake connector, and a fake `launchctl`.
