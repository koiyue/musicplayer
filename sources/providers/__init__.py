# -*- coding: utf-8 -*-
"""音源提供者包: 每个音源一个子包, 统一继承 MusicProvider."""
from .base import MusicProvider
from .registry import ProviderRegistry

__all__ = ["MusicProvider", "ProviderRegistry"]
