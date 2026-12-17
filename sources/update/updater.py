# -*- coding: utf-8 -*-
"""应用内更新模块 (GitHub Releases + 中国大陆多镜像竞速加速 + 单独更新加密 relays.json).

纯标准库实现, 所有网络请求走 urllib(自动遵循应用内代理设置):
1. 检查 GitHub Releases 最新版本与更新说明(并发竞速中国大陆镜像 update.json 与 GitHub API);
2. 应用内流式下载更新包(并发测速优选最快国内加速通道、实时速度/进度、失败无缝切换、SHA-256 完整性校验);
3. 支持单独拉取/校验/覆盖本地加密 relays.json(国内多镜像并发竞速 + HMAC 验签);
4. 桌面端支持直接拉起安装包(.exe/.msi)或解压便携包(.zip)并自动替换重启;
   安卓端返回沙箱内 APK 路径交给原生 MHNative.installApk 唤起系统安装器。
"""
import concurrent.futures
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

from sources import watch_relay
from sources.core.common import UA

DEFAULT_GITHUB_REPO = "koiyue/musicplayer"

# 经实测在中国大陆直连可用的 GitHub Release / Raw 加速镜像池 (名称, URL 前缀)
CN_GITHUB_MIRRORS = (
    ("gh-proxy.org", "https://gh-proxy.org/"),
    ("cdn.gh-proxy.org", "https://cdn.gh-proxy.org/"),
    ("ghfast.top", "https://ghfast.top/"),
    ("gh.catmak.name", "https://gh.catmak.name/"),
    ("v6.gh-proxy.com", "https://v6.gh-proxy.com/"),
    ("edgeone.gh-proxy.org", "https://edgeone.gh-proxy.org/"),
    ("gh-proxy.com", "https://gh-proxy.com/"),
    ("wget.la", "https://wget.la/"),
)
DOWNLOAD_MIRRORS = tuple(prefix for _, prefix in CN_GITHUB_MIRRORS) + ("",)

GITHUB_ACCEL_MODES = ("auto", "cn", "direct", "custom")

_lock = threading.Lock()
_accel_cfg = {"mode": "auto", "mirror": ""}
_preferred_mirror = {"prefix": None, "at": 0.0}  # 最近测速最快的加速前缀 (TTL 10 分钟)

_dl_state = {
    "state": "idle",        # idle | downloading | verifying | ready | error
    "version": "",
    "assetName": "",
    "downloaded": 0,
    "total": 0,
    "percent": 0,
    "speed": 0,             # 当前下载速度 (bytes/sec)
    "mirror": "",           # 当前使用的加速节点/通道名
    "filePath": "",
    "sha256": "",
    "error": "",
    "startedAt": 0.0,
}
_dl_seq = 0
_last_check = {"at": 0.0, "platform": "", "data": None}


def normalize_github_accel(cfg):
    """规范化 GitHub 加速配置."""
    if not isinstance(cfg, dict):
        return {"mode": "auto", "mirror": ""}
    mode = str(cfg.get("mode") or "auto").strip().lower()
    if mode not in GITHUB_ACCEL_MODES:
        mode = "auto"
    mirror = str(cfg.get("mirror") or "").strip()
    if mirror:
        if not mirror.startswith(("http://", "https://")) and " " not in mirror:
            mirror = "https://" + mirror
        if not mirror.endswith("/"):
            mirror += "/"
    return {"mode": mode, "mirror": mirror}


def configure_github_accel(cfg):
    """应用 GitHub 加速配置并清理短期缓存."""
    norm = normalize_github_accel(cfg)
    with _lock:
        _accel_cfg.clear()
        _accel_cfg.update(norm)
        _preferred_mirror["prefix"] = None
        _preferred_mirror["at"] = 0.0
        _last_check["data"] = None
        _last_check["at"] = 0.0
    return dict(norm)


def get_github_accel():
    with _lock:
        return dict(_accel_cfg)


def _remember_fast_mirror(prefix):
    with _lock:
        _preferred_mirror["prefix"] = prefix
        _preferred_mirror["at"] = time.monotonic()


def _get_fast_mirror():
    with _lock:
        if _preferred_mirror["prefix"] is not None and (time.monotonic() - _preferred_mirror["at"]) < 600:
            return _preferred_mirror["prefix"]
    return None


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


def _mirror_label_for_prefix(prefix):
    if not prefix:
        return "GitHub 直连"
    for name, p in CN_GITHUB_MIRRORS:
        if p == prefix:
            return name
    try:
        host = urllib.parse.urlparse(prefix).netloc
        return host or "自定义加速"
    except Exception:
        return "自定义加速"


