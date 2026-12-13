# -*- coding: utf-8 -*-
"""应用内更新模块 (GitHub Releases + 国内镜像兜底 + 单独更新加密 relays.json).

纯标准库实现, 所有网络请求走 urllib(自动遵循应用内代理设置):
1. 检查 GitHub Releases 最新版本与更新说明(支持桌面端与安卓端资产匹配);
2. 应用内流式下载更新包(带实时进度、镜像兜底、SHA-256 完整性校验);
3. 支持单独拉取/校验/覆盖本地加密 relays.json(无需重装整个程序);
4. 桌面端支持直接拉起安装包(.exe/.msi)或解压便携包(.zip)并自动替换重启;
   安卓端返回沙箱内 APK 路径交给原生 MHNative.installApk 唤起系统安装器。
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from . import watch_relay
from .common import UA

DEFAULT_GITHUB_REPO = "koiyue/musicplayer"
DOWNLOAD_MIRRORS = (
    "",
    "https://ghfast.top/",
    "https://gh-proxy.com/",
)

_lock = threading.Lock()
_dl_state = {
    "state": "idle",        # idle | downloading | verifying | ready | error
    "version": "",
    "assetName": "",
    "downloaded": 0,
    "total": 0,
    "percent": 0,
    "filePath": "",
    "sha256": "",
    "error": "",
    "startedAt": 0.0,
}
_dl_seq = 0
_last_check = {"at": 0.0, "platform": "", "data": None}


def get_github_repo():
    env_repo = (os.environ.get("MUSICHUB_UPDATE_REPO") or "").strip().strip("/")
    if env_repo and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", env_repo):
        return env_repo
    return DEFAULT_GITHUB_REPO


def parse_version(ver):
    """解析版本号为整数元组, 兼容 v1.0.2.27 / 1.0.2.28-beta 等."""
    s = str(ver or "").strip()
    if s.lower().startswith("v"):
        s = s[1:]
    s = s.split("-", 1)[0].split("+", 1)[0]
    nums = []
    for part in s.split("."):
        m = re.match(r"(\d+)", part.strip())
        nums.append(int(m.group(1)) if m else 0)
    return tuple(nums) if nums else (0,)


def is_newer_version(latest, current):
    a = list(parse_version(latest))
    b = list(parse_version(current))
    n = max(len(a), len(b))
    a.extend([0] * (n - len(a)))
    b.extend([0] * (n - len(b)))
    return tuple(a) > tuple(b)


def _fetch_bytes(url, headers=None, timeout=12, max_bytes=2 * 1024 * 1024):
    h = {"User-Agent": UA}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError("响应体积超出限制")
        return data


def _extract_sha256_from_text(text, asset_name):
    if not text:
        return ""
    low_name = (asset_name or "").lower()
    for line in str(text).splitlines():
        m = re.search(r"\b([0-9a-fA-F]{64})\b", line)
        if not m:
            continue
        if not low_name or low_name in line.lower():
            return m.group(1).lower()
    return ""


def _asset_digest(asset):
    dig = str((asset or {}).get("digest") or "").strip()
    m = re.fullmatch(r"sha256:([0-9a-fA-F]{64})", dig, re.I)
    return m.group(1).lower() if m else ""


def _pick_platform_asset(assets, platform_name):
    items = [a for a in (assets or []) if isinstance(a, dict) and a.get("name") and a.get("browser_download_url")]
    if platform_name == "android":
        apks = [a for a in items if a["name"].lower().endswith(".apk")]
        if not apks:
            return None
        apks.sort(key=lambda a: (0 if "release" in a["name"].lower() else 1, len(a["name"])))
        return apks[0]
    # desktop (Windows): 优先安装包 .exe/.msi, 其次便携压缩包 .zip
    exes = [a for a in items if a["name"].lower().endswith((".exe", ".msi"))]
    if exes:
        exes.sort(key=lambda a: (0 if "setup" in a["name"].lower() else 1, len(a["name"])))
        return exes[0]
    zips = [a for a in items if a["name"].lower().endswith(".zip")]
    if zips:
        zips.sort(key=lambda a: (0 if "win" in a["name"].lower() or "galaxveil" in a["name"].lower() else 1, len(a["name"])))
        return zips[0]
    return None


def _pick_relays_asset(assets):
    for a in (assets or []):
        if isinstance(a, dict) and str(a.get("name") or "").lower() == "relays.json" and a.get("browser_download_url"):
            return a
    return None


def _fetch_latest_release(repo, timeout=10):
    api_url = "https://api.github.com/repos/%s/releases/latest" % repo
    last_err = None
    # 1. 首选官方 GitHub Releases API (走应用内代理)
    try:
        raw = _fetch_bytes(
            api_url,
            headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
            timeout=timeout,
        )
        obj = json.loads(raw.decode("utf-8"))
        if isinstance(obj, dict) and obj.get("tag_name"):
            return obj
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"_no_release": True}
        last_err = "GitHub API HTTP %s" % e.code
    except Exception as e:
        last_err = str(e)

    # 2. 兜底: 尝试仓库根目录静态 update.json (经 jsDelivr / raw 镜像, 国内免代理可用)
    static_urls = (
        "https://fastly.jsdelivr.net/gh/%s@main/update.json" % repo,
        "https://gcore.jsdelivr.net/gh/%s@main/update.json" % repo,
        "https://raw.githubusercontent.com/%s/main/update.json" % repo,
    )
    for u in static_urls:
        try:
            raw = _fetch_bytes(u, timeout=7)
            obj = json.loads(raw.decode("utf-8"))
            if isinstance(obj, dict) and (obj.get("tag_name") or obj.get("version")):
                if "tag_name" not in obj and obj.get("version"):
                    obj["tag_name"] = str(obj["version"])
                return obj
        except Exception:
            continue
    raise OSError(last_err or "无法连接 GitHub Releases，请检查网络或代理设置")


def check_update(current_version, platform_name="desktop", force=False):
    """检查 GitHub Releases 最新版本."""
    now = time.monotonic()
    with _lock:
        if (not force and _last_check["data"] is not None
                and _last_check["platform"] == platform_name
                and now - _last_check["at"] < 120):
            return dict(_last_check["data"])

    repo = get_github_repo()
    try:
        rel = _fetch_latest_release(repo)
    except Exception as e:
        return {
            "ok": False,
            "currentVersion": str(current_version),
            "repo": repo,
            "error": str(e),
        }

    if rel.get("_no_release"):
        out = {
            "ok": True,
            "hasUpdate": False,
            "currentVersion": str(current_version),
            "latestVersion": str(current_version),
            "notes": "",
            "repo": repo,
            "message": "当前仓库暂未发布 Release 版本",
        }
        with _lock:
            _last_check.update({"at": now, "platform": platform_name, "data": out})
        return dict(out)

    tag = str(rel.get("tag_name") or "").strip()
    latest = tag[1:] if tag.lower().startswith("v") else tag
    assets = rel.get("assets") if isinstance(rel.get("assets"), list) else []
    asset = _pick_platform_asset(assets, platform_name)
    relays_asset = _pick_relays_asset(assets)
    notes = str(rel.get("body") or "").strip()[:4000]
    sha256 = ""
    if asset:
        sha256 = _asset_digest(asset) or _extract_sha256_from_text(notes, asset["name"])
        if not sha256:
            sums_asset = next(
                (a for a in assets if isinstance(a, dict)
                 and str(a.get("name") or "").lower() in ("sha256sums.txt", "sha256sums", "checksums.txt")
                 and a.get("browser_download_url")),
                None,
            )
            if sums_asset:
                for prefix in DOWNLOAD_MIRRORS:
                    try:
                        raw_sums = _fetch_bytes(prefix + sums_asset["browser_download_url"], timeout=6, max_bytes=256 * 1024)
                        sha256 = _extract_sha256_from_text(raw_sums.decode("utf-8", "replace"), asset["name"])
                        if sha256:
                            break
                    except Exception:
                        continue

    out = {
        "ok": True,
        "hasUpdate": is_newer_version(latest, current_version),
        "currentVersion": str(current_version),
        "latestVersion": latest or str(current_version),
        "tagName": tag,
        "title": str(rel.get("name") or tag or latest),
        "notes": notes,
        "publishedAt": str(rel.get("published_at") or ""),
        "htmlUrl": str(rel.get("html_url") or ("https://github.com/%s/releases" % repo)),
        "repo": repo,
        "assetName": asset["name"] if asset else "",
        "assetSize": int(asset.get("size") or 0) if asset else 0,
        "assetUrl": asset["browser_download_url"] if asset else "",
        "sha256": sha256,
        "hasRelaysAsset": bool(relays_asset),
        "relaysAssetUrl": relays_asset["browser_download_url"] if relays_asset else "",
    }
    with _lock:
        _last_check.update({"at": now, "platform": platform_name, "data": out})
    return dict(out)


def _mirror_candidates(url):
    u = str(url or "").strip()
    if not u:
        return []
    out = []
    if u.startswith(("https://github.com/", "https://raw.githubusercontent.com/")):
        for prefix in DOWNLOAD_MIRRORS:
            out.append(prefix + u)
    else:
        out.append(u)
    return out


def update_relays_from_github(data_relays_path, current_relays_version=0, force=False):
    """单独从 GitHub Releases(及仓库镜像)拉取加密 relays.json, 验签后落盘."""
    repo = get_github_repo()
    candidates = []
    # 1. 尝试从最新 Release 的 relays.json 资产下载
    try:
        rel = _fetch_latest_release(repo, timeout=8)
        if isinstance(rel, dict) and not rel.get("_no_release"):
            ra = _pick_relays_asset(rel.get("assets") or [])
            if ra and ra.get("browser_download_url"):
                candidates.extend(_mirror_candidates(ra["browser_download_url"]))
    except Exception:
        pass
    # 2. 兜底: 直接从仓库分支拉取加密 relays.json (优先国内/亚太 jsDelivr 镜像, 再走 raw)
    candidates.extend([
        "https://fastly.jsdelivr.net/gh/%s@main/sources/relays.json" % repo,
        "https://gcore.jsdelivr.net/gh/%s@main/sources/relays.json" % repo,
        "https://raw.githubusercontent.com/%s/main/sources/relays.json" % repo,
        "https://fastly.jsdelivr.net/gh/%s@DEV/sources/relays.json" % repo,
        "https://gcore.jsdelivr.net/gh/%s@DEV/sources/relays.json" % repo,
        "https://raw.githubusercontent.com/%s/DEV/sources/relays.json" % repo,
        "https://fastly.jsdelivr.net/gh/%s@main/relays.json" % repo,
        "https://raw.githubusercontent.com/%s/main/relays.json" % repo,
    ])

    best_ver = 0
    best_nodes = None
    best_raw = None
    last_err = ""
    seen_urls = set()
    for url in candidates:
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        try:
            raw = _fetch_bytes(url, timeout=8, max_bytes=256 * 1024)
            ver, nodes = watch_relay.unpack_relays_manifest(raw)
            if ver > best_ver:
                best_ver = ver
                best_nodes = nodes
                best_raw = raw
            # 若已拿到比本地更新的版本, 无需再等其余低优镜像
            if best_ver > int(current_relays_version or 0):
                break
        except Exception as e:
            last_err = str(e)
            continue

    if not best_nodes or not best_raw:
        return {
            "ok": False,
            "updated": False,
            "error": "拉取节点配置失败：" + (last_err or "未找到有效的加密 relays.json"),
        }
    if not force and best_ver <= int(current_relays_version or 0):
        return {
            "ok": True,
            "updated": False,
            "version": int(current_relays_version or best_ver),
            "nodeCount": len(best_nodes),
            "message": "节点配置已是最新（版本 %d）" % int(current_relays_version or best_ver),
        }

    parent = os.path.dirname(os.path.abspath(data_relays_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = data_relays_path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(best_raw)
    os.replace(tmp, data_relays_path)
    return {
        "ok": True,
        "updated": True,
        "version": best_ver,
        "nodeCount": len(best_nodes),
        "message": "已更新节点配置（版本 %d，共 %d 个节点）" % (best_ver, len(best_nodes)),
    }


def get_download_progress():
    with _lock:
        return dict(_dl_state)


def _safe_asset_name(name):
    base = os.path.basename(str(name or "").strip())
    base = re.sub(r"[^A-Za-z0-9._-]", "_", base)
    return base[:120] or "update.bin"


def _cleanup_old_updates(updates_dir, keep_name):
    try:
        for fname in os.listdir(updates_dir):
            if fname == keep_name:
                continue
            fp = os.path.join(updates_dir, fname)
            if os.path.isfile(fp):
                try:
                    os.remove(fp)
                except OSError:
                    pass
    except OSError:
        pass


def start_download(asset_url, asset_name, version, expected_sha256, data_dir):
    """在后台线程流式下载更新安装包, 自动校验 SHA-256."""
    global _dl_seq
    u = str(asset_url or "").strip()
    if not u.startswith(("https://", "http://")):
        return {"ok": False, "error": "下载地址无效"}
    safe_name = _safe_asset_name(asset_name)
    updates_dir = os.path.join(data_dir, "updates")
    os.makedirs(updates_dir, exist_ok=True)
    final_path = os.path.join(updates_dir, safe_name)

    with _lock:
        if _dl_state["state"] in ("downloading", "verifying"):
            return {"ok": True, "progress": dict(_dl_state)}
        _dl_seq += 1
        seq = _dl_seq
        _dl_state.update({
            "state": "downloading",
            "version": str(version or ""),
            "assetName": safe_name,
            "downloaded": 0,
            "total": 0,
            "percent": 0,
            "filePath": "",
            "sha256": "",
            "error": "",
            "startedAt": time.monotonic(),
        })

    def _worker():
        tmp_path = final_path + ".part"
        last_err = ""
        for cand_url in _mirror_candidates(u):
            h = hashlib.sha256()
            got = 0
            total = 0
            try:
                req = urllib.request.Request(cand_url, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=25) as resp:
                    try:
                        total = int(resp.headers.get("Content-Length") or 0)
                    except (TypeError, ValueError):
                        total = 0
                    with _lock:
                        if seq != _dl_seq:
                            return
                        _dl_state["total"] = total
                        _dl_state["downloaded"] = 0
                        _dl_state["percent"] = 0
                    with open(tmp_path, "wb") as f:
                        while True:
                            chunk = resp.read(65536)
                            if not chunk:
                                break
                            f.write(chunk)
                            h.update(chunk)
                            got += len(chunk)
                            pct = min(99, int(got * 100 / total)) if total > 0 else 0
                            with _lock:
                                if seq != _dl_seq:
                                    return
                                _dl_state["downloaded"] = got
                                _dl_state["percent"] = pct
                if got <= 0:
                    raise OSError("下载文件为空")
                with _lock:
                    if seq != _dl_seq:
                        return
                    _dl_state["state"] = "verifying"
                digest = h.hexdigest().lower()
                exp = str(expected_sha256 or "").strip().lower()
                if exp and digest != exp:
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
                    raise ValueError("SHA-256 完整性校验失败")
                os.replace(tmp_path, final_path)
                _cleanup_old_updates(updates_dir, safe_name)
                with _lock:
                    if seq != _dl_seq:
                        return
                    _dl_state.update({
                        "state": "ready",
                        "downloaded": got,
                        "total": total or got,
                        "percent": 100,
                        "filePath": final_path,
                        "sha256": digest,
                        "error": "",
                    })
                return
            except Exception as e:
                last_err = str(e)
                try:
                    if os.path.isfile(tmp_path):
                        os.remove(tmp_path)
                except OSError:
                    pass
                continue
        with _lock:
            if seq != _dl_seq:
                return
            _dl_state.update({
                "state": "error",
                "error": "下载失败：" + (last_err or "网络异常"),
            })

    threading.Thread(target=_worker, daemon=True, name="mh-updater-dl").start()
    return {"ok": True, "progress": get_download_progress()}


def install_desktop_update(file_path, data_dir):
    """桌面端(Windows)安装已下载的更新包(.exe/.msi 直接启动, .zip 自动覆盖重启)."""
    updates_dir = os.path.abspath(os.path.join(data_dir, "updates"))
    fp = os.path.abspath(str(file_path or ""))
    if not fp or not fp.startswith(updates_dir + os.sep) or not os.path.isfile(fp):
        return {"ok": False, "error": "更新包不存在，请重新下载"}

    low = fp.lower()
    if low.endswith((".exe", ".msi")):
        try:
            if low.endswith(".msi"):
                subprocess.Popen(["msiexec", "/i", fp])
            else:
                os.startfile(fp)  # type: ignore[attr-defined]
            return {"ok": True, "shouldExit": True, "message": "已启动安装程序，请按提示完成更新"}
        except Exception as e:
            return {"ok": False, "error": "无法启动安装程序: %s" % e}

    if low.endswith(".zip"):
        stage_dir = os.path.join(updates_dir, "stage")
        try:
            if os.path.isdir(stage_dir):
                shutil.rmtree(stage_dir, ignore_errors=True)
            os.makedirs(stage_dir, exist_ok=True)
            with zipfile.ZipFile(fp, "r") as zf:
                for member in zf.infolist():
                    dest = os.path.abspath(os.path.join(stage_dir, member.filename))
                    if not (dest == stage_dir or dest.startswith(stage_dir + os.sep)):
                        raise ValueError("压缩包包含非法路径")
                zf.extractall(stage_dir)
            # 若压缩包顶层包裹了单一目录(如 Galaxveil/), 自动进入该目录
            entries = [e for e in os.listdir(stage_dir) if not e.startswith("__MACOSX")]
            src_root = stage_dir
            if len(entries) == 1 and os.path.isdir(os.path.join(stage_dir, entries[0])):
                src_root = os.path.join(stage_dir, entries[0])
            app_dir = (os.path.dirname(os.path.abspath(sys.executable))
                       if getattr(sys, "frozen", False)
                       else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            exe_path = os.path.join(app_dir, "Galaxveil.exe")
            bat_path = os.path.join(updates_dir, "apply_update.bat")
            pid = os.getpid()
            relaunch = ('start "" "%s"' % exe_path) if os.path.isfile(exe_path) else ""
            script = (
                "@echo off\r\n"
                "chcp 65001 >nul\r\n"
                ":wait\r\n"
                "tasklist /FI \"PID eq %d\" 2>nul | find \"%d\" >nul\r\n"
                "if not errorlevel 1 (\r\n"
                "  timeout /t 1 /nobreak >nul\r\n"
                "  goto wait\r\n"
                ")\r\n"
                "robocopy \"%s\" \"%s\" /E /XD data /R:3 /W:1 >nul\r\n"
                "%s\r\n"
                "rmdir /S /Q \"%s\" >nul 2>&1\r\n"
                "del \"%%~f0\" >nul 2>&1\r\n"
            ) % (pid, pid, src_root, app_dir, relaunch, stage_dir)
            with open(bat_path, "w", encoding="utf-8") as f:
                f.write(script)
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
            subprocess.Popen(["cmd", "/c", bat_path], creationflags=creationflags)
            return {"ok": True, "shouldExit": True, "message": "更新脚本已就绪，程序将在退出后自动完成替换并重启"}
        except Exception as e:
            return {"ok": False, "error": "解压更新包失败: %s" % e}

    return {"ok": False, "error": "不支持的更新包格式"}
