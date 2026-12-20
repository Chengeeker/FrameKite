import unittest
from unittest.mock import Mock
from framekite.game.turn_guard import TurnGuard


class TurnTests(unittest.TestCase):
    def setUp(self):
        self.guard=TurnGuard()
        self.guard.sensor=Mock(hwnd=1)
        self.applied=dict(guard=1,adaptive=0,multiplier=6)
        self.meter=Mock()

    def tick(self,t,d,focus=True,monitor=True):
        self.guard.sensor.read.return_value=d
        self.guard.update(t,self.applied,focus,self.meter,monitor=monitor)

    def events(self):
        return [c.kwargs for c in self.meter.report.call_args_list if c.args==("turn",)]

    def test_two_way_pan_does_not_thrash_or_change_profile(self):
        for i in range(50):
            self.tick(i*.01,4)
        self.assertFalse(self.guard.active)
        self.tick(.51,90)
        self.assertTrue(self.guard.active)
        for i in range(5):
            self.tick(.61+i*.1,36)
        self.tick(1.40,0)
        self.assertTrue(self.guard.active)
        self.tick(1.50,0)
        self.assertFalse(self.guard.active)
        self.assertEqual(self.events(),[dict(active=True,multiplier=6),dict(active=False,multiplier=6)])
        self.assertEqual(self.applied,dict(guard=1,adaptive=0,multiplier=6))

    def test_manual_choice_during_pan_is_respected(self):
        self.tick(1,74)
        self.applied["multiplier"]=4
        self.tick(2,0)
        self.assertEqual(self.events(),[dict(active=True,multiplier=6),dict(active=False,multiplier=4)])

    def test_no_motion_reads_outside_smart_protection(self):
        self.tick(1.,88,monitor=False)
        self.applied.update(guard=0)
        self.tick(2.,100)
        self.guard.sensor.read.assert_not_called()
        self.assertFalse(self.events())

    def test_all_fixed_multipliers_survive_repeated_motion(self):
        for multiple in range(3,7):
            self.applied.update(multiplier=multiple)
            self.meter.reset_mock()
            for i in range(40):
                self.tick(multiple*3+i*.01,200)
            self.tick(multiple*3+1.,0)
            self.assertEqual(self.events(),[dict(active=active,multiplier=multiple)
                                            for active in (True,False)])

    def test_auto_2x_off_or_focus_loss_releases_sensor(self):
        for cfg,focus in ((dict(adaptive=1),True),(dict(multiplier=2),True),
                          (dict(guard=0),True),({},False)):
            self.tick(1,72)
            self.applied.update(cfg)
            self.tick(1.01,100,focus)
            self.assertFalse(self.guard.active)
            self.guard.sensor.close.assert_called()
            self.assertEqual([event["active"] for event in self.events()],[True,False])
            self.meter.reset_mock()
            self.applied.update(adaptive=0,multiplier=6,guard=1)

    def test_failure_keeps_multiplier_warns_once(self):
        self.tick(1,90)
        self.guard.sensor.read.side_effect=OSError()
        self.tick(1.01,0)
        self.tick(1.02,0)
        self.assertEqual(self.events(),[dict(active=True,multiplier=6),dict(active=False,multiplier=6)])
        self.assertEqual(sum(c.args==("warning",) for c in self.meter.report.call_args_list),1)
