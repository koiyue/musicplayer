# -*- coding: utf-8 -*-
"""网易云音源常量."""

BASE_URL = "https://music.163.com"

NE_HEADERS = {
    "Referer": "https://music.163.com/",
    "Origin": "https://music.163.com",
    "Accept": "application/json, text/plain, */*",
}

# weapi 加密常量(官方网页用的固定参数: 预设 AES key / IV / RSA 公钥指数与模数)
WEAPI_IV = b"0102030405060708"
WEAPI_PRESET_KEY = b"0CoJUm6Qyw8W8jud"
WEAPI_EXP = 65537
WEAPI_MODULUS = (
    "00e0b509f6259df8642dbc35662901477df22677ec152b5ff68ace615bb7b725152b3ab17a876aea8a5aa"
    "76d2e417629ec4ee341f56135fccf695280104e0312ecbda92557c93870114af6c9d05c4f7f0c3685b7a4"
    "6bee255932575cce10b424d813cfe4875d3e82047b97ddef52741d546b8e289dc6935b3ece0462db0a22b8e7"
)

DEFAULT_WEB_COOKIE = "os=pc; appver=8.9.70; channel=netease"

SMS_ERRORS = {
    400: "手机号格式不正确",
    501: "验证码发送过于频繁，请稍后再试",
    503: "需要完成安全验证，请稍后重试",
    8821: "触发平台风控，请稍后重试或改用网页登录",
}
LOGIN_ERRORS = {
    400: "手机号格式不正确",
    501: "验证码错误或已过期",
    502: "密码错误",
    503: "需要短信验证码",
    504: "验证码错误或已过期",
    8821: "触发平台风控，请稍后重试或改用网页登录",
}

HOME_TTL = 300
HOME_BUDGET = 2.0
HOME_TOPLIST_META = [
    {"id": 19723756, "name": "飙升榜", "coverImgUrl": "https://p2.music.126.net/DrRIg6CrgDfVLEph9SNh7w==/18696095720518497.jpg", "updateFrequency": "刚刚更新", "trackCount": 100},
    {"id": 3779629, "name": "新歌榜", "coverImgUrl": "https://p2.music.126.net/N2HO5xfYEqyQ8q6oxCw8IQ==/18713687906568048.jpg", "updateFrequency": "每天更新", "trackCount": 100},
    {"id": 2884035, "name": "原创榜", "coverImgUrl": "https://p2.music.126.net/sBzD11nforcuh1jdLSgX7g==/18740076185638788.jpg", "updateFrequency": "每周四更新", "trackCount": 100},
    {"id": 3778678, "name": "热歌榜", "coverImgUrl": "https://p2.music.126.net/GhhuF6Ep5Tq9IEvLsyCN7w==/18708190348409091.jpg", "updateFrequency": "每天更新", "trackCount": 200},
    {"id": 71384707, "name": "网易云古典榜", "coverImgUrl": "https://p2.music.126.net/urByD_AmfBDBrs7fA9-O8A==/109951167976973225.jpg", "updateFrequency": "每周四更新", "trackCount": 100},
    {"id": 1978921795, "name": "网易云电音榜", "coverImgUrl": "https://p2.music.126.net/hXGObvXfsGtFjFvRhOYAkA==/109951170091888741.jpg", "updateFrequency": "每周五更新", "trackCount": 50},
]
HOME_PRIVATE_META = [
    {"id": 0, "name": "网易独家放送", "picUrl": "https://p2.music.126.net/DrRIg6CrgDfVLEph9SNh7w==/18696095720518497.jpg", "tag": "精选内容"},
    {"id": 0, "name": "云村精选", "picUrl": "https://p2.music.126.net/N2HO5xfYEqyQ8q6oxCw8IQ==/18713687906568048.jpg", "tag": "编辑推荐"},
]

QUALITY_CHAIN = {
    "standard": ("standard",),
    "higher": ("higher", "standard"),
    "exhigh": ("exhigh", "higher", "standard"),
    "lossless": ("lossless", "exhigh", "standard"),
    "hires": ("hires", "lossless", "exhigh", "standard"),
}
QUALITY_BR = {
    "standard": 128000,
    "higher": 192000,
    "exhigh": 320000,
    "lossless": 999000,
    "hires": 999000,
}
