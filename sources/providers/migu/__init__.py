# -*- coding: utf-8 -*-
"""咪咕音源包."""
from ..registry import registry
from .provider import MiguProvider

provider = registry.register(MiguProvider())

__all__ = ["MiguProvider", "provider"]
