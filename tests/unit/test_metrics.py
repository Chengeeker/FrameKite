import unittest
from unittest.mock import patch,Mock
from framekite.diagnostics.live_metrics import FrameRates, LiveTools, marked_pacing, same_output
from framekite.diagnostics.session_record import SessionRecord


class RateTests(unittest.TestCase):
    def test_fps_reacts_to_speed_change_without_losing_the_slow_frame(self):
        rates = FrameRates()
        rates.add((1+i/120,False,0) for i in range(241))
        rates.add((3.1+i/60,False,0) for i in range(30))
        self.assertEqual(rates.sample()["fps"],60)
        self.assertLess(rates.sample()["low"],30)
        rates.add((3.6+i/120,False,0) for i in range(70))
        self.assertEqual(rates.sample()["fps"],120)
        self.assertLess(rates.sample()["low"],40)

    def test_overlap_validation_ignores_latency_but_rejects_wrong_swapchain(self):
        trace = [1+i/240 for i in range(241)]
        self.assertTrue(same_output([1.2+i/240 for i in range(241)],trace))
        self.assertFalse(same_output([1.2+i/120 for i in range(121)],trace))
        self.assertFalse(same_output([1.8+i/240 for i in range(241)],trace))
        self.assertFalse(same_output(trace[:4],trace))
        self.assertFalse(same_output([],trace))

    def test_mark_pacing_counts_only_first_generated_after_real(self):
        rows = [[0,0,0],[1,1000000,1],[9,0,0]]
        rows += [[10+i/300,15000 if i==0 else 3000,int(i%4!=3)] for i in range(100)]
        rows += [[11,0,1],[16,900000,1]]
        report = dict(marker_seconds=10,frames=rows)
        self.assertEqual(marked_pacing(report),dict(count=1,first=1,real_only=0,mean_ms=15))
        rows[3][2]=0
        self.assertEqual(marked_pacing(report)["first"],0)
        self.assertEqual(marked_pacing(report)["real_only"],1)
        for invalid in (None,[],rows[:50],rows+[[9,-11,0]],rows+[{}],rows+[[None,1,1]]):
            self.assertIsNone(marked_pacing(dict(report,frames=invalid)))

    def test_each_row_has_independent_frame_times_and_warmup(self):
        rows = FrameRates()
        rows.add((1+i/180, i%3 != 0, 0) for i in range(200))
        first = rows.sample()
        self.assertEqual(first,dict(fps=180,low=180,base=60,base_low=None))
        rows.add((1+i/180, i%3 != 0, 0) for i in range(200,600))
        self.assertEqual(rows.sample(),dict(fps=180,low=180,base=60,base_low=60))

    def test_four_presents_per_real_frame_do_not_guarantee_four_times_low(self):
        # Each of the first four 20 ms source intervals has a single slow
        # 14.29 ms Present interval. The remaining 96 intervals are uniform.
        t = 1.
        frames = [(t,False,0)]
        for i in range(100):
            gap = 1/50 if i < 4 else 1/60
            slow = 1/70 if i < 4 else gap/4
            for offset in range(3):
                frames.append((t+slow+offset*(gap-slow)/3,True,0))
            t += gap
            frames.append((t,False,0))
        rows = FrameRates()
        rows.add(frames)
        self.assertEqual(rows.sample(), dict(fps=240,low=70,base=60,base_low=50))

    def test_low_uses_mean_of_slowest_one_percent_and_ages_out(self):
        rows = FrameRates()
        t = 1
        rows.add([(t,False,0)])
        for gap in [.06,.04]+[.01]*198:
            t += gap
            rows.add([(t,False,0)])
        self.assertEqual(rows.sample(),dict(fps=100,low=20,base=100,base_low=20))
        rows.add((t+i/100, False,0) for i in range(1,3200))
        self.assertEqual(rows.sample()["low"],100)
        self.assertLessEqual(len(rows.output),3001)

    def test_discontinuity_resets_and_invalid_times_are_not_fps(self):
        rows = FrameRates()
        rows.add((i/100,False,0) for i in range(1,200))
        rows.add([(0,False,0),(float("nan"),False,0),(1.99,True,0)])
        self.assertEqual(rows.sample()["base_low"],100)
        rows.add([(0.1,False,0)])
        self.assertTrue(all(value is None for value in rows.sample().values()))

    def test_stable_game_jittery_capture_and_late_presents_are_independent(self):
        rows = FrameRates()
        # At 100 FPS one gap reaches 20 ms on capture and 40 ms downstream.
        rows.add((1.1+i*.01+(.03 if i>=50 else 0),False,
                  1+i*.01+(.01 if i>=50 else 0)) for i in range(101))
        rows.add_game(((1+i*.01,7) for i in range(101)),1,2.15)
        sample = rows.hud_sample(2.15)
        self.assertEqual((sample["base_source"],sample["base"],sample["base_low"]),("game",100,100))
        self.assertEqual((sample["capture_low"],sample["present_low"],sample["low"]),(50,25,25))
        sample = rows.hud_sample(4)
        self.assertEqual((sample["base_source"],sample["base_low"]),("capture",50))

    def test_capture_deduplicates_and_ignores_invalid_or_generated_sources(self):
        rows = FrameRates()
        rows.add([(1.01,False,1),(1.02,True,1.015),(1.03,False,1),(1.04,False,0),
                  (1.05,False,.99),(1.06,False,2),(1.07,False,1.06)])
        self.assertEqual(list(rows.capture),[1,1.06])
        self.assertEqual(rows.hud_sample(1.08)["base_source"],"capture")
        self.assertIsNone(rows.hud_sample(1.08)["base_low"])
        rows.add([(.1,False,.09)])
        self.assertEqual(list(rows.capture),[.09])

    def test_stopped_capture_timestamps_fall_back_to_live_real_presents(self):
        rows = FrameRates()
        rows.add((1+i/120,False,.99+i/120 if i%2==0 else 0) for i in range(241))
        live = rows.hud_sample(3)
        self.assertEqual((live["base_source"],live["base"],live["base_low"]),("capture",60,60))
        rows.add((3+i/120,False,0) for i in range(1,100))
        fallback = rows.hud_sample(3.83)
        self.assertEqual((fallback["base_source"],fallback["base"],fallback["base_low"]),
                         ("present",120,120))
        self.assertNotIn("capture_low",fallback)

    def test_game_chains_never_merge_or_bridge_a_reset(self):
        rows = FrameRates()
        rows.add_game([(1,1),(1.1,1),(100,1)]+[(2+i/120,1) for i in range(241)]
                      +[(2+i/60,2) for i in range(121)],2,4)
        self.assertEqual(rows.hud_sample(4)["base_low"],120)
        rows.add_game([(4+i/60,2) for i in range(150)],2,6.5)
        self.assertEqual(rows.hud_sample(6.5)["base_low"],60)
        rows.add_game([],2,40)
        self.assertFalse(rows.chains)

    def test_abandoned_picture_cannot_be_attached_to_a_later_mark(self):
        tools = LiveTools()
        meter = Mock()
        tools.proof = Mock()
        tools.proof.poll.side_effect = [None,None,b"late"]
        tools.requests.put((10,5.75))
        tools._pictures(meter,1)
        tools._pictures(meter,7)
        tools.requests.put((11,11.75))
        tools._pictures(meter,7.1)
        self.assertTrue(all(c.args[0]=="unavailable" for c in meter.report.call_args_list))
        tools.proof.request.assert_called_once_with("generated")


