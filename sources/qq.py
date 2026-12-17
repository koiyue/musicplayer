# -*- coding: utf-8 -*-
'''QQ 音乐音源(兼容转发层): 实现已迁移到 sources/providers/qq/ 包, 此处仅保留旧的模块级接口.'''
from .providers import qq as _pkg
from .providers.qq import cookie_utils as _cu
from .providers.qq.constants import COOKIE_FILE, GUID_FILE, QQ_HEADERS  # noqa: F401
from .providers.qq.signer import ZzcSigner as _Signer

_provider = _pkg.provider
_account = _provider.account
_refresher = _provider.refresher

# ---------- 音源接口 ----------
search = _provider.search
home = _provider.home
recommend = _provider.recommend
get_playlist = _provider.get_playlist
get_stream = _provider.get_stream
get_lyrics = _provider.get_lyrics
hq_purl = _provider.hq_purl

# ---------- 账号 / 登录态 ----------
use_cookie = _account.use_cookie
local_cookie_snapshot = _account.snapshot
export_cookie = _provider.auth.export_cookie
status = _provider.auth.status
manual_cookie = _provider.auth.manual_cookie
logout = _provider.auth.logout
cookie_created_ts = _cu.cookie_created_ts

# ---------- 续期 ----------
register_refresh_hook = _refresher.register_hook
check_expired = _refresher.check_expired
refresh_cookie = _refresher.refresh
refresh_cookie_dict = _refresher.refresh_dict
sync_if_newer = _refresher.sync_if_newer
maybe_auto_refresh = _refresher.maybe_auto_refresh
start_auto_refresh_loop = _refresher.start_auto_loop
_needs_proactive_refresh = _refresher.needs_proactive

# ---------- 歌单管理 ----------
list_my_playlists = _provider.playlists.list_mine
create_playlist = _provider.playlists.create
rename_playlist = _provider.playlists.rename
delete_playlist = _provider.playlists.delete
add_to_playlist = _provider.playlists.add_song
remove_from_playlist = _provider.playlists.remove_song

# ---------- 内部辅助(旧代码仍在引用) ----------
_cookie_str = _account.cookie_str
_uin = _account.uin
_uin_of = _cu.uin_of
_zzc_sign = _Signer.sign


def can_refresh(ck=None):
    '''当前(或给定)Cookie 是否带有可用于自动续期的凭证.'''
    return _cu.can_refresh(ck if isinstance(ck, dict) else _account.load())
