# -*- coding: utf-8 -*-
'''斗鱼音源包.'''
from ..registry import registry
from .provider import DouyuProvider

provider = registry.register(DouyuProvider())

__all__ = ['provider', 'DouyuProvider']
