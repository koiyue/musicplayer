# -*- coding: utf-8 -*-
"""哔哩哔哩兼容层: 全部转发到 sources.providers.bilibili 各模块."""
from .providers.bilibili import provider  # noqa: F401  (触发注册)
from .providers.bilibili.constants import (
    API,
    BASE_DIR,
    COOKIE_FILE,
    DATA_DIR,
    EMOTE_ID_RE,
    EMOTE_IMAGE,
    LIVE_API,
    MIXIN_TAB,
    QUALITIES,
    _LIVE_URL_RE,
    _QUALITY_DESC,
)
from .providers.bilibili.cache import (
    _CACHE_LOCK,
    _CID_CACHE,
    _CID_TTL,
    _PLAY_CACHE,
    _PLAY_TTL,
    invalidate_stream_cache,
)
from .providers.bilibili.account import (
    _cookie_fp,
    _cookie_override,
    _cookie_str,
    _load_cookie,
    _save_cookie,
    export_cookie,
    logout,
    manual_cookie,
    status,
    use_cookie,
)
from .providers.bilibili.client import (
    _ensure_buvid,
    _get_wbi_keys,
    _headers,
    _mixin_key,
    _wbi_sign,
)
from .providers.bilibili.auth import (
    new_qr,
    poll_qr,
)
from .providers.bilibili.emote import (
    _emote_by_id,
    _emote_pkg_fetched,
    _register_emote_packages,
    emote_image_url,
    emote_packages,
    normalize_emote_id,
    resolve_emotes,
)
from .providers.bilibili.history import (
    clear_history,
    delete_history,
    history,
    history_shadow_status,
    set_history_shadow,
)
from .providers.bilibili.parsers import (
    _cdn_rank,
    _declared_qualities,
    _durl_info,
    _extract_live_room_id,
    _fmt_comment,
    _live_clean_text,
    _live_https,
    _norm_img,
    _norm_live_room,
    _parse_dur,
    _parse_fmp4_m3u8,
    _pick_stream_urls,
    _sniff_fmp4_mime,
    _to_song,
)
from .providers.bilibili.bangumi import (
    _bangumi_result,
    bangumi_episodes,
    bangumi_list,
    search_bangumi,
)
from .providers.bilibili.video_search import (
    search,
)
from .providers.bilibili.discover import (
    hot_search,
    search_discover,
)
from .providers.bilibili.recommend import (
    _SHORT_RIDS,
    _fetch_personalized_items,
    _fetch_short_items,
    recommend,
)
from .providers.bilibili.meta import (
    _SHARE_CACHE,
    _view_data,
    _view_info,
    coin_video,
    get_stats,
    like_video,
    report_history,
    share_url,
)
from .providers.bilibili.comments import (
    delete_comment,
    get_comment_replies,
    get_comments,
    like_comment,
    post_comment,
)
from .providers.bilibili.up import (
    _resolve_up_mid,
    follow_up,
    up_profile,
    up_videos,
)
from .providers.bilibili.video import (
    _cid,
    _play_data,
    get_danmaku,
    get_playlist,
    get_stream,
    get_subtitles,
    get_video,
    send_danmaku,
)
from .providers.bilibili.live_common import (
    _LIVE_INIT_CACHE,
    _LIVE_LOCK,
    _LIVE_SEG_TOKENS,
    _LIVE_STREAM_CACHE,
    _live_headers,
)
from .providers.bilibili.live_catalog import (
    live_areas,
    live_list,
    live_room_info,
    live_search,
)
from .providers.bilibili.live_stream import (
    _live_get_stream_info,
    _register_live_seg,
    live_fetch_segment,
    live_play_manifest,
)
from .providers.bilibili.live_danmaku import (
    _LIVE_DM_HUB,
    _LIVE_DM_LOCK,
    _LiveDanmakuRoom,
    live_danmaku_close,
    live_danmaku_poll,
    live_send_danmaku,
)
