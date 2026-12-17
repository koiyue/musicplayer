# -*- coding: utf-8 -*-
"""哔哩哔哩常量: API 地址 / 正则 / 清晰度表 / Cookie 路径"""
from sources.core.common import data_dir
import os
import re


API = "https://api.bilibili.com"
EMOTE_IMAGE = re.compile(r"https://i[0-9]+\.hdslb\.com/bfs/(?:emote|garb)/[A-Za-z0-9._/-]+")


EMOTE_ID_RE = re.compile(r"^bili:([0-9]{1,12})(?::([0-9]{1,12}))?$")


BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = data_dir()
COOKIE_FILE = os.path.join(DATA_DIR, "bilibili_cookie.json")
MIXIN_TAB = [46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5,
             49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55,
             40, 61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57,
             62, 11, 36, 20, 34, 44, 52]


# 分辨率档位: qn -> 名称(与B站官方一致)
QUALITIES = [(127, "8K"), (126, "杜比视界"), (125, "HDR"), (120, "4K"),
             (116, "1080P 60帧"), (112, "1080P 高码率"), (80, "1080P"),
             (74, "720P 60帧"), (64, "720P"), (32, "480P"),
             (16, "360P")]
_QUALITY_DESC = dict(QUALITIES)


LIVE_API = "https://api.live.bilibili.com"


_LIVE_URL_RE = re.compile(r"live\.bilibili\.com/(?:h5/|blanc/)?(\d{1,12})", re.I)
