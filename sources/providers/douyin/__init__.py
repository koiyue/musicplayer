# -*- coding: utf-8 -*-
'''抖音音源包.'''
from ..registry import registry
from .provider import DouyinProvider

provider = registry.register(DouyinProvider())

__all__ = ['provider', 'DouyinProvider']