class LiveRateTests(unittest.TestCase):
    def setUp(self):
        self.tools = LiveTools()
        self.tools.trace = Mock()
        self.tools.failures = []
        self.meter = Mock()
        self.reset(1)

    def reset(self, at):
        with patch("framekite.diagnostics.live_metrics.time.monotonic", return_value=at):
            self.tools.reset_rates()

    def tick(self, now, records):
        self.meter.report.reset_mock()
        self.tools.trace.drain.return_value = records
        self.tools.tick(self.meter,now)
        if not records:
            return
        self.meter.report.assert_called_once()
        self.assertEqual(self.meter.report.call_args.args, ("rates",))
        values = self.meter.report.call_args.kwargs.copy()
        self.assertEqual(values.pop("frames"), records)
        return values

    def test_startup_after_slow_initialization_and_per_stream_warmup(self):
        frames = [(6,False,0)] + [(7+i/240,i%4!=0,0) for i in range(121)]
        sample = self.tick(7.5,frames)
        self.assertEqual(sample,dict(fps=240,low=240,base=60,base_low=None,
                                     base_source="present",present_low=None))
        rest = [(7+i/240,i%4!=0,0) for i in range(121,401)]
        self.assertEqual(self.tick(8.7,rest)["base_low"], 60)

    def test_fast_path_uses_distinct_pids_and_never_replays_its_frames_to_pacing(self):
        self.tools.game_pid,self.tools.worker_pid = 4,5
        self.addCleanup(self.tools.close)
        with patch("framekite.diagnostics.game_present.GamePresent") as game, patch("framekite.diagnostics.live_metrics.time.monotonic",return_value=3):
            game.return_value.drain.return_value = [(1+i/90,42) for i in range(181)]
            game.return_value.drain_output.return_value = [(1+i/180,43) for i in range(361)]
            frames = [(1+i/180,i%2!=0,0) for i in range(341)]
            self.tools.trace.drain.return_value = frames
            self.assertEqual(self.tools.tick(self.meter,3),frames)
            game.assert_called_once_with(4,5)
            self.meter.report.assert_any_call("instant",fps=180,base=90,stamp=3,base_stamp=3)
            self.assertEqual(self.tools.tick(self.meter,3.11),())
            self.tools.trace.drain.assert_called_once()
            self.assertEqual(self.meter.report.call_count,2)
            self.assertIsNone(self.tools._fast_sample(4))
            self.tools.reset_rates()
            self.assertIsNone(self.tools._fast_sample(3))

    def test_reset_filters_late_batches_and_preserves_diagnostic_trace(self):
        old = [(1+i/120,i%2!=0,0) for i in range(301)]
        self.assertEqual(self.tick(3.5,old)["low"],120)
        self.reset(4)
        # Records drained after the switch can still be from the old worker.
        sample = self.tick(4.1,[(3.6,False,0)])
        self.assertTrue(all(sample[k] is None for k in ("fps","low","base","base_low")))
        mixed = [(3.8,True,0),(4.4,False,0),(4.42,True,0)]
        current = [(5.5+i/240,i%4!=0,0) for i in range(481)]
        self.assertEqual(self.tick(7.5,mixed+current),dict(fps=240,low=240,base=60,base_low=60,
                                                          base_source="present",present_low=60))
        self.assertEqual(self.tools.rates.real[0],5.5)
        log = SessionRecord({},180,True)
        log.accept(dict(type="rates",**self.meter.report.call_args.kwargs))
        self.assertEqual(log.intervals[3][1],1_080_000)

    def test_focus_return_resets_but_a_foreground_stall_is_not_trimmed(self):
        """A stall long enough to be a suspension must not become a slow frame.

        The old rule ranked the worst 1% of intervals over the whole history, so
        one 2.3 s gap while the window was away pinned Low to ~1 fps and it
        never recovered. Only the recent window is scored now.
        """
        old = [(1+i/100,False,0) for i in range(251)]
        self.tick(3.5,old)
        self.tick(5.8,[])
        # The 2.3 s gap is outside the scoring window, so the steady 100 fps
        # stream is what remains.
        self.assertEqual(self.tick(6.1,[(6,False,0)])["low"],100)
        self.reset(7)
        new = [(8+i/100,False,0) for i in range(201)]
        self.assertEqual(self.tick(10,new),dict(fps=100,low=100,base=100,base_low=100,
                                                base_source="present",present_low=100))

    def test_optional_game_clock_access_denied_does_not_retry_or_hide_output(self):
        self.tools.game_pid = 77
        with patch("framekite.diagnostics.game_present.GamePresent") as game:
            failure = PermissionError()
            failure.winerror = 5
            game.return_value.start.side_effect = failure
            for start in (1,3):
                sample = self.tick(start+2,[(start+i/90+.01,False,start+i/90) for i in range(180)])
                self.assertEqual((sample["base_source"],sample["base_low"],sample["low"]),("capture",90,90))
                self.assertEqual(sample["game_error"],5)
            game.assert_called_once_with(77)
            game.return_value.close.assert_called_once()

    def test_session_uses_game_clock_and_does_not_log_chain_handles(self):
        self.tools.game_pid = 77
        with patch("framekite.diagnostics.game_present.GamePresent") as game, patch("framekite.diagnostics.live_metrics.time.monotonic",return_value=3.5):
            game.return_value.drain.return_value = [(1+i/100,123456789) for i in range(251)]
            sample = self.tick(3.5,[(1+i/180+.01,i%2!=0,1+i/180) for i in range(450)])
            self.assertEqual((sample["base_source"],sample["base_low"],sample["capture_low"]),("game",100,90))
            self.assertEqual(sample["low"],180)
            log = SessionRecord({},180,False)
            log.accept(dict(type="rates",**self.meter.report.call_args.kwargs))
            report,_ = log.take("session")
            self.assertEqual(report["events"][0]["base_source"],"game")
            self.assertNotIn("123456789",str(report))
            self.tools.close()
            game.return_value.close.assert_called_once()


