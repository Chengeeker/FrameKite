"""In-memory Windows pipe checks. No GUI, game, engine or trace file."""
import ctypes
import threading
import time
import unittest
from unittest.mock import patch

from framekite.diagnostics import frame_trace as trace


HEADER = b"t,generated,content,sequence,ready,source,code,id,shown_id,shown_at,phase,pair_code\r\n"


def row(t, generated=0, source=0):
    return f"{t},{generated},7.1,22,7.2,{source},99,16,15,7.3,1.0000,123\r\n".encode()


class FrameTraceTests(unittest.TestCase):
    def setUp(self):
        self.trace = trace.FrameTrace()
        self.addCleanup(self.trace.close)
        self.env = {"lf_fg_trace": "old.csv", "KEEP": "ok"}

    def start(self):
        self.trace.configure(self.env)
        self.assertNotIn("lf_fg_trace", self.env)
        self.assertEqual(self.env["KEEP"], "ok")
        name = self.env["LF_FG_TRACE"]
        self.assertTrue(name.startswith("\\\\.\\pipe\\"))
        return name

    def collect(self, count):
        result = []
        until = time.monotonic() + 2
        while len(result) < count and time.monotonic() < until:
            result.extend(self.trace.drain())
            time.sleep(.005)
        self.assertEqual(len(result), count)
        return result

    def test_parser(self):
        self.assertEqual(trace._parse(row(9827.211, 1, 0)), (9827.211, True, 0.0))
        self.assertEqual(trace._parse(row(9827.3, 0, 9827.25)), (9827.3, False, 9827.25))
        for bad in (HEADER, b"", b"1,1", row(1, 2), row(0), row(-4), row("NaN"),
                    row("Inf"), row(10, 1, -2), row(1, 0, "bad"), row(4, 0, "inf")):
            self.assertIsNone(trace._parse(bad))

    def test_split_header_rows_and_oversize_input(self):
        with open(self.start(), "wb", buffering=0) as writer:
            writer.write(HEADER[:20])
            writer.write(HEADER[20:] + row(5, 0, 4.98) + b"x"*32768)
            writer.write(row(5.5) + row(6, 1)[:-1])
            self.assertEqual(self.collect(1), [(5., False, 4.98)])
            writer.write(b"\n" + row(6.1, 0, 6.05))
            self.assertEqual(self.collect(2), [(6., True, 0.), (6.1, False, 6.05)])
            self.assertEqual(self.trace.drain(), [])

    def test_ucrt_stream_as_used_by_the_presenter(self):
        # Match the upstream fopen_s(..., "w") and its default buffering.
        crt = ctypes.CDLL("ucrtbase")
        file = ctypes.c_void_p()
        crt.fopen_s.argtypes = (ctypes.POINTER(ctypes.c_void_p), ctypes.c_char_p, ctypes.c_char_p)
        crt.fwrite.argtypes = (ctypes.c_char_p, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_void_p)
        crt.fwrite.restype = ctypes.c_size_t
        crt.fclose.argtypes = (ctypes.c_void_p,)
        path = self.start().encode("ascii")
        self.assertEqual(crt.fopen_s(ctypes.byref(file), path, b"w"), 0)
        try:
            payload = HEADER + b"".join(row(i, i % 2) for i in range(1, 4001))
            self.assertEqual(crt.fwrite(payload, 1, len(payload), file), len(payload))
            end = time.monotonic() + 2
            first = []
            while not first and time.monotonic() < end:
                first = self.trace.drain()
                time.sleep(.005)
            self.assertTrue(first, "no output before fclose")
        finally:
            crt.fclose(file)
        rows = first + self.collect(4000 - len(first))
        self.assertEqual(rows, [(float(i), bool(i % 2), 0.) for i in range(1, 4001)])

    def test_reconnect_and_discard_partial_line(self):
        name = self.start()
        for i in range(1, 9, 2):
            with open(name, "wb") as first:
                first.write(HEADER + row(i) + b"invalid,")
            with open(name, "wb") as next_writer:
                next_writer.write(row(i+1, 1))
            self.assertEqual(self.collect(2), [(i, False, 0.), (i+1, True, 0.)])

    def test_paused_consumer_does_not_block_writer_or_grow_queue(self):
        name = self.start()
        errors = []
        sent = threading.Event()

        def producer():
            try:
                with open(name, "wb") as writer:
                    writer.write(HEADER + row(1) * 64000 + row(2, 1))
            except OSError as exc:
                errors.append(exc)
            finally:
                sent.set()

        thread = threading.Thread(target=producer, daemon=True)
        thread.start()
        self.assertTrue(sent.wait(4), "trace blocked a producer while drain() was paused")
        self.assertFalse(errors)
        end = time.monotonic() + 2
        while time.monotonic() < end:
            with self.trace._lock:
                if self.trace._frames and self.trace._frames[-1][0] == 2:
                    break
            time.sleep(.005)
        rows = self.trace.drain()
        self.assertEqual(len(rows), self.trace._frames.maxlen)
        self.assertEqual(rows[-1], (2., True, 0.))

    def test_idle_and_connected_cancellation(self):
        name = self.start()
        with open(name, "wb", buffering=0) as writer:
            writer.write(row(10))
            self.collect(1)
            self.trace.close()
            self.trace.close()
            self.assertFalse(self.trace._thread.is_alive())
        with self.assertRaises(OSError):
            open(name, "rb")

    def test_unique_names_and_no_client(self):
        other = trace.FrameTrace()
        self.addCleanup(other.close)
        env = {}
        other.configure(env)
        self.assertNotEqual(self.start(), env["LF_FG_TRACE"])
        self.trace.close()
        self.assertFalse(self.trace._thread.is_alive())
        self.assertEqual(self.trace.drain(), [])

    def test_server_error_is_optional_and_removes_inherited_trace(self):
        with patch.object(trace.win, "CreateNamedPipe", side_effect=OSError("test")):
            self.trace.configure(self.env)
        self.assertEqual(self.env, {"KEEP": "ok"})
        self.assertEqual(self.trace.drain(), [])
        self.trace.close()

    def test_partial_setup_failure_releases_first_listener(self):
        create = trace._listener
        names = []

        def fail_second(name, first=False):
            if first:
                names.append(name)
                return create(name, first)
            raise OSError("test")

        with patch.object(trace, "_listener", fail_second):
            self.trace.configure(self.env)
        self.assertEqual(self.env, {"KEEP": "ok"})
        with self.assertRaises(OSError):
            open(names[0], "wb")


if __name__ == "__main__":
    unittest.main()
