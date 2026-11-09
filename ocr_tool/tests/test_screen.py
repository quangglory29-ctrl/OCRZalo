import unittest
import cv2
import numpy as np
from PIL import Image
from screen import extract_screen


class ScreenTests(unittest.TestCase):
    def test_rectifies_perspective_and_removes_dark_background(self):
        canvas = np.full((700, 900, 3), 25, dtype=np.uint8)
        corners = np.int32([[280, 110], [510, 140], [550, 590], [240, 560]])
        cv2.fillConvexPoly(canvas, corners, (230, 230, 230))
        for angle in (0, 90, 180, 270):
            source = Image.fromarray(canvas).rotate(angle, expand=True)
            crop, points = extract_screen(source)
            self.assertIsNotNone(points)
            self.assertLess(crop.width * crop.height, source.width * source.height / 2)
            self.assertGreater(np.median(np.asarray(crop)), 220)
            self.assertGreater(min(crop.size), 280)

    def test_full_image_and_small_ui_fields_are_not_screens(self):
        for color in ('white', 'black'):
            source = Image.new('RGB', (500, 800), color)
            crop, points = extract_screen(source)
            self.assertIsNone(points)
            self.assertIs(crop, source)
        canvas = np.full((800, 500, 3), 240, dtype=np.uint8)
        cv2.rectangle(canvas, (30, 120), (470, 180), (255, 255, 255), -1)
        self.assertIsNone(extract_screen(Image.fromarray(canvas))[1])

    def test_screen_with_shadow_splitting_bright_region(self):
        canvas = np.full((800, 600, 3), 60, dtype=np.uint8)
        cv2.rectangle(canvas, (170, 80), (450, 720), (20, 20, 20), -1)
        cv2.rectangle(canvas, (180, 90), (440, 710), (170, 170, 170), -1)
        cv2.rectangle(canvas, (180, 360), (440, 400), (130, 130, 130), -1)
        crop, corners = extract_screen(Image.fromarray(canvas))
        self.assertIsNotNone(corners)
        self.assertGreater(crop.height, 590)
        self.assertLess(crop.width, 300)


if __name__ == '__main__':
    unittest.main()