class RecordTests(unittest.TestCase):
    def test_mark_spans_last_minute_and_five_seconds_after(self):
        with patch("framekite.diagnostics.session_record.time.monotonic",return_value=1) as clock:
            r = SessionRecord({"guard":1},180,False)
            r.accept(dict(type="device",gpu="Test",path="private"))
            r.accept(dict(type="source",width=1922,height=1119))
            clock.return_value = 13
            r.accept(dict(type="stats",real=60,generated=120,other="private"))
            clock.return_value = 71
            token = r.mark(True)
            self.assertTrue(token)
            self.assertIsNone(r.mark(True))
            r.accept(dict(type="picture",token=token,frame_kind="real",jpeg=b"frame",
                          requested=71,completed=72))
            clock.return_value = 76
            report,images = r.take("mark")
            self.assertEqual(report["duration"],65)
            self.assertEqual(report["source"],{"width":1922,"height":1119})
            self.assertEqual(images,{"frame-0000.jpg":b"frame"})
            self.assertEqual([e["type"] for e in report["events"]],["stats","mark"])
            self.assertNotIn("private",str(report))
            clock.return_value = 601
            later,images = r.take("session")
            self.assertFalse(images or later["pictures"] or later["events"])
            self.assertEqual(later["duration"],300)

    def test_session_does_not_archive_unrequested_images_or_sensitive_paths(self):
        r = SessionRecord({},180,True)
        token = r.mark(False)
        r.accept(dict(type="picture",token=token,frame_kind="real",jpeg=b"x",requested=0,completed=1))
        self.assertFalse(r.take("mark")[1])
        report,_ = r.take("error","preflight failed C:\\private\\file")
        self.assertNotIn("private",str(report))


if __name__=="__main__":
    unittest.main()