def _candidate_entries(url, include_direct=None):
    """根据当前 GitHub 加速模式返回 [(显示名, 加速前缀, 完整URL), ...]."""
    u = str(url or "").strip()
    if not u:
        return []
    is_gh_file = u.startswith(("https://github.com/", "https://raw.githubusercontent.com/"))
    if not is_gh_file:
        return [("直连", "", u)]

    cfg = get_github_accel()
    mode = cfg["mode"]
    custom = cfg["mirror"]

    if mode == "direct":
        return [("GitHub 直连", "", u)]

    prefixes = []
    if mode == "custom" and custom:
        prefixes.append(custom)

    fast = _get_fast_mirror()
    if fast is not None:
        if mode != "cn" or fast != "":
            if fast not in prefixes:
                prefixes.append(fast)

    for _, p in CN_GITHUB_MIRRORS:
        if p not in prefixes:
            prefixes.append(p)

    allow_direct = (mode != "cn") if include_direct is None else bool(include_direct)
    if allow_direct and "" not in prefixes:
        prefixes.append("")

    out = []
    seen = set()
    for p in prefixes:
        full = p + u
        if full in seen:
            continue
        seen.add(full)
        out.append((_mirror_label_for_prefix(p), p, full))
    return out


def _mirror_candidates(url):
    return [full for _, _, full in _candidate_entries(url)]


def _fetch_bytes(url, headers=None, timeout=10, max_bytes=2 * 1024 * 1024):
    h = {"User-Agent": UA}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError("响应体积超出限制")
        return data


def _race_fetch_first(tasks, validator, timeout=8.0, max_bytes=2 * 1024 * 1024):
    """并发竞速拉取多个候选地址, 第一个通过 validator 校验的结果立即返回.

    tasks: [(label, prefix, url, headers_or_None), ...]
    validator: fn(raw_bytes) -> parsed_value or None (也可抛异常视为失败)
    返回 (winner_tuple, errors_list), winner_tuple 为 (label, prefix, url, parsed) 或 None.
    """
    if not tasks:
        return None, []
    workers = min(len(tasks), 6)
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
    futs = {}
    errors = []
    winner = None
    try:
        for item in tasks:
            label, prefix, url, hdrs = item
            f = ex.submit(_fetch_bytes, url, hdrs, timeout, max_bytes)
            futs[f] = (label, prefix, url)
        for f in concurrent.futures.as_completed(futs, timeout=timeout + 2.0):
            label, prefix, url = futs[f]
            try:
                raw = f.result()
                parsed = validator(raw)
                if parsed is not None:
                    winner = (label, prefix, url, parsed)
                    if prefix is not None:
                        _remember_fast_mirror(prefix)
                    break
                errors.append("%s: 响应校验未通过" % label)
            except Exception as e:
                errors.append("%s: %s" % (label, e))
    except concurrent.futures.TimeoutError:
        errors.append("竞速超时")
    finally:
        # 不等待仍在超时的慢连接, 拿到最快结果后立即释放
        ex.shutdown(wait=False, cancel_futures=True)
    return winner, errors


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


def _parse_release_json(raw):
    obj = json.loads(raw.decode("utf-8"))
    if not isinstance(obj, dict):
        return None
    if not obj.get("tag_name") and obj.get("version"):
        obj["tag_name"] = str(obj["version"])
    if not obj.get("tag_name"):
        return None
    return obj


