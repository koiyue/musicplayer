# -*- coding: utf-8 -*-
"""哔哩哔哩音源包."""
from ..registry import registry
from .provider import BilibiliProvider

provider = registry.register(BilibiliProvider())

__all__ = ["provider", "BilibiliProvider"]
