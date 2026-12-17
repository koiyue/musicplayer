# -*- coding: utf-8 -*-
'''斗鱼常量: 路径 / Cookie 白名单 / 房间号正则 / 弹幕配色 / 发送错误码文案.'''
import os
import re

from sources.core.common import data_dir

DATA_DIR = data_dir()
COOKIE_FILE = os.path.join(DATA_DIR, 'douyu_cookie.json')
HISTORY_FILE = os.path.join(DATA_DIR, 'douyu_history.json')
HISTORY_LIMIT = 100
DEFAULT_DID = '10000000000000000000000000001501'

COOKIE_KEYS = (
    # 账号与鉴权: 取流接口会校验设备标识(acf_did)与 JWT, 缺任一项都会 403
    'acf_uid', 'acf_auth', 'acf_ltkid', 'acf_biz', 'acf_stk', 'acf_did',
    'acf_username', 'acf_nickname', 'acf_avatar', 'acf_ccn', 'acf_ct',
    'acf_dmjwt_token', 'acf_groupid', 'acf_jwt_token', 'acf_phonestatus',
    'acf_ssid', 'acf_web_id',
    # 设备与主站 token
    'dy_did', 'dy_auth', 'dy_csrf_token', 'dy_accounts_main',
    'PHPSESSID', 'LTP0', 'last_login_way',
)
ROOM_URL_RE = re.compile(r'douyu\.com/(?:topic/[^?\s/]+\?rid=|beta/)?(\d{1,12})', re.I)

DANMAKU_COLORS = {
    '1': '#ff2d2d',
    '2': '#1e87f0',
    '3': '#7ac84b',
    '4': '#ff7f00',
    '5': '#9b39f4',
    '6': '#ff69b4',
}

VK_SALT = "r5*^5;}2#${XF[h+;'./.Q'1;,-]f'p["
SEND_ERR = {
    2: '你已被该直播间禁言',
    5: '斗鱼账号已被全站禁言',
    6: '主播设置了仅粉丝可发言',
    51: '斗鱼登录状态已失效，请重新登录',
    56: '斗鱼账号需要绑定手机后才能发送弹幕',
    59: '弹幕内容不能为空或过长',
    63: '该房间已开启发言限制',
    288: '账号在另一台设备登录了，弹幕小窗被挤掉——不是你的问题，我自动重连一下',
    289: '请勿重复发送相同弹幕',
    290: '发言过快，请稍后再试',
    310: '你已被该直播间禁言',
    311: '发言过于频繁，请稍后再试',
    313: '该直播间限制了粉丝牌或等级发言',
    353: '弹幕包含敏感内容，未能发送',
    354: '未满足该直播间发言条件',
    362: '请勿重复刷屏发言',
    381: '斗鱼未接受这条弹幕，请在官方直播间查看发言提示',
    391: '该直播间不允许当前账号发言（等级、信用分或粉丝牌限制），请到斗鱼网页端查看具体提示',
}
# 288 是会话被其它端挤掉, 不是用户操作失误: 语气放软, 但仍要说清这条没发出去
KICKED_TIP = '连着被挤掉两次了，这条弹幕暂时没送出去。先退出别处的斗鱼登录，再发一次就好，我在这儿等着'
