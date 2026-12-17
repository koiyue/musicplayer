# -*- coding: utf-8 -*-
'''QQ 音乐音源包.'''
from ..registry import registry
from .provider import QqProvider

provider = registry.register(QqProvider())

__all__ = ['provider', 'QqProvider']
