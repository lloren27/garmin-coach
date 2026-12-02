"""Dry-run by default; run from apps/bot with python -m scripts.backfill_activities."""
from __future__ import annotations

import argparse
import json
import math
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from app.activity_repository import backfill_sync_history, ensure_activity_schema


class ResourceMetricsError(RuntimeError):
    pass


class BackfillAborted(RuntimeError):
    pass


def read_resource_metrics(
    proc_status: Path = Path("/proc/self/status"),
    cgroup_root: Path = Path("/sys/fs/cgroup"),
) -> dict[str, int]:
    try:
        status = proc_status.read_text(encoding="utf-8")
        rss_line = next(line for line in status.splitlines() if line.startswith("VmRSS:"))
        rss_bytes = int(rss_line.split()[1]) * 1024
        memory_max_text = (cgroup_root / "memory.max").read_text(encoding="utf-8").strip()
        memory_current = int((cgroup_root / "memory.current").read_text(encoding="utf-8").strip())
        if memory_max_text == "max":
            raise ResourceMetricsError("cgroup memory limit is unavailable")
        memory_max = int(memory_max_text)
    except ResourceMetricsError:
        raise
    except (OSError, StopIteration, ValueError, IndexError) as error:
        raise ResourceMetricsError("Linux RSS/cgroup metrics are unavailable") from error
    if rss_bytes < 0 or memory_current < 0 or memory_max <= 0:
        raise ResourceMetricsError("Linux RSS/cgroup metrics are invalid")
    return {
        "rss_bytes": rss_bytes,
        "memory_current_bytes": memory_current,
        "memory_max_bytes": memory_max,
    }


class SignalStopper:
    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)

    def __init__(self) -> None:
        self.stop_event = threading.Event()
        self.reason: str | None = None
        self._closing = False
        self._old_mask: set[signal.Signals] | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> "SignalStopper":
        if not hasattr(signal, "pthread_sigmask") or not hasattr(signal, "sigwait"):
            raise RuntimeError("signal-safe shutdown is unavailable on this platform")
        self._old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, self.signals)
        self._thread = threading.Thread(target=self._wait, name="backfill-signal-waiter", daemon=True)
        self._thread.start()
        return self

    def _wait(self) -> None:
        received = signal.sigwait(self.signals)
        if not self._closing:
            self.reason = f"received {signal.Signals(received).name}"
            self.stop_event.set()

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> None:
        if self._thread and self._thread.is_alive():
            self._closing = True
            os.kill(os.getpid(), signal.SIGTERM)
            self._thread.join(timeout=2)
        if self._old_mask is not None:
            signal.pthread_sigmask(signal.SIG_SETMASK, self._old_mask)


