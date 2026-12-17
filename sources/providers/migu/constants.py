# -*- coding: utf-8 -*-
"""咪咕音源常量与离线兜底数据."""

HEADERS = {"Accept": "application/json", "Referer": "https://y.migu.cn/"}
APP_HEADERS = {
    "Accept": "application/json",
    "Accept-Encoding": "gzip",
    "Referer": "https://music.migu.cn/v3/",
    "channel": "014X031",
}
APP_BASE = "https://app.c.nf.migu.cn"
HOME_TTL = 300.0
REFERER = "https://y.migu.cn/"

DEFAULT_PLAYLISTS = (
    ("148328706", "当周杰伦遇上林俊杰：双J合并，青春再临", "https://d.musicapp.migu.cn/data/oss/service66/00/2a/h1/a6_m.webp"),
    ("107026152", "那些年我们一起抄过的歌词", "https://d.musicapp.migu.cn/prod/playlist-service/playListimg/6e9a4cae-46bc-4798-8586-8fadb95ee779.jpg"),
    ("168959376", "粤语经典｜抒情满分，百听不腻", "https://d.musicapp.migu.cn/data/oss/service98/00/1w/pj/dc2c1a71792c4c66bd8135ffa51a3531.jpeg"),
    ("170532025", "调大音量，抛开压力与烦恼", "https://d.musicapp.migu.cn/data/oss/service66/00/2a/lh/zs_m.webp"),
    ("171676501", "五月就要听五月天", "https://d.musicapp.migu.cn/prod/playlist-service/playListimg/3b0f3949-3210-4597-8e5c-a3967689bbe4.jpg"),
    ("107177920", "属于90后的回忆金曲", "https://d.musicapp.migu.cn/data/oss/service66/00/2a/fn/65_m.webp"),
    ("170668352", "最流行｜当下超火抖音热歌", "https://d.musicapp.migu.cn/data/oss/service66/00/2a/lj/bs_m.webp"),
    ("121814483", "【华语经典】重返乐坛黄金年代", "https://d.musicapp.migu.cn/data/oss/service66/00/2a/fx/6z_m.webp"),
    ("180980508", "那些经典的欧美音乐", "https://d.musicapp.migu.cn/data/oss/service66/00/2a/nv/bo_m.webp"),
    ("126128025", "经典老歌，历久弥新", "https://d.musicapp.migu.cn/data/oss/service66/00/2a/fz/qm_m.webp"),
    ("161765830", "论经典，还是得老歌", "https://d.musicapp.migu.cn/data/oss/service66/00/2a/iq/p9_m.webp"),
    ("161057931", "安静的钢琴曲，萦绕书房中", "https://d.musicapp.migu.cn/data/oss/service66/00/2a/im/zn_m.webp"),
)
DEFAULT_CHARTS = (
    ("27186466", "尖叫热歌榜", "https://d.musicapp.migu.cn/data/oss/resource/00/41/zf/65057d42f5f247cf9fc8879cf0ec677c.webp"),
    ("27553319", "尖叫新歌榜", "https://d.musicapp.migu.cn/data/oss/resource/00/64/hl/16a8585870864ef4a9a813d8c61e7048.webp"),
    ("27553408", "尖叫原创榜", "https://d.musicapp.migu.cn/data/oss/resource/00/62/vq/15e91b925fab4eefa015ddf924a514e6.webp"),
    ("23189399", "内地榜", "https://d.musicapp.migu.cn/data/oss/column/00/1v/i9/51.webp"),
    ("23189800", "港台榜", "https://d.musicapp.migu.cn/data/oss/column/00/1v/i9/qv.webp"),
)