def _fetch_latest_release(repo, timeout=8):
    """获取最新 Release 元数据: 优先并发竞速中国大陆加速 update.json 与 GitHub API."""
    cfg = get_github_accel()
    mode = cfg["mode"]
    api_url = "https://api.github.com/repos/%s/releases/latest" % repo
    api_hdrs = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    manifest_url = "https://github.com/%s/releases/latest/download/update.json" % repo
    manifest_cands = _candidate_entries(manifest_url)

    errors = []

    # 1. 第一波并发竞速
    wave1 = []
    if mode == "direct":
        wave1.append(("GitHub API", None, api_url, api_hdrs))
        wave1.append(("GitHub 直连", "", manifest_url, None))
    else:
        # 优先并发 4 个最快的中国大陆加速镜像拉取 Release update.json
        for label, prefix, full in manifest_cands[:4]:
            if prefix == "":
                continue
            wave1.append((label, prefix, full, None))
        # auto / custom 模式下同时竞速官方 GitHub API(有代理时极快, 且兼容旧版无 update.json 的 Release)
        if mode != "cn":
            wave1.append(("GitHub API", None, api_url, api_hdrs))

    winner, errs = _race_fetch_first(wave1, _parse_release_json, timeout=timeout, max_bytes=1024 * 1024)
    errors.extend(errs)
    if winner:
        label, _, _, obj = winner
        obj["_source"] = label
        return obj

    # 2. 第二波兜底: 其余镜像 + jsDelivr 静态 update.json + 官方 API
    wave2 = []
    seen = {u for _, _, u, _ in wave1}
    for label, prefix, full in manifest_cands[4:]:
        if full not in seen:
            seen.add(full)
            wave2.append((label, prefix, full, None))
    for label, u in (
        ("jsDelivr-fastly", "https://fastly.jsdelivr.net/gh/%s@DEV/update.json" % repo),
        ("jsDelivr-gcore", "https://gcore.jsdelivr.net/gh/%s@DEV/update.json" % repo),
        ("jsDelivr-main", "https://fastly.jsdelivr.net/gh/%s@main/update.json" % repo),
    ):
        if u not in seen:
            seen.add(u)
            wave2.append((label, None, u, None))
    if api_url not in seen:
        wave2.append(("GitHub API", None, api_url, api_hdrs))

    winner2, errs2 = _race_fetch_first(wave2, _parse_release_json, timeout=timeout, max_bytes=1024 * 1024)
    errors.extend(errs2)
    if winner2:
        label, _, _, obj = winner2
        obj["_source"] = label
        return obj

    # 若官方 API 明确返回 404 且无任何可用清单, 认为尚无 Release
    if any("HTTP Error 404" in e for e in errors) and all(
        ("404" in e or "timed out" in e.lower()) for e in errors
    ):
        return {"_no_release": True}

    brief = "; ".join(errors[:2]) if errors else "网络超时"
    raise OSError("无法连接 GitHub Releases（%s），请检查网络、代理或 GitHub 加速设置" % brief)


def _fetch_sha256sums(sums_url, asset_name):
    cands = _candidate_entries(sums_url)
    tasks = [(label, prefix, full, None) for label, prefix, full in cands[:5]]

    def _val(raw):
        sha = _extract_sha256_from_text(raw.decode("utf-8", "replace"), asset_name)
        return sha or None

    winner, _ = _race_fetch_first(tasks, _val, timeout=6.0, max_bytes=256 * 1024)
    return winner[3] if winner else ""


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
                sha256 = _fetch_sha256sums(sums_asset["browser_download_url"], asset["name"])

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
        "source": str(rel.get("_source") or ""),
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


def _validate_relays_bytes(raw):
    ver, nodes = watch_relay.unpack_relays_manifest(raw)
    if not nodes:
        return None
    return (ver, nodes, raw)


