"""Event decoding tests with synthetic local structures, no live Windows session."""
import ctypes as c
import unittest

from framekite.diagnostics import game_present as dxgi


class GameClockTests(unittest.TestCase):
    def test_only_selected_pid_and_successfully_paired_presents(self):
        clock = dxgi.GamePresent(45)
        clock._frequency = 1000
        data = (dxgi.U64 * 2)(123, 0)
        fields = dict(pid=45, id=42, opcode=1, qpc=1234, length=16,
                      data=c.addressof(data), provider=dxgi.GUID.from_buffer_copy(dxgi.DXGI))
        for other in [dict(pid=44), dict(id=43), dict(opcode=2), dict(version=1), dict(length=8),
                      dict(data=0), dict(qpc=0), dict(flags=0x20), dict(provider=dxgi.GUID())]:
            clock._receive(c.pointer(dxgi._Event(**{**fields,**other})))
        self.assertEqual(clock.drain(), [])
        ptr = c.pointer(dxgi._Event(**fields))
        data[1] = dxgi.DXGI_PRESENT_TEST
        clock._receive(ptr)
        data[1] = 0
        clock._receive(ptr)
        self.assertEqual(clock.drain(), [])
        status = dxgi.U32()
        clock._receive(c.pointer(dxgi._Event(**{**fields, "id":43, "opcode":2,
                      "length":4, "qpc":1300, "data":c.addressof(status)})))
        self.assertEqual(clock.drain(), [(1.234,123)])
        self.assertEqual(clock.drain(), [])
        clock.close()

    def test_missing_pid_cannot_start_unfiltered_trace(self):
        for pid in (-1, 0, 2**32, True):
            with self.assertRaises(ValueError):
                dxgi.GamePresent(pid)
            with self.assertRaises(ValueError):
                dxgi.GamePresent(12,pid)
        with self.assertRaises(ValueError):
            dxgi.GamePresent(12,12)

    def test_two_clocks_exclude_occluded_failed_test_and_unmatched_returns(self):
        clock = dxgi.GamePresent(45,46)
        clock._frequency = 1000
        def event(pid, tid, at, status=None, flags=0):
            data = (dxgi.U64 * 2)(123 if status is None else status,flags)
            ev = dxgi._Event(pid=pid,tid=tid,id=42 if status is None else 43,
                             opcode=1 if status is None else 2,qpc=at,
                             length=16 if status is None else 4,data=c.addressof(data),
                             provider=dxgi.GUID.from_buffer_copy(dxgi.DXGI))
            clock._receive(c.pointer(ev))
        for status in (*dxgi.NOT_PRESENTED,0x887A0001):
            event(45,1,1000)
            event(45,1,1001,status)
        event(45,1,1002)
        event(45,1,1003,flags=1)
        event(45,1,1004,0)
        event(45,1,1005)
        event(46,1,1006)
        event(47,1,1007,0)
        event(45,2,1008,0)
        event(46,1,1010,0)
        event(45,1,1011,0)
        event(45,1,1012,0)
        self.assertEqual(clock.drain_output(),[(1.006,123)])
        self.assertEqual(clock.drain(),[(1.005,123)])
        self.assertEqual(clock.drain_output(),[])
