"""Offline checks of the isolated fullscreen harness. No browser or GPU."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

try:
    from tests.checks import check_video_fullscreen as lab
except ModuleNotFoundError as exc:
    if exc.name != "numpy":
        raise
    lab = None


@unittest.skipIf(lab is None, "optional video analysis NumPy is not installed")
class FullscreenTraceTests(unittest.TestCase):
    def test_page_is_opt_in_and_keeps_the_automatic_site(self):
        from tests.checks.check_video_sites import Lab

        def fake_init(obj, *args):
            obj.token = "test"
        with patch.object(Lab, "__init__", fake_init):
            plain = lab.FullscreenLab().page(0)
            case = lab.FullscreenLab(maximized=True, danmaku=True)
            page = case.page(0).decode()
            paused = lab.FullscreenLab(danmaku=True,pause_exit=True).page(0).decode()
        self.assertNotIn("v.pause()", page)
        self.assertIn("v.pause(); await document.exitFullscreen();", paused)
        self.assertEqual(paused.count("setTimeout(()=>v.play(),6000)"),1)
        self.assertNotIn(b'id="cue"', plain)
        self.assertIn('id="stream"', page)
        self.assertNotIn("cue.style.transform", page)
        self.assertIn('querySelector("#cue").classList.add("back")', page)
        self.assertNotIn("location.replace(next)", page)
        self.assertEqual(case.rules, {"danmu.localhost": "both"})

    def test_markers_do_not_depend_on_the_other_layer(self):
        video = lab.np.zeros((1280,4), dtype="uint8")
        comment = video.copy()
        video[244:268,:3] = (127,48,255)
        video[1100:1120,:3] = (250,59,7)
        comment[320:340,:3] = (255,234,12)
        back, x, disc, text = lab.positions(video, comment)
        self.assertFalse(back)
        self.assertEqual((disc,text), (None,330))  # too narrow to count as the disc
        video[216:296,:3] = (127,48,255)
        video[1100:1120,:3] = (0,196,255)
        comment[:] = 0
        self.assertEqual(lab.positions(video, comment), (True,x,256,None))

    def test_duplicate_and_missing_positions_are_not_motion(self):
        rows = [(t,False,0,x,None) for t,x in ((0,2),(.1,2),(.5,None),(.8,2),(.9,5))]
        self.assertEqual(lab.motion(rows,3,0,1), dict(samples=4,hz=1,longest_hold_ms=900))
        self.assertEqual(lab.motion(rows,4,0,1)["samples"], 0)

    def test_return_color_does_not_prove_motion(self):
        rows = [(.95,False,8,1), (1.1,False,42,8), (1.2,True,20,10), (1.4,True,25,10)]
        self.assertIsNone(lab.recovery(rows,1)["moving_ms"])
        rows.append((1.75,True,25,19))
        self.assertEqual(lab.recovery(rows,1),
                         dict(first_back_ms=200,moving_ms=750,transition_gap_ms=250))

    def test_hidden_time_does_not_count_as_covered_wait(self):
        samples = [(1,"aligned",False), (1.1,"mismatch",True), (1.3,"cloaked",True),
                   (1.55,"below",True), (1.65,"aligned",True)]
        result = lab.visibility(samples,1,2,70,150,690)
        self.assertEqual(result["first_hidden_ms"], 300)
        self.assertEqual(result["first_restored_visible_ms"], 650)
        self.assertEqual(result["longest_mismatch_ms"], 200)
        self.assertEqual(result["covered_wait_bound_ms"], 150)
        self.assertEqual(result["states_ms"]["cloaked"], 250)

    def test_output_never_follows_another_browser(self):
        source = SimpleNamespace(target=(20,30))
        stream = lab.Strips(source,[dict(output=50,worker=60,source=(20,99))],browser=object())
        with patch.object(lab.regions,"is_output",return_value=True) as verify:
            self.assertIsNone(stream.target())
            verify.assert_not_called()
            stream.active[-1]["source"] = source.target
            self.assertEqual(stream.target(), (50,60))
            verify.assert_called_once_with(50,60,True)
