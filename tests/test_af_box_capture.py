"""Host-only tests of the issue #72 wire layout, capture CLI and replay CLI."""

import contextlib
import io
import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch


TOOLS = Path(__file__).resolve().parents[1] / "tools"
with patch.object(sys, "path", [str(TOOLS), *sys.path]):
    import s5_dev


def payload(*entries):
    # Bytes 16, 18 and 19 are deliberately nonzero to detect layout mistakes.
    slots = [(-16, -8, 0, 0, 0)] * 3
    for slot, flag, left in entries:
        slots[slot] = (left, -6, left + 40, 34, flag)
    return b"".join(
        struct.pack("<4i4B", x1, y1, x2, y2, 0xAB + slot, flag, 0xCD + slot, 0xEF + slot)
        for slot, (x1, y1, x2, y2, flag) in enumerate(slots)
    )


class Clock:
    def __init__(self):
        self.ns = 0

    def monotonic_ns(self):
        return self.ns

    def sleep(self, seconds):
        self.ns += round(seconds * 1_000_000_000)


class CaptureReplayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.output = Path(temp.name) / "capture.jsonl"
        self.camera = Mock(spec_set=s5_dev.S5PtpClient)
        self.stderr = io.StringIO()

    def capture(self, responses, *options):
        replies = iter(responses)
        clock = Clock()

        def transact(*args, **kwargs):
            clock.sleep(0.001)
            reply = next(replies)
            if isinstance(reply, BaseException):
                raise reply
            return 0x2001, (), reply

        self.camera.transact.side_effect = transact
        args = ["s5_dev.py", "af-boxes", str(self.output),
                "--count", str(len(responses)), "--interval-ms", "50", *options]
        with patch.object(s5_dev, "S5PtpClient", return_value=self.camera), \
                patch.object(s5_dev, "time", clock), patch.object(sys, "argv", args), \
                contextlib.redirect_stderr(self.stderr):
            s5_dev.main()

    def rows(self):
        return [json.loads(line) for line in self.output.read_text(encoding="utf-8").splitlines()]

    def replay(self):
        result = subprocess.run([sys.executable, str(TOOLS / "af_box_replay.py"), str(self.output)],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        return [json.loads(line) for line in result.stdout.splitlines()]

    def test_signed_wire_coordinates_swap_and_crossing_reach_replay(self):
        self.capture([
            payload((0, 1, -2)), payload((0, 1, -1)), payload((0, 1, 0)),
            payload((2, 2, 1), (0, 1, 200)),
            payload((2, 2, 2), (0, 1, 3)), payload((1, 1, 4)),
        ])
        read = call(0x9D04, (0x090C663C, 60), expect_data_in=True)
        self.assertEqual(self.camera.transact.call_args_list, [read] * 6)
        self.camera.open_session.assert_called_once_with()
        self.camera.close.assert_called_once_with()
        rows = self.rows()
        self.assertEqual(rows[0]["boxes"], [
            {"slot": 0, "flag": 1, "rect": [-2, -6, 38, 34]},
            {"slot": 1, "flag": 0, "rect": [-16, -8, 0, 0]},
            {"slot": 2, "flag": 0, "rect": [-16, -8, 0, 0]},
        ])
        self.assertEqual([row["t_ms"] for row in rows], [0, 50, 100, 150, 200, 250])
        self.assertTrue(all(row["end_ms"] == row["t_ms"] + 1 for row in rows))

        decisions = self.replay()
        self.assertEqual([row["slot"] for row in decisions], [None, None, 0, 2, None, None])

    def test_unknown_bytes_are_optional_and_replay_ignores_them(self):
        self.capture(
            [payload((2, 2, -2)), payload((2, 2, -1)), payload((2, 2, 0))],
            "--include-unknown-bytes",
        )
        first = self.rows()[0]["boxes"]
        self.assertEqual(
            [box["unknown_bytes"] for box in first],
            [[0xAB, 0xCD, 0xEF], [0xAC, 0xCE, 0xF0], [0xAD, 0xCF, 0xF1]],
        )
        self.assertEqual([box["flag"] for box in first], [0, 0, 2])
        self.assertEqual([row["slot"] for row in self.replay()], [None, None, 2])

    def test_interrupt_preserves_completed_rows_and_reports_valid_samples(self):
        with self.assertRaises(SystemExit) as exc:
            self.capture([payload(), b"", KeyboardInterrupt(), payload()])
        self.assertEqual(exc.exception.code, 130)
        self.assertIn("Saved 1/4 complete AF samples", self.stderr.getvalue())
        self.assertEqual(self.camera.transact.call_count, 3)
        self.camera.close.assert_called_once_with()
        self.assertEqual(len(self.replay()), 2)

    def test_interrupt_before_first_success_reports_zero(self):
        with self.assertRaises(SystemExit) as exc:
            self.capture([KeyboardInterrupt()])
        self.assertEqual(exc.exception.code, 130)
        self.assertIn("Saved 0/1 complete AF samples", self.stderr.getvalue())
        self.assertEqual(self.rows(), [])
        self.camera.close.assert_called_once_with()

    def test_interrupt_during_write_truncates_only_the_partial_row(self):
        with self.output.open("x", encoding="utf-8", newline="\n") as stream:
            write = stream.write

            def interrupt_second_row(row):
                if not stream.tell():
                    return write(row)
                write(row[:12])
                stream.flush()
                raise KeyboardInterrupt

            with patch.object(Path, "open", return_value=stream), \
                    patch.object(stream, "write", side_effect=interrupt_second_row):
                with self.assertRaises(SystemExit) as exc:
                    self.capture([payload(), payload()])
        self.assertEqual(exc.exception.code, 130)
        self.assertIn("Saved 1/2 complete AF samples", self.stderr.getvalue())
        self.assertEqual(len(self.replay()), 1)
        self.camera.close.assert_called_once_with()

    def test_busy_and_short_read_leave_gaps_and_allow_next_read(self):
        self.capture([s5_dev.PtpError("busy", 0x2019), b"\x00" * 59, payload((1, 2, 1))])
        busy, short, complete = self.rows()
        self.assertIsNone(busy["boxes"])
        self.assertIn("busy", busy["error"])
        self.assertIsNone(short["boxes"])
        self.assertIn("59", short["error"])
        self.assertEqual(complete["boxes"][1]["flag"], 2)
        self.camera.close.assert_called_once_with()

    def test_disconnect_records_final_error_and_closes_session(self):
        with self.assertRaises(SystemExit) as exc:
            self.capture([payload(), OSError("disconnected"), payload()])
        self.assertNotEqual(exc.exception.code, 0)
        self.assertEqual(self.camera.transact.call_count, 2)
        self.camera.close.assert_called_once_with()
        first, last = self.rows()
        self.assertEqual(len(first["boxes"]), 3)
        self.assertIsNone(last["boxes"])
        self.assertIn("disconnected", last["error"])

    def test_timeout_without_message_produces_a_replayable_gap(self):
        with self.assertRaises(SystemExit) as exc:
            self.capture([TimeoutError(), payload()])
        self.assertNotEqual(exc.exception.code, 0)
        self.camera.close.assert_called_once_with()
        self.assertEqual(self.camera.transact.call_count, 1)
        row, = self.rows()
        self.assertIsNone(row["boxes"])
        self.assertTrue(row["error"])
        decision, = self.replay()
        self.assertIsNone(decision["slot"])
        self.assertEqual(decision["reason"], "read_error")

    def test_existing_file_survives_without_read(self):
        self.output.write_bytes(b"existing trace")
        with self.assertRaises(SystemExit) as exc:
            self.capture([payload()])
        self.assertNotEqual(exc.exception.code, 0)
        self.assertEqual(self.output.read_bytes(), b"existing trace")
        self.camera.transact.assert_not_called()


if __name__ == "__main__":
    unittest.main()