def update_relays_from_github(data_relays_path, current_relays_version=0, force=False):
    """单独从 GitHub Releases(及中国大陆加速镜像)拉取加密 relays.json, 验签后落盘."""
    repo = get_github_repo()
    relays_release_url = "https://github.com/%s/releases/latest/download/relays.json" % repo
    cands = _candidate_entries(relays_release_url)

    # 1. 第一波: 直接并发竞速最新 Release 的 relays.json (中国大陆加速镜像优先, 无需调用 GitHub API)
    wave1 = [(label, prefix, full, None) for label, prefix, full in cands[:6]]
    winner, errors = _race_fetch_first(wave1, _validate_relays_bytes, timeout=7.0, max_bytes=256 * 1024)

    # 2. 第二波兜底: 其余镜像 + jsDelivr + mirrored raw.githubusercontent.com
    if not winner:
        wave2 = [(label, prefix, full, None) for label, prefix, full in cands[6:]]
        raw_dev = "https://raw.githubusercontent.com/%s/DEV/sources/relays.json" % repo
        raw_main = "https://raw.githubusercontent.com/%s/main/sources/relays.json" % repo
        for label, prefix, full in _candidate_entries(raw_dev)[:3]:
            wave2.append((label + "-DEV", prefix, full, None))
        for label, u in (
            ("jsDelivr-fastly", "https://fastly.jsdelivr.net/gh/%s@DEV/sources/relays.json" % repo),
            ("jsDelivr-gcore", "https://gcore.jsdelivr.net/gh/%s@DEV/sources/relays.json" % repo),
            ("jsDelivr-main", "https://fastly.jsdelivr.net/gh/%s@main/sources/relays.json" % repo),
        ):
            wave2.append((label, None, u, None))
        for label, prefix, full in _candidate_entries(raw_main)[:2]:
            wave2.append((label + "-main", prefix, full, None))
        winner, errs2 = _race_fetch_first(wave2, _validate_relays_bytes, timeout=8.0, max_bytes=256 * 1024)
        errors.extend(errs2)

    if not winner:
        brief = "; ".join(errors[:2]) if errors else "未找到有效的加密 relays.json"
        return {
            "ok": False,
            "updated": False,
            "error": "拉取节点配置失败：" + brief,
        }

    src_label, _, _, (best_ver, best_nodes, best_raw) = winner
    if not force and best_ver <= int(current_relays_version or 0):
        return {
            "ok": True,
            "updated": False,
            "version": int(current_relays_version or best_ver),
            "nodeCount": len(best_nodes),
            "source": src_label,
            "message": "节点配置已是最新（版本 %d · %s）" % (int(current_relays_version or best_ver), src_label),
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
        "source": src_label,
        "message": "已更新节点配置（版本 %d，共 %d 个节点 · %s）" % (best_ver, len(best_nodes), src_label),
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


_PKG_VER_RE = re.compile(r"(\d+(?:\.\d+){1,4})")


def cleanup_installed_updates(data_dir, current_version):
    """启动时自动清理已安装完成或过期的更新包与临时残留(安卓 APK / Windows 安装包通用).

    规则:
    - 总是清理中断下载残留(*.part)、旧版更新脚本(apply_update.bat)和临时解压目录(stage/);
    - 对 updates/ 下的安装包(.apk/.zip/.exe/.msi), 提取文件名版本号:
      若版本 <= 当前运行版本(已安装完成或过时)则自动删除;
      若版本 > 当前运行版本(刚下载完尚未安装)则保留, 避免重复下载;
      无版本号的包在超过 24 小时后视为残留自动清理。
    返回已清理的文件/目录数量。
    """
    updates_dir = os.path.join(str(data_dir or ""), "updates")
    if not os.path.isdir(updates_dir):
        return 0
    removed = 0
    now_ts = time.time()
    try:
        entries = list(os.listdir(updates_dir))
    except OSError:
        return 0
    for name in entries:
        fp = os.path.join(updates_dir, name)
        low = name.lower()
        try:
            if os.path.isdir(fp):
                if low == "stage":
                    shutil.rmtree(fp, ignore_errors=True)
                    removed += 1
                continue
            if not os.path.isfile(fp):
                continue
            if low.endswith(".part") or low == "apply_update.bat":
                os.remove(fp)
                removed += 1
                continue
            if low.endswith((".apk", ".zip", ".exe", ".msi")):
                m = _PKG_VER_RE.search(name)
                if m:
                    if not is_newer_version(m.group(1), current_version):
                        os.remove(fp)
                        removed += 1
                else:
                    try:
                        age = now_ts - os.path.getmtime(fp)
                    except OSError:
                        age = 0
                    if age > 86400:
                        os.remove(fp)
                        removed += 1
        except OSError:
            continue
    return removed


def _probe_download_candidate(entry, timeout=4.5):
    """快速探测下载通道是否可达且返回二进制内容(非 HTML 错误页)."""
    label, prefix, url = entry
    t0 = time.monotonic()
    req = urllib.request.Request(
        url,
        headers={"User-Agent": UA, "Range": "bytes=0-16383"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        ctype = str(resp.headers.get("Content-Type") or "").lower()
        if "text/html" in ctype:
            raise ValueError("镜像返回 HTML 页面")
        chunk = resp.read(4096)
        if not chunk:
            raise ValueError("响应为空")
        if chunk.lstrip()[:15].lower().startswith((b"<!doctype html", b"<html")):
            raise ValueError("镜像返回 HTML 内容")
    return (time.monotonic() - t0, entry)


def _select_fastest_download_order(url):
    """并发探测前几个加速通道, 把最快响应的通道排在最前, 其余按序兜底."""
    entries = _candidate_entries(url)
    if len(entries) <= 1:
        return entries

    probe_pool = entries[:5]
    # auto 模式下把直连也纳入首批测速(有代理时直连最快, 无代理时国内镜像胜出)
    cfg = get_github_accel()
    if cfg["mode"] == "auto":
        direct_entry = next((e for e in entries if e[1] == ""), None)
        if direct_entry and direct_entry not in probe_pool:
            probe_pool = entries[:4] + [direct_entry]

    ex = concurrent.futures.ThreadPoolExecutor(max_workers=len(probe_pool))
    futs = {ex.submit(_probe_download_candidate, e, 4.5): e for e in probe_pool}
    winner = None
    try:
        for f in concurrent.futures.as_completed(futs, timeout=5.5):
            try:
                _, entry = f.result()
                winner = entry
                _remember_fast_mirror(entry[1])
                break
            except Exception:
                continue
    except concurrent.futures.TimeoutError:
        pass
    finally:
        ex.shutdown(wait=False, cancel_futures=True)

    if not winner:
        return entries
    ordered = [winner] + [e for e in entries if e[2] != winner[2]]
    return ordered


def start_download(asset_url, asset_name, version, expected_sha256, data_dir):
    """在后台线程流式下载更新安装包(自动优选最快国内加速通道 + 校验 SHA-256)."""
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
            "speed": 0,
            "mirror": "正在优选加速节点…",
            "filePath": "",
            "sha256": "",
            "error": "",
            "startedAt": time.monotonic(),
        })

    def _worker():
        tmp_path = final_path + ".part"
        last_err = ""
        ordered_entries = _select_fastest_download_order(u)
        for label, prefix, cand_url in ordered_entries:
            h = hashlib.sha256()
            got = 0
            total = 0
            try:
                with _lock:
                    if seq != _dl_seq:
                        return
                    _dl_state["mirror"] = label
                    _dl_state["speed"] = 0
                    _dl_state["downloaded"] = 0
                    _dl_state["percent"] = 0
                req = urllib.request.Request(cand_url, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=22) as resp:
                    ctype = str(resp.headers.get("Content-Type") or "").lower()
                    if "text/html" in ctype:
                        raise ValueError("加速节点返回非安装包页面")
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
                    win_t = time.monotonic()
                    win_b = 0
                    cur_speed = 0
                    first_chunk = True
                    with open(tmp_path, "wb") as f:
                        while True:
                            chunk = resp.read(65536)
                            if not chunk:
                                break
                            if first_chunk:
                                first_chunk = False
                                if chunk.lstrip()[:15].lower().startswith((b"<!doctype html", b"<html")):
                                    raise ValueError("加速节点返回 HTML 错误页")
                            f.write(chunk)
                            h.update(chunk)
                            got += len(chunk)
                            win_b += len(chunk)
                            now_t = time.monotonic()
                            dt = now_t - win_t
                            if dt >= 0.45:
                                cur_speed = int(win_b / dt)
                                win_t = now_t
                                win_b = 0
                            pct = min(99, int(got * 100 / total)) if total > 0 else 0
                            with _lock:
                                if seq != _dl_seq:
                                    return
                                _dl_state["downloaded"] = got
                                _dl_state["percent"] = pct
                                _dl_state["speed"] = cur_speed
                if got <= 0:
                    raise OSError("下载文件为空")
                if total > 0 and got < total:
                    raise OSError("连接提前断开 (%d/%d)" % (got, total))
                with _lock:
                    if seq != _dl_seq:
                        return
                    _dl_state["state"] = "verifying"
                    _dl_state["speed"] = 0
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
                _remember_fast_mirror(prefix)
                with _lock:
                    if seq != _dl_seq:
                        return
                    _dl_state.update({
                        "state": "ready",
                        "downloaded": got,
                        "total": total or got,
                        "percent": 100,
                        "speed": 0,
                        "mirror": label,
                        "filePath": final_path,
                        "sha256": digest,
                        "error": "",
                    })
                return
            except Exception as e:
                last_err = "%s: %s" % (label, e)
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
                "speed": 0,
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
                       else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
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
                "rmdir /S /Q \"%s\" >nul 2>&1\r\n"
                "del /F /Q \"%s\" >nul 2>&1\r\n"
                "%s\r\n"
                "del \"%%~f0\" >nul 2>&1\r\n"
            ) % (pid, pid, src_root, app_dir, stage_dir, fp, relaunch)
            with open(bat_path, "w", encoding="utf-8") as f:
                f.write(script)
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
            subprocess.Popen(["cmd", "/c", bat_path], creationflags=creationflags)
            return {"ok": True, "shouldExit": True, "message": "更新脚本已就绪，程序将在退出后自动完成替换并重启"}
        except Exception as e:
            return {"ok": False, "error": "解压更新包失败: %s" % e}

    return {"ok": False, "error": "不支持的更新包格式"}
