# -*- coding: utf-8 -*-
"""更新检查与下载路由"""
from sources.update import updater
import os
import threading
from ._core import S


class UpdateRoutes:
    """更新检查与下载路由(Handler 的 mixin)"""

    def _get_api_update_check(self, path, parsed, qs, g):
        from sources.core.version import VERSION
        plat = "android" if S.MOBILE_UI else "desktop"
        return self._send(200, updater.check_update(VERSION, platform_name=plat, force=(g("force") == "1")))

    def _get_api_update_progress(self, path, parsed, qs, g):
        return self._send(200, updater.get_download_progress())

    def _post_api_update_relays(self, path, parsed, body):
        cur_ver, _ = S._get_relay_pool()
        out = updater.update_relays_from_github(
            S.DATA_RELAYS_FILE, current_relays_version=cur_ver, force=bool(body.get("force")))
        if out.get("ok"):
            S._reload_relays()
            out["relays"] = S._get_relays_status(probe=True)
        return self._send(200 if out.get("ok") else 502, out)

    def _post_api_update_download(self, path, parsed, body):
        out = updater.start_download(
            body.get("assetUrl"), body.get("assetName"),
            body.get("version"), body.get("sha256"), S.DATA_DIR)
        return self._send(200 if out.get("ok") else 400, out)

    def _post_api_update_install(self, path, parsed, body):
        fp = str(body.get("filePath") or "")
        if S.MOBILE_UI:
            updates_dir = os.path.abspath(os.path.join(S.DATA_DIR, "updates"))
            ap = os.path.abspath(fp)
            if not ap.startswith(updates_dir + os.sep) or not os.path.isfile(ap):
                return self._send(400, {"ok": False, "error": "安装包不存在，请重新下载"})
            return self._send(200, {"ok": True, "nativeInstall": True, "filePath": ap})
        out = updater.install_desktop_update(fp, S.DATA_DIR)
        if out.get("ok") and out.get("shouldExit"):
            hook = getattr(S, "desktop_exit_hook", None)
            if callable(hook):
                threading.Timer(0.4, hook).start()
            else:
                threading.Timer(1.2, os._exit, args=(0,)).start()
        return self._send(200 if out.get("ok") else 400, out)
