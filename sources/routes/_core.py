# -*- coding: utf-8 -*-
"""sources.server 的惰性代理: 路由 mixin 经 S.xxx 访问 server 模块级名称.

放在函数调用时才解析, 既避免循环导入, 也保证运行期被改写的全局变量(如 _audio_quality)读到最新值.
"""
import importlib


class _ServerNamespace:
    def __getattr__(self, name):
        return getattr(importlib.import_module('sources.server'), name)


S = _ServerNamespace()
