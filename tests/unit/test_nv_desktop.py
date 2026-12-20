"""Relative-order checks on a simulated desktop. No calls into the user's windows."""
from unittest import TestCase
from unittest.mock import patch
from framekite import nv_desktop as nd


class DesktopIdentityTests(TestCase):
    def test_only_use_the_transparent_nvidia_desktop_layer(self):
        u = self.enterContext(patch.object(nd,"user"))
        k = self.enterContext(patch.object(nd,"kernel"))
        owner = self.enterContext(patch.object(nd,"owner",return_value=9))
        self.enterContext(patch.dict(nd.os.environ,{"ProgramFiles":r"C:\Program Files"}))
        u.FindWindowW.return_value = 20
        u.IsWindowVisible.return_value = True
        u.IsIconic.return_value = False
        flags = nd.TOPMOST|nd.TRANSPARENT|nd.TOOLWINDOW|nd.LAYERED
        u.GetWindowLongW.return_value = flags
        k.OpenProcess.return_value = 123
        path = r"C:\Program Files\NVIDIA Corporation\NVIDIA App\CEF\NVIDIA Overlay.exe"
        def query(handle, flags, dest, size):
            dest.value = path
            return True
        k.QueryFullProcessImageNameW.side_effect = query
        self.assertEqual(nd.desktop_anchor(),20)
        u.FindWindowW.assert_called_once_with(*nd.DESKTOP)
        k.CloseHandle.assert_called_once_with(123)
        owner.side_effect = [9,11]
        self.assertIsNone(nd.desktop_anchor())
        owner.side_effect = None
        path = r"C:\Temp\NVIDIA Overlay.exe"
        self.assertIsNone(nd.desktop_anchor())
        self.assertEqual(k.CloseHandle.call_count,3)
        u.GetWindowLongW.return_value = flags & ~nd.TRANSPARENT
        self.assertIsNone(nd.desktop_anchor())
        self.assertEqual(k.OpenProcess.call_count,3)
        u.SetWindowPos.assert_not_called()


class OverlayTests(TestCase):
    def setUp(self):
        self.u = self.enterContext(patch.object(nd,"user"))
        self.u.GetForegroundWindow.return_value = 100
        self.u.IsWindowVisible.return_value = True
        self.u.IsIconic.return_value = False
        self.u.GetWindowLongW.return_value = nd.TOPMOST | nd.TRANSPARENT | nd.TOOLWINDOW
        self.u.FindWindowW.return_value = 20
        self.owner = self.enterContext(patch.object(nd,"owner",side_effect={100:1,20:2}.get))
        self.anchor = self.enterContext(patch.object(nd,"desktop_anchor",return_value=30))

    def order(self,*handles):
        previous = {h:handles[i-1] if i else None for i,h in enumerate(handles)}
        self.u.GetWindow.side_effect = lambda h,kind: previous.get(h)

    def test_only_move_our_own_output_directly_behind_desktop(self):
        self.order(20,30)
        self.assertEqual(nd.maintain((100,1),2),"pending")
        self.u.SetWindowPos.assert_called_once_with(20,30,0,0,0,0,nd.ORDER_ONLY)
        self.u.SetWindowPos.reset_mock()
        self.order(50,30,44,20)
        self.u.GetWindowLongW.side_effect = lambda h,k: 8 if h==50 else 0xa8
        self.assertEqual(nd.maintain((100,1),2),"above")
        self.u.SetWindowPos.assert_not_called()

    def test_hud_stays_above_output_until_verified_on_same_screen(self):
        self.order(20,30)
        self.assertIsNone(nd.hud_anchor(2))
        self.order(30,20)
        self.assertEqual(nd.hud_anchor(2),30)
        self.assertIsNone(nd.hud_anchor(None))
        self.assertIsNone(nd.hud_anchor(12))
        self.u.MonitorFromWindow.side_effect = lambda h,opt: h
        self.assertIsNone(nd.hud_anchor(2))
        self.u.SetWindowPos.assert_not_called()

    def test_never_uncover_an_intervening_topmost_window(self):
        self.order(20,50,30)
        self.u.GetWindowLongW.side_effect = lambda h,k: 8 if h==50 else 0xa8
        self.assertEqual(nd.maintain((100,1),2),"unverified")
        self.u.SetWindowPos.assert_not_called()

    def test_missing_wrong_owner_inactive_and_mismatched_monitor_are_no_ops(self):
        self.assertIsNone(nd.maintain((100,1),22))
        self.assertIsNone(nd.maintain((100,3),2))
        self.assertIsNone(nd.maintain((101,1),2))
        self.u.MonitorFromWindow.return_value = None
        self.assertEqual(nd.maintain((100,1),2),"other_screen")
        self.assertIsNone(nd.hud_anchor(2))
        self.u.MonitorFromWindow.side_effect = lambda h,opt: h
        self.assertEqual(nd.maintain((100,1),2),"other_screen")
        self.anchor.return_value = None
        self.assertEqual(nd.maintain((100,1),2),"missing")
        self.u.SetWindowPos.assert_not_called()

    def test_owner_or_focus_change_before_set_is_not_acted_on(self):
        self.order(20,30)
        self.owner.side_effect = [1,2,5]
        self.assertIsNone(nd.maintain((100,1),2))
        self.u.SetWindowPos.assert_not_called()
        self.owner.side_effect = [1,2,2]
        self.u.GetForegroundWindow.side_effect = [100,101]
        self.assertIsNone(nd.maintain((100,1),2))
        self.u.SetWindowPos.assert_not_called()
