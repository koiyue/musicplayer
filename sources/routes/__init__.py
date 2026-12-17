# -*- coding: utf-8 -*-
"""HTTP 路由 mixin 包: 按功能把 server.Handler 的路由方法分文件存放."""
from .accounts import AccountRoutes
from .bilibili import BilibiliRoutes
from .douyin import DouyinRoutes
from .douyu import DouyuRoutes
from .library import LibraryRoutes
from .media import MediaRoutes
from .room import RoomRoutes
from .update import UpdateRoutes
from .watch import WatchRoutes

__all__ = ['AccountRoutes', 'BilibiliRoutes', 'DouyinRoutes', 'DouyuRoutes', 'LibraryRoutes', 'MediaRoutes', 'RoomRoutes', 'UpdateRoutes', 'WatchRoutes']
