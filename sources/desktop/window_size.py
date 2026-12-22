# -*- coding: utf-8 -*-
"""主窗口物理分辨率与高 DPI 坐标换算(纯函数, 零 GUI 依赖)."""

WINDOW_SIZE_PRESET_NAMES = (
    "default", "compact", "standard", "wide", "large", "xlarge", "custom",
)
WINDOW_SIZE_PRESETS = {
    "compact": (1280, 720),
    "standard": (1600, 900),
    "wide": (1920, 1080),
    "large": (2560, 1440),
    "xlarge": (3200, 1800),
}
WIN_MIN_LOGICAL_W, WIN_MIN_LOGICAL_H = 800, 500
WIN_MIN_W, WIN_MAX_W = 800, 3840
WIN_MIN_H, WIN_MAX_H = 500, 2160
DEFAULT_LOGICAL_W, DEFAULT_LOGICAL_H = 1280, 820


def normalize_window_size(cfg):
    raw = cfg if isinstance(cfg, dict) else {}
    preset = str(raw.get("preset") or "default").strip().lower()
    if preset not in WINDOW_SIZE_PRESET_NAMES:
        preset = "default"
    try:
        w = int(raw.get("width") or DEFAULT_LOGICAL_W)
    except (TypeError, ValueError):
        w = DEFAULT_LOGICAL_W
    try:
        h = int(raw.get("height") or DEFAULT_LOGICAL_H)
    except (TypeError, ValueError):
        h = DEFAULT_LOGICAL_H
    w = max(WIN_MIN_W, min(WIN_MAX_W, w))
    h = max(WIN_MIN_H, min(WIN_MAX_H, h))
    return {"preset": preset, "width": w, "height": h}


def window_min_physical(work_w, work_h, scale):
    """按当前 DPI 缩放计算最小安全物理窗口尺寸(不低于逻辑 800x500, 且不超过可用区)."""
    sc = float(scale or 1.0)
    if sc <= 0:
        sc = 1.0
    min_w = min(int(round(WIN_MIN_LOGICAL_W * sc)), max(400, int(work_w) - 40))
    min_h = min(int(round(WIN_MIN_LOGICAL_H * sc)), max(320, int(work_h) - 40))
    return min_w, min_h


def calc_window_rect(work_area, scale, cfg):
    """计算居中窗口位置与尺寸(物理像素).

    - preset == "default": 按逻辑默认尺寸 1280x820 * scale, 不超过工作区 82%x84%;
    - 其余预设及 custom: 直接按物理像素目标尺寸, 夹紧在 [min_physical, work_size] 内居中.
    """
    wx, wy, ww, wh = work_area
    sc = float(scale or 1.0)
    if sc <= 0:
        sc = 1.0
    min_w, min_h = window_min_physical(ww, wh, sc)
    norm = normalize_window_size(cfg)
    preset = norm["preset"]
    if preset == "default":
        target_w = min(int(round(DEFAULT_LOGICAL_W * sc)), int(ww * 0.82))
        target_h = min(int(round(DEFAULT_LOGICAL_H * sc)), int(wh * 0.84))
    else:
        pw, ph = WINDOW_SIZE_PRESETS.get(preset) or (norm["width"], norm["height"])
        target_w = min(int(pw), int(ww))
        target_h = min(int(ph), int(wh))
    w = min(int(ww), max(min_w, target_w))
    h = min(int(wh), max(min_h, target_h))
    x = int(wx) + max(0, (int(ww) - w) // 2)
    y = int(wy) + max(0, (int(wh) - h) // 2)
    return x, y, w, h


def physical_to_logical_rect(rect, scale):
    """将物理像素矩形转为 pywebview.create_window 期望的逻辑像素矩形, 避免启动二次缩放."""
    x, y, w, h = rect
    sc = float(scale or 1.0)
    if sc <= 0:
        sc = 1.0
    return (
        int(round(x / sc)),
        int(round(y / sc)),
        int(round(w / sc)),
        int(round(h / sc)),
    )
