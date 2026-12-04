# Automatic recovery

Launchers start a hidden watchdog and attempt to register a current-user Windows scheduled task.
The task checks recovery periodically and at sign-in. No password, elevation or system service is installed.
If registration is blocked, launchers report that only local worker recovery is available.

The watchdog tracks its own child, probes loopback liveness and uses bounded restart backoff.
Authorization expiry and upstream errors do not count as process failure. Interrupted inference is not
automatically replayed; the client must retry. Optional token renewal can retry an explicit
upstream HTTP 401 once, before any response is forwarded; see [token renewal](TOKEN-REFRESH.md).

`Install.cmd -StartupMode OnDemand` (`scripts\set-startup-mode.ps1`) removes sign-in and periodic triggers, retaining
a demand-only task for the Claude credential helper. The watchdog still recovers its worker.

After reboot, on-demand mode starts the proxy at the next Claude request. Old `server.pid`
and watchdog state files can remain on disk: startup ignores a missing, malformed or reused
worker PID and checks the watchdog's OS lock and local health instead. A new worker replaces
the PID record. Stop operations still refuse to terminate a process whose command line does
not belong to this installation; they discard such a stale record with a warning and complete. No manual state cleanup or new sign-in is needed for a stale PID.

Before arming a new watchdog, the launcher tests whether the loopback port can be bound.
Windows socket error 10013 can mean that Windows reserved the port, even without a listener;
10048 indicates an address already in use. The credential helper reports these codes without
exposing other child-process output. Inspect `netsh interface ipv4 show excludedportrange protocol=tcp`
and use the [listener port setting](UPDATE.md#监听端口) to migrate if necessary. A configurable port
does not prevent Windows from reserving it later; startup now reports that problem directly.

`Stop Proxy.cmd` records persistent stop intent and disables this directory's task. A stale scheduled
trigger or signing in does not undo that intent. Explicit launch re-enables recovery. Different directories
have separate ownership markers; do not delete state files as a stopping mechanism.

Usage survives in `.data/usage.sqlite3`. Diagnostics contain metadata, not transcripts or tokens.
`tests\verify_windows_recovery.py` is a separate integration check that creates a temporary worker and real
scheduled task and cleans up its own resources. Run deliberately where test task creation is permitted.
