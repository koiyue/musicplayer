# -*- coding: utf-8 -*-
"""音源注册表: 按名称查找 provider, 取代 server 中散落的 if source == \"xx\"."""


class ProviderRegistry:
    def __init__(self):
        self._providers = {}

    def register(self, provider):
        if not getattr(provider, "name", ""):
            raise ValueError("provider 缺少 name")
        self._providers[provider.name] = provider
        return provider

    def get(self, name, default=None):
        return self._providers.get(name, default)

    def names(self):
        return tuple(self._providers)

    def __contains__(self, name):
        return name in self._providers

    def __iter__(self):
        return iter(self._providers.values())


#: 进程内默认注册表
registry = ProviderRegistry()
