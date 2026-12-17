# -*- coding: utf-8 -*-
'''QQ 音乐登录歌单管理: 列表 / 新建 / 重命名 / 删除 / 增删曲目.'''
import time

from sources.core.common import http_get
from . import cookie_utils as cu
from .constants import NEED_LOGIN_MSG
from .parser import QqParser

_WRITE_BASE = 'music.musicasset.PlaylistBaseWrite'
_WRITE_DETAIL = 'music.musicasset.PlaylistDetailWrite'
_LIKE_DIRID = '201'


class QqPlaylistManager:

    def __init__(self, account, refresher, client):
        self._account = account
        self._refresher = refresher
        self._client = client

    # ---------- 读 ----------

    def list_mine(self):
        '''fcg_user_created_diss 需复刻网页精确参数(needNewCode=1 + g_tk_new_20200303 + hostuin=自身 uin).'''
        self._refresher.maybe_auto_refresh(force=False)
        ck = self._account.cookie_str()
        if not ck:
            return {'error': '未登录'}
        uin = self._account.uin()
        gk = self._account.gtk_login()
        ts = int(time.time() * 1000)
        url = ('https://c.y.qq.com/rsc/fcgi-bin/fcg_user_created_diss'
               '?r=%d&_=%d&cv=4747474&ct=24&format=json&inCharset=utf-8&outCharset=utf-8'
               '&notice=0&platform=yqq.json&needNewCode=1&uin=%s'
               '&g_tk_new_20200303=%d&g_tk=%d&hostuin=%s&sin=0&size=50'
               % (ts, ts, uin, gk, gk, uin))
        h = cu.build_headers(ck)
        h['Referer'] = 'https://y.qq.com/n/ryqq_v2/profile/create'
        try:
            return {'playlists': QqParser.my_playlists(http_get(url, headers=h))}
        except Exception as e:
            return {'error': '获取歌单失败: %s' % e}

    # ---------- 写(公共骨架) ----------

    def _write(self, module, method, param, fail_msg):
        '''执行写 RPC; 返回 (req_obj, error_dict).'''
        req_obj = self._client.musics_rpc(module, method, param)
        if not isinstance(req_obj, dict) or req_obj.get('error'):
            return None, {'error': str((req_obj or {}).get('error') or fail_msg)}
        return req_obj, None

    @staticmethod
    def _code_error(req_obj, fail_msg):
        code = req_obj.get('code')
        if code in (0, None):
            return None
        data = req_obj.get('data') or {}
        return {'error': str(data.get('msg') or ('%s(code=%s)' % (fail_msg, code)))}

    def _logged_in_or_error(self):
        return None if self._account.cookie_str() else {'error': NEED_LOGIN_MSG}

    @staticmethod
    def _dir_id(dirid):
        '''返回 (int, None) 或 (None, error_dict).'''
        try:
            return int(str(dirid or '').strip()), None
        except (TypeError, ValueError):
            return None, {'error': '歌单 ID 无效'}

    def _resolve_dir_and_song(self, dirid, song_id='', song_mid=''):
        '''返回 (dir_int, song_int, error_msg).'''
        did_s = str(dirid or '').strip()
        if not did_s:
            return None, None, '歌单参数不完整'
        try:
            did_int = int(did_s)
        except (TypeError, ValueError):
            return None, None, '歌单 ID 无效'
        ck = self._account.cookie_str()
        if not ck:
            return None, None, NEED_LOGIN_MSG
        sid = str(song_id or '').strip()
        if not sid or not sid.isdigit():
            sid = self._client.resolve_songid(song_mid or sid, ck)
        if not sid or not sid.isdigit():
            return None, None, '无法定位该歌曲的 QQ 音乐 ID'
        return did_int, int(sid), None

    # ---------- 写(具体操作) ----------

    def create(self, name):
        err = self._logged_in_or_error()
        if err:
            return err
        name = str(name or '').strip()[:40]
        if not name:
            return {'error': '歌单名称不能为空'}
        req_obj, err = self._write(_WRITE_BASE, 'AddPlaylist', {'dirName': name}, '创建歌单失败')
        if err:
            return err
        err = self._code_error(req_obj, '创建歌单失败')
        if err:
            return err
        res = (req_obj.get('data') or {}).get('result') or {}
        return {'ok': True, 'id': res.get('tid') or '', 'dirid': res.get('dirId'),
                'name': res.get('dirName') or name}

    def rename(self, dirid, name):
        err = self._logged_in_or_error()
        if err:
            return err
        did = str(dirid or '').strip()
        name = str(name or '').strip()[:40]
        if not did or not name:
            return {'error': '歌单参数不完整'}
        did_int, err = self._dir_id(did)
        if err:
            return err
        req_obj, err = self._write(_WRITE_BASE, 'EditPlaylist',
                                   {'dirId': did_int, 'dirNewName': name, 'mask': 1}, '重命名失败')
        if err:
            return err
        return self._code_error(req_obj, '重命名失败') or {'ok': True, 'dirid': did_int, 'name': name}

    def delete(self, dirid):
        err = self._logged_in_or_error()
        if err:
            return err
        did = str(dirid or '').strip()
        if not did:
            return {'error': '歌单 ID 无效'}
        if did == _LIKE_DIRID:
            return {'error': '无法删除「我喜欢」默认歌单'}
        did_int, err = self._dir_id(did)
        if err:
            return err
        req_obj, err = self._write(_WRITE_BASE, 'DelPlaylist', {'dirId': did_int}, '删除歌单失败')
        if err:
            return err
        return self._code_error(req_obj, '删除歌单失败') or {'ok': True}

    def add_song(self, dirid, song_mid, song_id=''):
        did_int, sid_int, msg = self._resolve_dir_and_song(dirid, song_id=song_id, song_mid=song_mid)
        if msg:
            return {'error': msg}
        req_obj, err = self._write(
            _WRITE_DETAIL, 'AddSonglist',
            {'dirId': did_int, 'v_songInfo': [{'songType': 0, 'songId': sid_int}]}, '添加歌曲失败')
        if err:
            return err
        if req_obj.get('code') == 21:
            return {'ok': True, 'existed': True}
        err = self._code_error(req_obj, '添加歌曲失败')
        if err:
            return err
        songlist = ((req_obj.get('data') or {}).get('result') or {}).get('songlist') or []
        existed = bool(songlist and isinstance(songlist[0], dict) and songlist[0].get('existed'))
        return {'ok': True, 'existed': existed}

    def remove_song(self, dirid, song_id='', song_mid=''):
        did_int, sid_int, msg = self._resolve_dir_and_song(dirid, song_id=song_id, song_mid=song_mid)
        if msg:
            return {'error': msg}
        req_obj, err = self._write(
            _WRITE_DETAIL, 'DelSonglist',
            {'dirId': did_int, 'v_songInfo': [{'songType': 0, 'songId': sid_int}]}, '移除歌曲失败')
        if err:
            return err
        return self._code_error(req_obj, '移除歌曲失败') or {'ok': True}