class ResourceWatchdog:
    def __init__(
        self,
        *,
        max_seconds: float,
        max_rss_bytes: int,
        min_cgroup_headroom_bytes: int,
        stop_file: Path,
        signal_stopper: SignalStopper,
        resource_probe: Callable[[], dict[str, int]] = read_resource_metrics,
        interval_seconds: float = 1,
    ) -> None:
        self.max_seconds = max_seconds
        self.max_rss_bytes = max_rss_bytes
        self.min_cgroup_headroom_bytes = min_cgroup_headroom_bytes
        self.stop_file = stop_file
        self.signal_stopper = signal_stopper
        self.resource_probe = resource_probe
        self.interval_seconds = interval_seconds
        self.started_at = time.monotonic()
        self.peak_rss_bytes = 0
        self._done = threading.Event()
        self._thread: threading.Thread | None = None
        self._connection: Any = None
        self._lock = threading.Lock()
        self._reason: str | None = None

    def start(self) -> None:
        self.check_once()
        self.raise_if_aborted()
        self._thread = threading.Thread(target=self._run, name="backfill-resource-watchdog", daemon=True)
        self._thread.start()

    def attach_connection(self, connection: Any) -> None:
        with self._lock:
            self._connection = connection
            reason = self._reason
        if reason:
            self._cancel(connection)
            raise BackfillAborted(reason)

    def _run(self) -> None:
        while not self._done.wait(self.interval_seconds):
            self.check_once()
            if self._reason:
                return

    def check_once(self) -> None:
        if self.signal_stopper.stop_event.is_set():
            self._abort(self.signal_stopper.reason or "shutdown signal received")
            return
        if time.monotonic() - self.started_at >= self.max_seconds:
            self._abort("maximum runtime exceeded")
            return
        try:
            self.stop_file.stat()
        except FileNotFoundError:
            pass
        except OSError:
            self._abort("stop file could not be checked")
            return
        else:
            self._abort("stop file detected")
            return
        try:
            metrics = self.resource_probe()
            rss_bytes = metrics["rss_bytes"]
            memory_current = metrics["memory_current_bytes"]
            memory_max = metrics["memory_max_bytes"]
            if any(not isinstance(value, int) or value < 0 for value in (rss_bytes, memory_current)):
                raise ResourceMetricsError("resource metrics are invalid")
            if not isinstance(memory_max, int) or memory_max <= 0:
                raise ResourceMetricsError("resource metrics are invalid")
        except ResourceMetricsError:
            self._abort("resource metrics unavailable")
            return
        except Exception:
            self._abort("resource metrics unavailable")
            return
        self.peak_rss_bytes = max(self.peak_rss_bytes, rss_bytes)
        if rss_bytes > self.max_rss_bytes:
            self._abort("RSS limit exceeded")
            return
        headroom = memory_max - memory_current
        if headroom < self.min_cgroup_headroom_bytes:
            self._abort("cgroup memory headroom is insufficient")

    def _abort(self, reason: str) -> None:
        with self._lock:
            if self._reason is not None:
                return
            self._reason = reason
            connection = self._connection
        if connection is not None:
            self._cancel(connection)

    @staticmethod
    def _cancel(connection: Any) -> None:
        try:
            connection.cancel()
        except Exception:
            pass

    def raise_if_aborted(self) -> None:
        with self._lock:
            reason = self._reason
        if reason:
            raise BackfillAborted(reason)

    def stop(self) -> None:
        self._done.set()
        if self._thread:
            self._thread.join(timeout=max(2, self.interval_seconds + 1))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import synced activities into the history table")
    parser.add_argument("--owner-id", required=True, help="Existing athlete owner ID")
    parser.add_argument("--apply", action="store_true", help="Write the imported activities")
    parser.add_argument("--max-seconds", type=float)
    parser.add_argument("--max-rss-mb", type=int)
    parser.add_argument("--min-cgroup-headroom-mb", type=int)
    parser.add_argument("--stop-file", type=Path)
    args = parser.parse_args(argv)

    limits = (args.max_seconds, args.max_rss_mb, args.min_cgroup_headroom_mb, args.stop_file)
    if any(value is None for value in limits):
        parser.error("backfill requires --max-seconds, --max-rss-mb, --min-cgroup-headroom-mb and --stop-file")
    if not math.isfinite(args.max_seconds) or args.max_seconds <= 0 or args.max_rss_mb <= 0 or args.min_cgroup_headroom_mb <= 0:
        parser.error("resource limits must be positive")

    watchdog: ResourceWatchdog | None = None
    try:
        with SignalStopper() as signals:
            watchdog = ResourceWatchdog(
                max_seconds=args.max_seconds,
                max_rss_bytes=args.max_rss_mb * 1024 * 1024,
                min_cgroup_headroom_bytes=args.min_cgroup_headroom_mb * 1024 * 1024,
                stop_file=args.stop_file,
                signal_stopper=signals,
                resource_probe=read_resource_metrics,
            )
            watchdog.start()
            try:
                if args.apply:
                    ensure_activity_schema(
                        connection_callback=watchdog.attach_connection,
                        progress_callback=watchdog.raise_if_aborted,
                    )
                    watchdog.raise_if_aborted()
                result = backfill_sync_history(
                    args.owner_id,
                    dry_run=not args.apply,
                    connection_callback=watchdog.attach_connection,
                    progress_callback=watchdog.raise_if_aborted,
                )
                watchdog.raise_if_aborted()
            finally:
                watchdog.stop()
            result["elapsed_seconds"] = round(time.monotonic() - watchdog.started_at, 3)
            result["peak_rss_bytes"] = watchdog.peak_rss_bytes
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except BackfillAborted as error:
        print(f"backfill aborted: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("backfill aborted: interrupt received", file=sys.stderr)
        return 130
    except Exception:
        if watchdog:
            try:
                watchdog.raise_if_aborted()
            except BackfillAborted as error:
                print(f"backfill aborted: {error}", file=sys.stderr)
                return 2
        print("backfill failed; details suppressed", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
