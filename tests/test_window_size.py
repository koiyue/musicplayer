# -*- coding: utf-8 -*-
"""单元测试: 主窗口物理分辨率计算、DPI 换算与后端设置校验."""
import unittest

from sources.desktop import window_size as ws
from sources.validation import validators


class WindowSizeTests(unittest.TestCase):
    def test_4k_200_percent(self):
        work = (0, 0, 3840, 2064)
        scale = 2.0
        # default: 1280*2 x 820*2 = 2560x1640 居中
        self.assertEqual(
            ws.calc_window_rect(work, scale, {"preset": "default"}),
            (640, 212, 2560, 1640),
        )
        # 物理分辨率预设不再二次乘 scale, 且不被最小高度顶成 1160
        self.assertEqual(
            ws.calc_window_rect(work, scale, {"preset": "wide"}),
            (960, 492, 1920, 1080),
        )
        self.assertEqual(
            ws.calc_window_rect(work, scale, {"preset": "large"}),
            (640, 312, 2560, 1440),
        )
        self.assertEqual(
            ws.calc_window_rect(work, scale, {"preset": "xlarge"}),
            (320, 132, 3200, 1800),
        )
        # 低于最小逻辑视口 (800*2 x 500*2 = 1600x1000) 时自动夹紧
        self.assertEqual(
            ws.calc_window_rect(work, scale, {"preset": "custom", "width": 1200, "height": 700}),
            (1120, 532, 1600, 1000),
        )
        # 启动时转回逻辑像素, 防止 pywebview 二次乘 scale
        self.assertEqual(
            ws.physical_to_logical_rect((640, 212, 2560, 1640), scale),
            (320, 106, 1280, 820),
        )

    def test_2k_150_percent(self):
        work = (0, 0, 2560, 1392)
        scale = 1.5
        self.assertEqual(
            ws.calc_window_rect(work, scale, {"preset": "standard"}),
            (480, 246, 1600, 900),
        )
        self.assertEqual(
            ws.calc_window_rect(work, scale, {"preset": "wide"}),
            (320, 156, 1920, 1080),
        )

    def test_1080p_100_percent(self):
        work = (0, 0, 1920, 1032)
        scale = 1.0
        self.assertEqual(
            ws.calc_window_rect(work, scale, {"preset": "compact"}),
            (320, 156, 1280, 720),
        )
        self.assertEqual(
            ws.calc_window_rect(work, scale, {"preset": "standard"}),
            (160, 66, 1600, 900),
        )
        self.assertEqual(
            ws.calc_window_rect(work, scale, {"preset": "large"}),
            (0, 0, 1920, 1032),
        )

    def test_1080p_150_percent(self):
        work = (0, 0, 1920, 1032)
        scale = 1.5
        self.assertEqual(ws.window_min_physical(1920, 1032, scale), (1200, 750))
        self.assertEqual(
            ws.calc_window_rect(work, scale, {"preset": "standard"}),
            (160, 66, 1600, 900),
        )

    def test_settings_validation(self):
        self.assertIsNone(
            validators._validate_settings({"windowSize": {"preset": "xlarge", "width": 3200, "height": 1800}})
        )
        self.assertIsNone(
            validators._validate_settings({"windowSize": {"preset": "custom", "width": 800, "height": 500}})
        )
        self.assertEqual(
            validators._validate_settings({"windowSize": {"preset": "bogus"}}),
            "windowSize:invalid_preset",
        )
        self.assertEqual(
            validators._validate_settings({"windowSize": {"preset": "custom", "width": 799, "height": 500}}),
            "windowSize:invalid_width",
        )
        self.assertEqual(
            validators._validate_settings({"windowSize": {"preset": "custom", "width": 800, "height": 499}}),
            "windowSize:invalid_height",
        )


if __name__ == "__main__":
    unittest.main()
