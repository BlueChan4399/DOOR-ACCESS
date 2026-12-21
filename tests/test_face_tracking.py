import unittest
from unittest.mock import Mock

from access_control.identity.face import FaceCamera


def face(x=10):
    return [x, 10, 100, 110, x+30, 42, x+70, 42, x+50, 64, x+35, 88, x+65, 88]


class TrackingTests(unittest.TestCase):
    def setUp(self):
        self.authorize = Mock(return_value="queued")
        self.camera = FaceCamera({}, None, Mock(), Mock(), self.authorize)
        self.camera.engine = Mock()
        self.camera.engine.feature.return_value = (object(), "ok")
        self.camera.engine.match.return_value = ("student", bytes(512))

    def observe(self, faces, tick):
        self.camera.feedback = self.camera._observe(None, faces, tick / 5)
        return self.camera.feedback

    def test_empty_moving_pose_and_distance(self):
        self.assertEqual(self.observe([], 0), "empty")
        for tick in range(1, 16):
            self.assertEqual(self.observe([face(5*tick)], tick), "still")
        distant = face()
        distant[2] = 60
        self.assertEqual(self.observe([distant], 16), "near")
        profile = face()
        profile[8] += 24
        self.assertEqual(self.observe([profile], 17), "pose")
        self.camera.engine.feature.assert_not_called()

    def test_multiple_tracks_reorder_and_smooth(self):
        self.observe([face(), face(200)], 0)
        self.assertEqual(self.observe([face(205), face(12)], 1), "multiple")
        first, second = self.camera.tracking.boxes
        self.assertTrue(200 < first[0] < 205)
        self.assertTrue(10 < second[0] < 12)
        for tick in range(2, 12):
            self.observe([face(), face(200)], tick)
        self.camera.engine.feature.assert_not_called()
        self.assertEqual(self.observe([face()], 12), "still")

    def test_stable_match_hold_and_departure(self):
        states = [self.observe([face()], tick) for tick in range(35)]
        self.assertEqual(states[:4], ["still"] * 4)
        self.assertEqual(states[4], "checking")
        self.assertEqual(states.count("success"), 10)
        self.assertEqual(states[-1], "leave")
        self.assertEqual(self.camera.engine.feature.call_count, 3)
        self.authorize.assert_called_once_with("face", self.camera.engine.match.return_value)
        for tick in range(35, 39):
            self.observe([], tick)
        for tick in range(39, 54):
            self.observe([face()], tick)
        self.assertEqual(self.authorize.call_count, 2)

    def test_unknown_retries_and_invalid_features(self):
        self.camera.on_miss = Mock()
        self.camera.engine.match.return_value = None
        states = [self.observe([face()], tick) for tick in range(30)]
        self.assertEqual(states[5:15], ["failed"] * 10)
        self.assertIn("retry", states)
        self.assertEqual(self.camera.engine.feature.call_count, 2)
        self.assertEqual(self.camera.on_miss.call_count, 2)
        self.authorize.assert_not_called()
        self.camera.engine.feature.return_value = (None, "invalid")
        with self.assertRaises(ValueError):
            for tick in range(30, 55):
                self.observe([face()], tick)
        self.authorize.assert_not_called()

    def test_camera_failure(self):
        self.camera.settings["enabled"] = True
        self.camera._capture = Mock(side_effect=OSError("offline"))
        stop = Mock()
        stop.is_set.side_effect = [False, True]
        with self.assertLogs("access_control.identity.face", level="WARNING"):
            self.camera.run(stop)
        self.assertEqual(self.camera.feedback, "error")
        self.authorize.assert_not_called()
