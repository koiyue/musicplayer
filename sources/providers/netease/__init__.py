# -*- coding: utf-8 -*-
"""网易云音源包."""
from ..registry import registry
from .provider import NeteaseProvider

provider = registry.register(NeteaseProvider())

__all__ = ["NeteaseProvider", "provider"]
