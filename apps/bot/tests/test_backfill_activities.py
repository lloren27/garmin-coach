"""Safety controls for the historical activity backfill command."""
from __future__ import annotations

import os
import json
from pathlib import Path
import signal
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from unittest.mock import MagicMock, patch

from scripts import backfill_activities as cli


class FakeSignalStopper:
    def __init__(self) -> None:
        self.stop_event = threading.Event()
        self.reason = None


class BackfillSafetyTests(unittest.TestCase):
    def test_apply_requires_limits_and_uses_watchdog_callbacks(self):
        metrics = {"rss_bytes": 1024, "memory_current_bytes": 1024,
                   "memory_max_bytes": 10 * 1024 * 1024}
        stdout = StringIO()
        with patch.object(cli, "read_resource_metrics", return_value=metrics), \
                patch.object(cli, "ensure_activity_schema") as schema, \
                patch.object(cli, "backfill_sync_history", return_value={"dry_run": False}) as backfill, \
                redirect_stdout(stdout):
            code = cli.main(["--owner-id", "owner-a", "--apply", "--max-seconds", "10",
                             "--max-rss-mb", "10", "--min-cgroup-headroom-mb", "1",
                             "--stop-file", "/tmp/backfill-apply-stop-test"])
        self.assertEqual(code, 0)
        self.assertTrue(callable(schema.call_args.kwargs["connection_callback"]))
        self.assertTrue(callable(backfill.call_args.kwargs["progress_callback"]))
        self.assertFalse(backfill.call_args.kwargs["dry_run"])
        self.assertEqual(json.loads(stdout.getvalue())["peak_rss_bytes"], 1024)

    def test_nonfinite_runtime_is_rejected(self):
        for value in ("nan", "inf", "-inf"):
            with self.subTest(value=value), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit) as caught:
                    cli.main(["--owner-id", "owner-a", "--max-seconds", value,
                              "--max-rss-mb", "10", "--min-cgroup-headroom-mb", "1",
                              "--stop-file", "/tmp/backfill-stop-test"])
                self.assertEqual(caught.exception.code, 2)

    def test_reads_process_and_cgroup_memory_metrics(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            proc_status = root / "status"
            cgroup = root / "cgroup"
            cgroup.mkdir()
            proc_status.write_text("Name:\tpython\nVmRSS:\t512 kB\n", encoding="utf-8")
            (cgroup / "memory.max").write_text("1048576\n", encoding="utf-8")
            (cgroup / "memory.current").write_text("262144\n", encoding="utf-8")

            metrics = cli.read_resource_metrics(proc_status, cgroup)

        self.assertEqual(metrics, {
            "rss_bytes": 512 * 1024,
            "memory_current_bytes": 262144,
            "memory_max_bytes": 1048576,
        })

    def test_missing_cgroup_metrics_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            status = root / "status"
            status.write_text("VmRSS:\t512 kB\n", encoding="utf-8")
            with self.assertRaises(cli.ResourceMetricsError):
                cli.read_resource_metrics(status, root / "missing")

    def test_stop_file_cancels_attached_connection(self):
        with tempfile.TemporaryDirectory() as directory:
            stop_file = Path(directory) / "stop"
            safe_metrics = lambda: {
                "rss_bytes": 1024,
                "memory_current_bytes": 1024,
                "memory_max_bytes": 1024 * 1024,
            }
            watchdog = cli.ResourceWatchdog(
                max_seconds=30,
                max_rss_bytes=1024 * 1024,
                min_cgroup_headroom_bytes=1024,
                stop_file=stop_file,
                signal_stopper=FakeSignalStopper(),
                resource_probe=safe_metrics,
                interval_seconds=0.01,
            )
            connection = MagicMock()
            watchdog.start()
            watchdog.attach_connection(connection)
            try:
                stop_file.touch()
                deadline = time.monotonic() + 1
                while connection.cancel.call_count == 0 and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(connection.cancel.call_count, 1)
                with self.assertRaisesRegex(cli.BackfillAborted, "stop file"):
                    watchdog.raise_if_aborted()
            finally:
                watchdog.stop()

    def test_runtime_limit_cancels_attached_connection(self):
        watchdog = cli.ResourceWatchdog(
            max_seconds=30,
            max_rss_bytes=1024 * 1024,
            min_cgroup_headroom_bytes=1024,
            stop_file=Path("/path-that-does-not-exist"),
            signal_stopper=FakeSignalStopper(),
            resource_probe=lambda: {
                "rss_bytes": 1024,
                "memory_current_bytes": 1024,
                "memory_max_bytes": 1024 * 1024,
            },
        )
        connection = MagicMock()
        watchdog.started_at -= 31
        with self.assertRaisesRegex(cli.BackfillAborted, "maximum runtime"):
            watchdog.start()
        with self.assertRaisesRegex(cli.BackfillAborted, "maximum runtime"):
            watchdog.attach_connection(connection)
        connection.cancel.assert_called_once_with()

    def test_rss_and_cgroup_limits_cancel_attached_connection(self):
        for metrics, message in (
            ({"rss_bytes": 2048, "memory_current_bytes": 1024, "memory_max_bytes": 1024 * 1024}, "RSS limit"),
            ({"rss_bytes": 1024, "memory_current_bytes": 1024 * 1024, "memory_max_bytes": 1024 * 1024}, "headroom"),
            ({"rss_bytes": 1024}, "resource metrics unavailable"),
        ):
            with self.subTest(message=message):
                watchdog = cli.ResourceWatchdog(
                    max_seconds=30,
                    max_rss_bytes=1024,
                    min_cgroup_headroom_bytes=1024,
                    stop_file=Path("/path-that-does-not-exist"),
                    signal_stopper=FakeSignalStopper(),
                    resource_probe=lambda: metrics,
                )
                connection = MagicMock()
                with self.assertRaisesRegex(cli.BackfillAborted, message):
                    watchdog.start()
                with self.assertRaisesRegex(cli.BackfillAborted, message):
                    watchdog.attach_connection(connection)
                connection.cancel.assert_called_once_with()

    def test_signal_waiter_turns_received_signals_into_stop_requests(self):
        for received in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=received):
                with patch.object(signal, "sigwait", return_value=received):
                    with cli.SignalStopper() as stopper:
                        self.assertTrue(stopper.stop_event.wait(1))
                        self.assertIn(signal.Signals(received).name, stopper.reason)

    @unittest.skipUnless(sys.platform == "linux", "real sigwait delivery is verified in Linux")
    def test_signal_waiter_receives_process_signal(self):
        with cli.SignalStopper() as stopper:
            os.kill(os.getpid(), signal.SIGTERM)
            self.assertTrue(stopper.stop_event.wait(1))
            self.assertEqual(stopper.reason, "received SIGTERM")

    def test_cli_suppresses_database_error_details(self):
        metrics = {
            "rss_bytes": 1024,
            "memory_current_bytes": 1024,
            "memory_max_bytes": 10 * 1024 * 1024,
        }
        stderr = StringIO()
        with patch.object(cli, "read_resource_metrics", return_value=metrics), \
                patch.object(cli, "backfill_sync_history", side_effect=RuntimeError("postgres://secret")), \
                redirect_stderr(stderr):
            code = cli.main([
                "--owner-id", "owner-a", "--max-seconds", "10", "--max-rss-mb", "10",
                "--min-cgroup-headroom-mb", "1", "--stop-file", "/tmp/backfill-stop-test",
            ])

        self.assertEqual(code, 1)
        self.assertNotIn("secret", stderr.getvalue())
        self.assertIn("details suppressed", stderr.getvalue())
