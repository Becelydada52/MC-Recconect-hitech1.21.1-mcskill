"""Use the packaged template and synthetic variants, without UI or network."""
from pathlib import Path
import tempfile
import unittest

import cv2 as cv
import numpy as np

from mcreconnect.vision import Vision


class DisconnectVisionTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        builtin = Path(__file__).resolve().parents[1] / "mcreconnect" / "hitech-calibration.npz"
        self.vision = Vision(Path(folder.name) / "unused.npz", builtin)
        self.assertTrue(self.vision.ready)

    def image(self, *, keys=(), scale=1, shift=(0, 0), title=""):
        _, (_, _, w, h) = self.vision.samples["disconnect_back"]
        w, h = round(w * scale), round(h * scale)
        frame = np.full((h, w, 3), 32, dtype=np.uint8)
        if title:
            cv.putText(frame, title, (w // 3, h // 3), cv.FONT_HERSHEY_SIMPLEX, 1, (240,)*3, 2)
        for key in keys:
            tile, (cx, cy, sw, sh) = self.vision.samples[key]
            if key == "disconnect_back":
                if scale != 1:
                    tile = cv.resize(tile, None, fx=scale, fy=scale, interpolation=cv.INTER_AREA)
                dx, dy = shift
            else:
                dx = dy = 0
            th, tw = tile.shape[:2]
            x = round(cx*w - tw/2 + dx)
            y = round(cy*h - th/2 + dy)
            frame[y:y+th, x:x+tw] = tile
        return frame

    def test_title_changed_but_button_matches(self):
        frame = self.image(keys=("disconnect_back",), title="Another connection error")
        matches = self.vision.screen(frame, "disconnect")
        self.assertIsNotNone(matches)
        self.assertEqual(set(matches), {"disconnect_back"})
        _, (cx, cy, _, _) = self.vision.samples["disconnect_back"]
        x, y = matches["disconnect_back"].point
        self.assertLessEqual(abs(x - cx*frame.shape[1]), 3)
        self.assertLessEqual(abs(y - cy*frame.shape[0]), 3)

    def test_title_changed_resolution_smaller(self):
        frame = self.image(keys=("disconnect_back",), scale=.75, title="Disconnected")
        self.assertIsNotNone(self.vision.screen(frame, "disconnect"))

    def test_button_outside_anchor_never_suffices(self):
        frame = self.image(keys=("disconnect_back",), shift=(100, 0), title="Other screen")
        self.assertIsNotNone(self.vision.find(frame, "disconnect_back"))
        self.assertIsNone(self.vision.screen(frame, "disconnect"))

    def test_no_button(self):
        frame = self.image(keys=("disconnect_title",))
        self.assertIsNone(self.vision.screen(frame, "disconnect"))

    def test_old_title_still_works(self):
        frame = self.image(keys=("disconnect_title","disconnect_back"))
        self.assertEqual(set(self.vision.screen(frame,"disconnect")), {"disconnect_title","disconnect_back"})


if __name__ == "__main__":
    unittest.main()
