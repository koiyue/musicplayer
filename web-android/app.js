/* MusicHub Android 移动端界面: 复用同一套 /api/* 后端, 只重写交互与布局 */
"use strict";

const TOKEN = (document.querySelector('meta[name="mh-token"]') || {}).content || "";
const $ = (id) => document.getElementById(id);
const SRC_NAME = {
  netease: "网易云", qq: "QQ音乐", migu: "咪咕", bilibili: "哔哩哔哩", douyin: "抖音", douyu: "斗鱼",
};
const SRC_ORDER = ["netease", "qq", "migu", "bilibili", "douyin", "douyu"];

const state = {
  source: "netease",
  queue: [],          // 播放队列(与当前视图列表解耦, 便于记住上次播放列表)
  viewSongs: [],      // 当前视图展示的歌曲列表
  index: -1,
  mode: "loop",       // loop | order | single | shuffle
  view: null,
  homeCards: [],
  searchSongs: [],
  login: {},          // src -> status 对象
  tab: "home",        // 一级为音源时的二级页签: home | mylists | history
  root: "src",        // src | mine
  mineLists: [],      // 本机歌单
};

const audio = $("audio");

/* ---------------- 基础工具 ---------------- */
function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function fmt(sec) {
  sec = Math.max(0, Math.floor(Number(sec) || 0));
  const m = Math.floor(sec / 60), s = sec % 60;
  return m + ":" + (s < 10 ? "0" : "") + s;
}
function withTok(url) {
  return url + (url.indexOf("?") === -1 ? "?" : "&") + "t=" + encodeURIComponent(TOKEN);
}
async function api(url, opts) {
  const o = Object.assign({}, opts);
  o.headers = Object.assign({}, o.headers, { "X-MH-Token": TOKEN });
  const r = await fetch(url, o);
  return r.json();
}
let toastTimer = null;
function toast(msg, ms) {
  const t = $("toast");
  t.textContent = msg;
  t.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.add("hidden"), ms || 2200);
}

const {applyAppearance, normalizeAppearance, refreshSelects, closeSelect} = window.MusicHubControls;

// 沉浸式状态栏: 首屏同步原生安全区(避免 WebView 下 env(safe-area-inset-*) 为 0)并自动切换深/浅状态栏图标
function syncNativeSafeArea() {
  if (!window.MHNative || typeof window.MHNative.getSafeAreaInsets !== "function") return;
  try {
    const raw = window.MHNative.getSafeAreaInsets();
    const ins = raw ? JSON.parse(raw) : null;
    if (!ins || typeof ins !== "object") return;
    const st = document.documentElement.style;
    if (Number.isFinite(ins.top)) st.setProperty("--safe-top", ins.top + "px");
    if (Number.isFinite(ins.bottom)) st.setProperty("--safe-bottom", ins.bottom + "px");
    if (Number.isFinite(ins.left)) st.setProperty("--safe-left", ins.left + "px");
    if (Number.isFinite(ins.right)) st.setProperty("--safe-right", ins.right + "px");
  } catch (e) {}
}
function syncNativeStatusBar() {
  if (!window.MHNative) return;
  try {
    const app = document.documentElement.dataset.appearance || "classic";
    const videoEl = document.getElementById("videopage");
    const liveEl = document.getElementById("bili-live-overlay");
    const videoOpen = !!(videoEl && !videoEl.classList.contains("hidden"));
    const liveOpen = !!(liveEl && !liveEl.classList.contains("hidden"));
    const darkOverlay = videoOpen || liveOpen;
    if (typeof window.MHNative.setStatusBarStyle === "function") {
      window.MHNative.setStatusBarStyle(app, darkOverlay);
    } else if (typeof window.MHNative.setStatusBarLight === "function") {
      window.MHNative.setStatusBarLight(app.endsWith("-light") && !darkOverlay);
    }
  } catch (e) {}
}
syncNativeSafeArea();
syncNativeStatusBar();
{
  const syncTopScrolled = () => {
    const topEl = document.getElementById("top");
    if (!topEl) return;
    const y = window.scrollY || document.documentElement.scrollTop || document.body.scrollTop || 0;
    topEl.classList.toggle("scrolled", y > 10);
  };
  window.addEventListener("scroll", syncTopScrolled, {passive: true});
  document.body.addEventListener("scroll", syncTopScrolled, {passive: true});
  syncTopScrolled();
}
if (window.MHNative && typeof MutationObserver === "function") {
  const _sbObs = new MutationObserver(() => syncNativeStatusBar());
  _sbObs.observe(document.documentElement, {attributes: true, attributeFilter: ["data-appearance"]});
  const _watchEl = (el) => {
    if (el) _sbObs.observe(el, {attributes: true, attributeFilter: ["class"]});
  };
  _watchEl(document.getElementById("videopage"));
  _watchEl(document.getElementById("bili-live-overlay"));
  new MutationObserver((muts) => {
    for (const m of muts) {
      for (const n of m.addedNodes || []) {
        if (n && n.id === "bili-live-overlay") {
          _watchEl(n);
          syncNativeStatusBar();
        }
      }
    }
  }).observe(document.body, {childList: true});
}
const DEFAULT_PROXY = {mode: "system", http: "", https: ""};
const DEFAULT_GITHUB_ACCEL = {mode: "auto", mirror: ""};
const DEFAULT_SKIN = {enabled: false, type: "", url: "", data: "", fit: "cover", name: "", size: 0};
let savedAppearance = "classic";
let savedAudioQuality = "exhigh";
let savedBiliAnonymous = false;
let savedBiliFeedCols = 2;
let savedProxy = Object.assign({}, DEFAULT_PROXY);
let savedGithubAccel = Object.assign({}, DEFAULT_GITHUB_ACCEL);
let savedSkin = Object.assign({}, DEFAULT_SKIN);
let skinDraft = Object.assign({}, DEFAULT_SKIN);
let skinUploadPending = false;
let skinUploadSeq = 0;
let appearanceRevision = 0;

function skinObjectFit(fit) {
  return ["fill", "contain", "cover"].includes(fit) ? fit : DEFAULT_SKIN.fit;
}
function normalizeSkin(value) {
  const s = value && typeof value === "object" ? value : {};
  const url = typeof s.url === "string" ? s.url : (typeof s.path === "string" ? s.path : "");
  const data = typeof s.data === "string" ? s.data : "";
  const m = data.match(/^data:(image|video)\/[a-z0-9.+-]+(?:;[^,]*)?,/i);
  const type = s.type === "image" || s.type === "video" ? s.type : (m ? m[1].toLowerCase() : "");
  const fit = skinObjectFit(s.fit);
  let cleanUrl = "";
  if (url && /^\/skin\?name=[^#\s]+$/i.test(url)) {
    try {
      const parsed = new URL(url, location.origin);
      const stored = parsed.searchParams.get("name") || "";
      if (stored && stored === stored.replace(/[\\/]/g, "")) {
        cleanUrl = "/skin?name=" + encodeURIComponent(stored);
      }
    } catch (_) {}
  }
  const validUrl = !!cleanUrl;
  const validData = !!(data && m && m[1].toLowerCase() === type);
  if ((!validUrl && !validData) || !type) return Object.assign({}, DEFAULT_SKIN, {fit});
  return {
    enabled: s.enabled !== false,
    type,
    url: cleanUrl,
    data,
    fit,
    name: typeof s.name === "string" ? s.name.slice(0, 160) : "",
    size: Number.isFinite(Number(s.size)) ? Math.max(0, Number(s.size)) : 0,
  };
}
function skinSource(value) {
  const s = normalizeSkin(value);
  return s.url || s.data || "";
}
function skinMediaSrc(source) {
  if (!source || source.startsWith("data:") || source.startsWith("blob:")) return source;
  return source.startsWith("/") ? withTok(source) : source;
}
function skinForSave(value) {
  const s = normalizeSkin(value);
  const out = {
    enabled: Boolean(s.enabled && (s.url || s.data)),
    type: s.type,
    url: s.url || "",
    name: s.name || "",
    fit: s.fit,
    size: s.size || 0,
  };
  if (!s.url && s.data && s.type === "image") out.data = s.data;
  if (!s.url && s.type === "video") out.enabled = false;
  return out;
}
function applySkinSettings(value) {
  const s = normalizeSkin(value);
  const root = document.body;
  const bg = $("skin-bg"), img = $("skin-bg-image"), video = $("skin-bg-video");
  if (!bg || !img || !video) return;
  video.pause();
  video.removeAttribute("src");
  img.removeAttribute("src");
  img.style.objectFit = skinObjectFit(s.fit);
  video.style.objectFit = skinObjectFit(s.fit);
  img.style.display = "none";
  video.style.display = "none";
  if (!s.enabled || !skinSource(s)) {
    root.classList.remove("skin-active");
    return;
  }
  root.classList.add("skin-active");
  const source = skinMediaSrc(skinSource(s));
  if (s.type === "video") {
    video.style.display = "block";
    video.src = source;
    video.load();
    if (!document.hidden) {
      const p = video.play();
      if (p && typeof p.catch === "function") p.catch(() => {});
    }
  } else {
    img.style.display = "block";
    img.src = source;
  }
}
function setSkinUploadPending(on) {
  skinUploadPending = !!on;
  const save = $("settings-save");
  if (save) save.disabled = skinUploadPending;
}
function renderSkinPreview(value) {
  const s = normalizeSkin(value);
  const box = $("set-skin-preview"), name = $("set-skin-file-name");
  if (!box || !name) return;
  box.innerHTML = "";
  box.style.setProperty("--skin-fit", skinObjectFit(s.fit));
  if (!s.enabled || !skinSource(s)) {
    box.innerHTML = '<span class="skin-preview-empty">未选择皮肤</span>';
    name.textContent = "支持 JPG、PNG、GIF、WebP、MP4、WebM，单个文件不超过 200 MB。";
    return;
  }
  const media = document.createElement(s.type === "video" ? "video" : "img");
  media.src = skinMediaSrc(skinSource(s));
  media.style.objectFit = skinObjectFit(s.fit);
  media.alt = s.name || "程序皮肤预览";
  if (s.type === "video") {
    media.muted = true; media.autoplay = true; media.loop = true; media.playsInline = true;
    media.addEventListener("canplay", () => { const p = media.play(); if (p) p.catch(() => {}); }, {once: true});
  }
  box.appendChild(media);
  name.textContent = s.name ? (s.name + (s.size ? " · " + (s.size / 1048576).toFixed(1) + " MB" : "")) : "已选择皮肤";
}
function detectSkinFileKind(file) {
  const t = String((file && file.type) || "").toLowerCase();
  if (t.startsWith("image/")) return "image";
  if (t.startsWith("video/")) return "video";
  const ext = String((file && file.name) || "").toLowerCase().split(".").pop() || "";
  if (["jpg", "jpeg", "png", "gif", "webp", "bmp", "apng", "svg", "avif"].includes(ext)) return "image";
  if (["mp4", "webm", "m4v", "mov"].includes(ext)) return "video";
  return "";
}
function skinFileError(message) {
  const st = $("settings-status");
  if (st) st.textContent = message;
  const inp = $("set-skin-file");
  if (inp) inp.value = "";
  setSkinUploadPending(false);
}
function loadSkinFile(file) {
  if (!file) return;
  const kind = detectSkinFileKind(file);
  if (!kind) {
    skinFileError("请选择图片、动图或视频文件");
    return;
  }
  const max = 200 * 1024 * 1024;
  if (file.size > max) {
    skinFileError("皮肤文件不能超过 200 MB");
    return;
  }
  const requestSeq = ++skinUploadSeq;
  setSkinUploadPending(true);
  $("settings-status").textContent = "正在上传皮肤…";
  const queryName = encodeURIComponent(file.name || (kind === "video" ? "skin.mp4" : "skin.png"));
  fetch("/api/skin?name=" + queryName, {
    method: "POST",
    headers: {
      "X-MH-Token": TOKEN,
      "Content-Type": file.type || (kind === "video" ? "video/mp4" : "image/png"),
    },
    body: file,
  }).then(async (r) => {
    const raw = await r.text();
    let j = {};
    try { j = raw ? JSON.parse(raw) : {}; } catch (_) { j = {url: raw.trim()}; }
    if (!r.ok) throw new Error(j.error || "HTTP " + r.status);
    if (requestSeq !== skinUploadSeq) return;
    const item = (j && typeof j.skin === "object") ? j.skin : j;
    const uploadedName = item && (item.name || item.file);
    const url = item && (item.url || item.path || item.src ||
      (uploadedName ? "/skin?name=" + encodeURIComponent(uploadedName) : ""));
    if (!url || typeof url !== "string") throw new Error("服务器未返回皮肤地址");
    const fitVal = $("set-skin-fit") ? $("set-skin-fit").value : DEFAULT_SKIN.fit;
    skinDraft = normalizeSkin({
      enabled: true,
      type: kind,
      url,
      fit: fitVal,
      name: (file.name || item.name || "").slice(0, 160),
      size: Number(item.size) || file.size,
    });
    renderSkinPreview(skinDraft);
    applySkinSettings(skinDraft);
    $("settings-status").textContent = "皮肤已上传，点击保存后生效";
    const inp = $("set-skin-file");
    if (inp) inp.value = "";
    setSkinUploadPending(false);
  }).catch((e) => {
    if (requestSeq === skinUploadSeq) skinFileError("皮肤上传失败：" + (e.message || e));
    else setSkinUploadPending(false);
  });
}
document.addEventListener("visibilitychange", () => {
  const v = $("skin-bg-video");
  if (!v || !v.src || v.style.display === "none") return;
  if (document.hidden) {
    try { v.pause(); } catch (e) {}
  } else {
    const p = v.play();
    if (p && typeof p.catch === "function") p.catch(() => {});
  }
});

function normalizeProxy(v) {
  const o = (v && typeof v === "object") ? v : {};
  const mode = (o.mode === "none" || o.mode === "custom" || o.mode === "system") ? o.mode : "system";
  return {
    mode,
    http: typeof o.http === "string" ? o.http.trim() : "",
    https: typeof o.https === "string" ? o.https.trim() : "",
  };
}
function normalizeProxyUrlInput(raw) {
  const s = String(raw || "").trim();
  if (!s) return "";
  if (!s.includes("://") && !/\s/.test(s)) return "http://" + s;
  return s;
}
function syncMobileProxyFields() {
  const modeEl = $("set-proxy-mode");
  const isCustom = !!(modeEl && modeEl.value === "custom");
  const rowHttp = $("row-proxy-http");
  const rowHttps = $("row-proxy-https");
  const inpHttp = $("set-proxy-http");
  const inpHttps = $("set-proxy-https");
  if (rowHttp) rowHttp.classList.toggle("hidden", !isCustom);
  if (rowHttps) rowHttps.classList.toggle("hidden", !isCustom);
  if (inpHttp) inpHttp.disabled = !isCustom;
  if (inpHttps) inpHttps.disabled = !isCustom;
}
function normalizeGithubAccel(v) {
  const o = (v && typeof v === "object") ? v : {};
  const mode = ["auto", "cn", "direct", "custom"].includes(o.mode) ? o.mode : "auto";
  return {
    mode,
    mirror: typeof o.mirror === "string" ? o.mirror.trim() : "",
  };
}
function syncMobileGithubAccelFields() {
  const modeEl = $("set-gh-accel-mode");
  const isCustom = !!(modeEl && modeEl.value === "custom");
  const row = $("row-gh-accel-mirror");
  const inp = $("set-gh-accel-mirror");
  if (row) row.classList.toggle("hidden", !isCustom);
  if (inp) inp.disabled = !isCustom;
}

const AUDIO_QUALITY_OPTIONS = [
  { key: "standard", short: "标准", label: "标准音质（128k）" },
  { key: "higher", short: "较高", label: "较高音质（192k）" },
  { key: "exhigh", short: "极高", label: "极高音质（320k）" },
  { key: "lossless", short: "无损", label: "无损音质（FLAC）" },
  { key: "hires", short: "Hi-Res", label: "Hi-Res 高解析度" },
];
function normalizeAudioQuality(v) {
  const s = String(v || "").trim().toLowerCase();
  return ["standard", "higher", "exhigh", "lossless", "hires"].includes(s) ? s : "exhigh";
}
function audioQualityMeta(v) {
  const k = normalizeAudioQuality(v);
  return AUDIO_QUALITY_OPTIONS.find((x) => x.key === k) || AUDIO_QUALITY_OPTIONS[2];
}
function syncMobileQualityButton() {
  const btn = $("karaoke-quality");
  if (!btn) return;
  const meta = audioQualityMeta(savedAudioQuality);
  btn.textContent = "音质 · " + meta.short;
}
async function applyMobileAudioQuality(newQuality) {
  const q = normalizeAudioQuality(newQuality);
  const changed = savedAudioQuality !== q;
  savedAudioQuality = q;
  if ($("set-audio-quality")) $("set-audio-quality").value = q;
  syncMobileQualityButton();
  refreshSelects();
  if (!changed) return;
  const meta = audioQualityMeta(q);
  toast("音质已切换为：" + meta.label);
  try {
    await api("/api/appearance", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({appearance: savedAppearance, audioQuality: q}),
    });
  } catch (e) {}
  const cur = state.queue && state.index >= 0 ? state.queue[state.index] : null;
  if (!cur || !["netease", "qq", "migu"].includes(cur.source)) return;
  if (window.WatchRoom?.isMember?.()) return;
  const wasPlaying = !audio.paused;
  const keepTime = Number.isFinite(audio.currentTime) ? audio.currentTime : 0;
  audio.src = proxyUrl(cur);
  audio.load();
  const restore = () => {
    if (keepTime > 1 && Number.isFinite(audio.duration) && keepTime < audio.duration - 1) {
      try { audio.currentTime = keepTime; } catch (e) {}
    }
    if (wasPlaying) audio.play().catch(() => {});
  };
  audio.addEventListener("loadedmetadata", restore, { once: true });
}
function openMobileQualityMenu() {
  const curQ = normalizeAudioQuality(savedAudioQuality);
  const labels = AUDIO_QUALITY_OPTIONS.map((o) => (o.key === curQ ? "✓ " : "") + o.label);
  const actions = AUDIO_QUALITY_OPTIONS.map((o) => () => applyMobileAudioQuality(o.key));
  openMenu("选择音乐音质（不支持将自动降级）", labels, actions);
}
$("karaoke-quality")?.addEventListener("click", openMobileQualityMenu);
syncMobileQualityButton();
function normalizeBiliFeedCols(v) {
  const n = Number(v);
  return (Number.isInteger(n) && n >= 1 && n <= 5) ? n : 2;
}
function applyBiliFeedCols(cols) {
  const c = normalizeBiliFeedCols(cols);
  document.querySelectorAll("#view .bili-cards").forEach((el) => {
    el.classList.remove("cols-1", "cols-2", "cols-3", "cols-4", "cols-5");
    el.classList.add("cols-" + c);
  });
}

function closeMobileSettings() {
  closeSelect();
  skinUploadSeq++;
  setSkinUploadPending(false);
  $("settingspage").classList.add("hidden");
  applyAppearance(savedAppearance);
  applyBiliFeedCols(savedBiliFeedCols);
  applySkinSettings(savedSkin);
  notifyBack();
}

async function readMobileAppearance() {
  const revision = appearanceRevision;
  try {
    const out = await api("/api/appearance");
    if (revision !== appearanceRevision) return;
    const select = $("set-appearance");
    const colsSel = $("set-bili-cols");
    const saved = normalizeAppearance(out.appearance);
    const aq = normalizeAudioQuality(out.audioQuality);
    const anon = !!out.biliAnonymous;
    const cols = normalizeBiliFeedCols(out.biliFeedCols);
    const proxy = normalizeProxy(out.proxy);
    const githubAccel = normalizeGithubAccel(out.githubAccel);
    const skin = normalizeSkin(out.skin);
    const hasPreview = !$("settingspage").classList.contains("hidden") && (
      select.value !== savedAppearance ||
      ($("set-audio-quality") && $("set-audio-quality").value !== savedAudioQuality) ||
      (colsSel && Number(colsSel.value) !== savedBiliFeedCols) ||
      ($("set-proxy-mode") && $("set-proxy-mode").value !== savedProxy.mode) ||
      ($("set-proxy-http") && $("set-proxy-http").value.trim() !== savedProxy.http) ||
      ($("set-proxy-https") && $("set-proxy-https").value.trim() !== savedProxy.https) ||
      ($("set-gh-accel-mode") && $("set-gh-accel-mode").value !== savedGithubAccel.mode) ||
      ($("set-gh-accel-mirror") && $("set-gh-accel-mirror").value.trim() !== savedGithubAccel.mirror) ||
      skinUploadPending ||
      skinDraft.url !== savedSkin.url ||
      skinDraft.enabled !== savedSkin.enabled ||
      skinDraft.fit !== savedSkin.fit
    );
    savedAppearance = saved;
    savedAudioQuality = aq;
    savedBiliAnonymous = anon;
    savedBiliFeedCols = cols;
    savedProxy = proxy;
    savedGithubAccel = githubAccel;
    savedSkin = skin;
    if (!hasPreview) {
      skinDraft = normalizeSkin(skin);
      select.value = saved;
      if ($("set-audio-quality")) $("set-audio-quality").value = aq;
      syncMobileQualityButton();
      if (colsSel) colsSel.value = String(cols);
      if ($("set-bili-anon")) $("set-bili-anon").checked = anon;
      if ($("set-proxy-mode")) $("set-proxy-mode").value = proxy.mode;
      if ($("set-proxy-http")) $("set-proxy-http").value = proxy.http;
      if ($("set-proxy-https")) $("set-proxy-https").value = proxy.https;
      if ($("set-gh-accel-mode")) $("set-gh-accel-mode").value = githubAccel.mode;
      if ($("set-gh-accel-mirror")) $("set-gh-accel-mirror").value = githubAccel.mirror;
      if ($("set-skin-fit")) $("set-skin-fit").value = skinObjectFit(skinDraft.fit);
      syncMobileProxyFields();
      syncMobileGithubAccelFields();
      renderSkinPreview(skinDraft);
      applyAppearance(saved);
      applyBiliFeedCols(cols);
      applySkinSettings(savedSkin);
      refreshSelects();
    }
  } catch (error) {}
}

$("settings-open").onclick = () => {
  $("settingspage").classList.remove("hidden");
  $("set-appearance").value = savedAppearance;
  if ($("set-audio-quality")) $("set-audio-quality").value = savedAudioQuality;
  if ($("set-bili-cols")) $("set-bili-cols").value = String(savedBiliFeedCols);
  if ($("set-bili-anon")) $("set-bili-anon").checked = savedBiliAnonymous;
  if ($("set-proxy-mode")) $("set-proxy-mode").value = savedProxy.mode;
  if ($("set-proxy-http")) $("set-proxy-http").value = savedProxy.http;
  if ($("set-proxy-https")) $("set-proxy-https").value = savedProxy.https;
  if ($("set-gh-accel-mode")) $("set-gh-accel-mode").value = savedGithubAccel.mode;
  if ($("set-gh-accel-mirror")) $("set-gh-accel-mirror").value = savedGithubAccel.mirror;
  skinDraft = normalizeSkin(savedSkin);
  if ($("set-skin-fit")) $("set-skin-fit").value = skinObjectFit(skinDraft.fit);
  if ($("set-skin-file")) $("set-skin-file").value = "";
  syncMobileProxyFields();
  syncMobileGithubAccelFields();
  renderSkinPreview(skinDraft);
  $("settings-status").textContent = "";
  refreshSelects();
  notifyBack();
};
$("settings-close").onclick = closeMobileSettings;
$("set-appearance").onchange = (event) => applyAppearance(event.target.value);
$("set-bili-cols")?.addEventListener("change", (event) => applyBiliFeedCols(event.target.value));
$("set-proxy-mode")?.addEventListener("change", () => {
  syncMobileProxyFields();
  $("settings-status").textContent = "";
});
$("set-gh-accel-mode")?.addEventListener("change", () => {
  syncMobileGithubAccelFields();
  $("settings-status").textContent = "";
});
$("set-skin-fit")?.addEventListener("change", (event) => {
  skinDraft = normalizeSkin(Object.assign({}, skinDraft, {fit: skinObjectFit(event.target.value)}));
  renderSkinPreview(skinDraft);
  applySkinSettings(skinDraft);
});
$("set-skin-file")?.addEventListener("change", (event) => {
  const file = event.target.files && event.target.files[0];
  if (file) loadSkinFile(file);
});
$("set-skin-clear")?.addEventListener("click", () => {
  skinUploadSeq++;
  setSkinUploadPending(false);
  const fitVal = $("set-skin-fit") ? skinObjectFit($("set-skin-fit").value) : DEFAULT_SKIN.fit;
  skinDraft = Object.assign({}, DEFAULT_SKIN, {fit: fitVal});
  if ($("set-skin-file")) $("set-skin-file").value = "";
  renderSkinPreview(skinDraft);
  applySkinSettings(skinDraft);
  $("settings-status").textContent = "已清除皮肤，点击保存后生效";
});
$("settings-save").onclick = async () => {
  if (skinUploadPending) return;
  const button = $("settings-save");
  const status = $("settings-status");
  const appearance = normalizeAppearance($("set-appearance").value);
  const audioQuality = normalizeAudioQuality($("set-audio-quality") ? $("set-audio-quality").value : savedAudioQuality);
  const biliAnonymous = !!($("set-bili-anon") && $("set-bili-anon").checked);
  const biliFeedCols = normalizeBiliFeedCols($("set-bili-cols") ? $("set-bili-cols").value : savedBiliFeedCols);
  const proxyMode = $("set-proxy-mode") ? $("set-proxy-mode").value : savedProxy.mode;
  const proxyHttp = $("set-proxy-http") ? normalizeProxyUrlInput($("set-proxy-http").value) : savedProxy.http;
  const proxyHttps = $("set-proxy-https") ? normalizeProxyUrlInput($("set-proxy-https").value) : savedProxy.https;
  if ($("set-proxy-http") && proxyHttp !== $("set-proxy-http").value.trim()) $("set-proxy-http").value = proxyHttp;
  if ($("set-proxy-https") && proxyHttps !== $("set-proxy-https").value.trim()) $("set-proxy-https").value = proxyHttps;
  if (proxyMode === "custom" && !proxyHttp) {
    status.textContent = "保存失败：自定义代理须填写 HTTP 代理地址";
    $("set-proxy-http")?.focus();
    return;
  }
  const proxy = {mode: proxyMode, http: proxyHttp, https: proxyHttps};
  const ghMode = $("set-gh-accel-mode") ? $("set-gh-accel-mode").value : savedGithubAccel.mode;
  const ghMirrorRaw = $("set-gh-accel-mirror") ? $("set-gh-accel-mirror").value.trim() : savedGithubAccel.mirror;
  const ghMirror = ghMirrorRaw ? (ghMirrorRaw.includes("://") ? ghMirrorRaw : ("https://" + ghMirrorRaw)) : "";
  if ($("set-gh-accel-mirror") && ghMirror && ghMirror !== ghMirrorRaw) $("set-gh-accel-mirror").value = ghMirror;
  if (ghMode === "custom" && !ghMirror) {
    status.textContent = "保存失败：自定义 GitHub 加速须填写加速地址";
    $("set-gh-accel-mirror")?.focus();
    return;
  }
  const githubAccel = {mode: ghMode, mirror: ghMirror};
  const fitVal = $("set-skin-fit") ? skinObjectFit($("set-skin-fit").value) : skinObjectFit(skinDraft.fit);
  const skin = skinForSave(Object.assign({}, normalizeSkin(skinDraft), {fit: fitVal}));
  appearanceRevision++;
  button.disabled = true;
  status.textContent = "正在保存…";
  try {
    const out = await api("/api/appearance", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({appearance, audioQuality, biliAnonymous, biliFeedCols, proxy, githubAccel, skin})});
    if (!out.ok) throw new Error(out.error || "设置未保存");
    savedAppearance = appearance;
    savedAudioQuality = normalizeAudioQuality(out.audioQuality || audioQuality);
    syncMobileQualityButton();
    savedBiliAnonymous = !!out.biliAnonymous;
    savedBiliFeedCols = normalizeBiliFeedCols(out.biliFeedCols);
    savedProxy = normalizeProxy(out.proxy || proxy);
    savedGithubAccel = normalizeGithubAccel(out.githubAccel || githubAccel);
    savedSkin = normalizeSkin(out.skin || skin);
    skinDraft = normalizeSkin(savedSkin);
    applyBiliFeedCols(savedBiliFeedCols);
    applySkinSettings(savedSkin);
    closeMobileSettings();
    toast("设置已保存");
  } catch (error) {
    status.textContent = "保存失败：" + error.message;
  } finally {
    button.disabled = false;
  }
};

/* ---------------- 媒体地址 ---------------- */
function proxyUrl(s) {
  const shared = window.WatchRoom?.mediaUrl(s, "audio");
  if (shared) return shared;
  if (s.source === "local") return withTok("/file?name=" + encodeURIComponent(s.file || s.id || ""));
  const qParam = ["netease", "qq", "migu"].includes(s.source)
    ? ("&quality=" + encodeURIComponent(normalizeAudioQuality(savedAudioQuality)))
    : "";
  return withTok("/proxy?source=" + encodeURIComponent(s.source) +
    "&id=" + encodeURIComponent(s.id) +
    "&extra=" + encodeURIComponent(JSON.stringify(s.extra || {})) + qParam);
}
// 可代理的图片源(与 server.IMG_HOSTS 白名单一致)
const IMG_PROXY_HOST = /(^|\.)(music\.126\.net|gtimg\.cn|y\.qq\.com|qpic\.cn|migu\.cn|miguvideo\.com|hdslb\.com|biliimg\.com|bilibili\.com|bytecdn\.cn|byteimg\.com|douyincdn\.com|douyinpic\.com|douyinstatic\.com|ixigua\.com|pstatp\.com|snssdk\.com|iesdouyin\.com|douyucdn\.cn|douyu\.com)$/i;
function coverUrl(url) {
  if (url && typeof url === "object") url = url.cover || url.pic || "";
  let c = String(url || "").trim();
  if (!c) return "";
  if (c.startsWith("data:") || c.startsWith("blob:")) return c;
  if (c.startsWith("//")) c = "https:" + c;
  if (!/^https?:\/\//i.test(c)) return c;
  // 统一走本地图片代理: 绕开安卓明文限制/防盗链/证书问题, 由后端补 UA+Referer 拉取
  try {
    if (IMG_PROXY_HOST.test(new URL(c).hostname)) {
      return withTok("/imgproxy?url=" + encodeURIComponent(c));
    }
  } catch (e) {}
  return c.replace(/^http:\/\//i, "https://");
}

/* ---------------- 列表渲染 ---------------- */
function vipTag(s) {
  return s && s.extra && s.extra.vip ? '<span class="vip-tag">VIP</span>' : "";
}
function rowHtml(s, i) {
  const cov = coverUrl(s.cover);
  return '<div class="row" data-i="' + i + '">' +
    '<div class="idx">' + (i + 1) + "</div>" +
    '<div class="cov"' + (cov ? ' style="background-image:url(\'' + esc(cov) + '\')"' : "") + ">" +
    (cov ? "" : "♪") + "</div>" +
    '<div class="info"><div class="t">' + esc(s.title || "未命名") + vipTag(s) + "</div>" +
    '<div class="s">' + esc((s.artist || "未知") + " · " + (SRC_NAME[s.source] || s.source || "")) + "</div></div>" +
    '<div class="dur">' + (s.duration ? fmt(s.duration) : "") + "</div></div>";
}
/* ---------------- 列表去重 ---------------- */
// 上游接口同一页可能返回同一条(推荐/歌单/搜索合并), 按歌曲身份保序去重,
// 否则界面会出现两条一模一样的歌曲, 播放时还会被当成两首写进队列。
function uniqueSongs(list) {
  if (!Array.isArray(list) || list.length < 2) return list || [];
  const seen = new Set();
  const out = [];
  list.forEach((s) => {
    const k = songKey(s);
    if (!k || seen.has(k)) return;
    seen.add(k);
    out.push(s);
  });
  return out;
}

function fmtCardCount(n) {
  const v = Number(n);
  if (!Number.isFinite(v) || v < 0) return "";
  if (v >= 100000000) return (v / 100000000).toFixed(1).replace(/\.0$/, "") + "亿";
  if (v >= 10000) return (v / 10000).toFixed(1).replace(/\.0$/, "") + "万";
  return String(Math.round(v));
}
function fmtCardDate(pubdate) {
  const ts = Number(pubdate);
  if (!Number.isFinite(ts) || ts <= 0) return "";
  const nowSec = Math.floor(Date.now() / 1000);
  const diff = nowSec - ts;
  if (diff >= 0 && diff < 3600) return Math.max(1, Math.floor(diff / 60)) + "分钟前";
  if (diff >= 0 && diff < 86400) return Math.floor(diff / 3600) + "小时前";
  if (diff >= 0 && diff < 86400 * 7) return Math.floor(diff / 86400) + "天前";
  const d = new Date(ts * 1000);
  const nowY = new Date().getFullYear();
  return d.getFullYear() === nowY
    ? (d.getMonth() + 1) + "月" + d.getDate() + "日"
    : d.getFullYear() + "-" + (d.getMonth() + 1) + "-" + d.getDate();
}
const BC_IC_PLAY = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2.5" y="4.5" width="19" height="15" rx="3"/><path d="M10 9.2l5 2.8-5 2.8V9.2z" fill="currentColor" stroke="none"/></svg>';
const BC_IC_DM = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2.5" y="4.5" width="19" height="15" rx="3"/><path d="M6.5 9.5h4M13.5 9.5h4M6.5 14h2.5M11.5 14h6"/></svg>';
const BC_IC_LIKE = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M7 22V10.5l4.4-7.9c.7-1.1 2.2-.8 2.5.4.2.8.1 1.7-.2 2.5L13 8h6.2c1.4 0 2.4 1.3 2.1 2.7l-1.5 7.6c-.2 1.2-1.3 2.1-2.5 2.1H7Z"/><rect x="2.5" y="10" width="3.5" height="11.5" rx="1.2"/></svg>';
const BC_IC_MORE = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="12" cy="5.5" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="12" cy="18.5" r="1.8"/></svg>';

function biliCardHtml(s, i) {
  const ex = s.extra || {};
  const cov = coverUrl(s.cover);
  const face = ex.up_face ? coverUrl(ex.up_face) : "";
  const author = (s.artist || "哔哩哔哩 UP主").trim();
  const initial = author.slice(0, 1).toUpperCase();
  const viewStr = ex.view != null ? fmtCardCount(ex.view) : "";
  const dmStr = ex.danmaku != null ? fmtCardCount(ex.danmaku) : "";
  const likeStr = ex.like != null && Number(ex.like) > 0 ? fmtCardCount(ex.like) : "";
  const dateStr = fmtCardDate(ex.pubdate);
  const durStr = s.duration ? fmt(s.duration) : "";
  const statsHtml =
    (viewStr ? '<span class="bc-stat bc-stat-play">' + BC_IC_PLAY + "<span>" + esc(viewStr) + "</span></span>" : "") +
    (dmStr ? '<span class="bc-stat bc-stat-dm">' + BC_IC_DM + "<span>" + esc(dmStr) + "</span></span>" : "");
  const avatarHtml = face
    ? '<img class="bc-avatar-img" loading="lazy" src="' + esc(face) + '" alt="" onerror="this.remove()">'
    : "";
  return '<div class="row bili-card" data-i="' + i + '">' +
    '<div class="bc-cover">' +
    (cov ? '<img class="bc-img" loading="lazy" src="' + esc(cov) + '" alt="" onerror="this.style.visibility=\'hidden\'">' : '<div class="bc-img-empty">▶</div>') +
    '<div class="bc-overlay">' +
    '<div class="bc-stats">' + statsHtml + "</div>" +
    (durStr ? '<span class="bc-dur">' + esc(durStr) + "</span>" : "") +
    "</div></div>" +
    '<div class="bc-body">' +
    '<button class="bc-avatar" type="button" data-card-up="' + i + '" aria-label="查看 UP 主主页">' +
    '<span class="bc-avatar-fb">' + esc(initial) + "</span>" + avatarHtml + "</button>" +
    '<div class="bc-meta">' +
    '<div class="bc-title">' + esc(s.title || "未命名") + vipTag(s) + "</div>" +
    '<div class="bc-sub">' +
    '<span class="bc-up-tag">UP</span>' +
    '<span class="bc-up-name" data-card-up="' + i + '">' + esc(author) + "</span>" +
    (dateStr ? '<span class="bc-date"> · ' + esc(dateStr) + "</span>" : "") +
    "</div></div>" +
    '<div class="bc-right">' +
    (likeStr ? '<span class="bc-like">' + BC_IC_LIKE + "<span>" + esc(likeStr) + "</span></span>" : "") +
    '<button class="bc-more" type="button" data-card-more="' + i + '" aria-label="更多操作">' + BC_IC_MORE + "</button>" +
    "</div></div></div>";
}

function renderList(songs, title, opts) {
  songs = uniqueSongs(songs);
  state.viewSongs = songs || [];
  if (!songs || !songs.length) {
    $("view").innerHTML = '<div class="loading">没有内容</div>';
    return;
  }
  const count = opts && opts.noCount ? "" : "<span>" + songs.length + " 首</span>";
  const foot = opts && opts.canLoadMore
    ? '<div class="loading list-foot" id="list-foot">上滑加载更多</div>'
    : "";
  const isCards = !!(opts && opts.cardFeed);
  const listCls = isCards ? ("list bili-cards cols-" + savedBiliFeedCols) : "list";
  const itemsHtml = isCards ? songs.map(biliCardHtml).join("") : songs.map(rowHtml).join("");
  $("view").innerHTML = '<section class="section' + (isCards ? " section-bili-cards" : "") + '"><div class="sec-head"><h3>' +
    esc(title || "播放列表") + "</h3>" + count + "</div>" +
    '<div class="' + listCls + '">' + itemsHtml + "</div>" + foot + "</section>";
  markRows();
}

function setListFoot(text) {
  const f = $("list-foot");
  if (f) f.textContent = text;
}

/* ---------------- 首页 ---------------- */
async function loadHome(nocache) {
  const src = state.source;
  state.tab = "home";
  renderTabs();
  if (src === "bilibili") {
    return loadRecommend({ mode: "feed" }, "个性推荐", !!nocache);
  }
  if (src === "douyin") {
    return loadDouyinFeedView(!!nocache);
  }
  if (src === "douyu") {
    return loadDouyuLiveView();
  }
  const view = state.view = { type: "home", src: src };
  notifyBack();
  $("view").innerHTML = '<div class="loading">加载中…</div>';
  try {
    const homeReq = api("/api/home?source=" + encodeURIComponent(src) + "&limit=30" +
      (nocache ? "&nocache=1" : ""));
    // 网易云/QQ/咪咕 默认展示每日推荐(歌单外的歌曲列表)
    const dailyReq = (src === "netease" || src === "qq" || src === "migu") ? fetchDaily(src) : Promise.resolve([]);
    const [j, daily] = await Promise.all([homeReq, dailyReq]);
    if (state.view !== view) return;
    if (Array.isArray(j.songs) && j.songs.length) {
      renderList(j.songs, (SRC_NAME[src] || src) + " · 推荐");
      return;
    }
    const sections = [];
    if (daily.length) sections.push(["每日推荐", daily, "daily"]);
    if (j.playlists && j.playlists.length) sections.push(["推荐歌单", j.playlists, "cards", true]);
    if (j.charts && j.charts.length) sections.push(["排行榜", j.charts]);
    if (sections.length) { renderHome(sections); return; }
    if (src === "bilibili") await loadRecommend({ mode: "feed" }, "个性推荐");
    else await loadRecommend({}, "推荐");
  } catch (e) {
    $("view").innerHTML = '<div class="loading">加载失败：' + esc(e) + "</div>";
  }
}

async function fetchDaily(src) {
  try {
    const mode = src === "netease" ? "&mode=daily" : "";
    const j = await api("/api/recommend?source=" + encodeURIComponent(src) + mode + "&limit=50");
    return (j.songs || []).slice(0, 50);
  } catch (e) {
    return [];
  }
}

function renderHome(sections) {
  state.homeCards = sections;
  $("view").innerHTML = sections.map((sec, si) => {
    const title = sec[0], cards = sec[1] || [], kind = sec[2] || "cards", refresh = !!sec[3];
    if (kind === "daily") {
      // 每日推荐: 一张卡片入口, 点击进入歌曲列表
      const first = cards[0] || {};
      const cov = coverUrl(first.cover);
      return '<section class="section"><div class="sec-head"><h3>' + esc(title) + "</h3></div>" +
        '<button class="daily-card" type="button" data-daily="1"' +
        (cov ? ' style="background-image:url(\'' + esc(cov) + '\')"' : "") + ">" +
        '<span class="dmask"></span><span class="dmeta"><span class="dtitle">每日推荐</span>' +
        '<span class="dsub">根据你的口味生成 · ' + cards.length + " 首</span></span></button></section>";
    }
    const right = refresh
      ? '<div class="sec-right"><span>' + cards.length + '</span>' +
        '<button class="sec-refresh" type="button" data-refresh="1">↻ 刷新</button></div>'
      : "<span>" + cards.length + "</span>";
    return '<section class="section"><div class="sec-head"><h3>' + esc(title) +
      "</h3>" + right + '</div><div class="grid">' +
      cards.map((c, ci) => {
        const cov = coverUrl(c.cover);
        return '<div class="card" data-si="' + si + '" data-ci="' + ci + '">' +
          '<div class="cov"' + (cov ? ' style="background-image:url(\'' + esc(cov) + '\')"' : "") + ">" +
          (cov ? "" : "♪") + "</div>" +
          '<div class="cap">' + esc(c.title || "未命名") + "</div></div>";
      }).join("") + "</div></section>";
  }).join("");
}

function openDaily() {
  if (state.source === "netease") loadRecommend({ mode: "daily" }, "每日推荐");
  else loadRecommend({}, "每日推荐");
}

async function openCard(c) {
  const src = c.src || state.source;
  try {
    if (c.action === "playlist" && c.ref) {
      if (src === "douyin") {
        if (c.keyword) return doSearch(c.keyword);
        return loadRecommend({ mode: "hot" }, c.title || "推荐");
      }
      if (src === "qq" && c.topid) return loadRecommend({ topid: c.topid }, c.title || "排行榜");
      return loadPlaylistOf(src, c.ref, c.title);
    }
    if (c.topid) {
      return loadRecommend({ topid: c.topid, mode: src === "netease" ? "toplist" : "" }, c.title || "排行榜");
    }
    if (c.ref) return loadPlaylistOf(src, c.ref, c.title);
    if (c.keyword) return doSearch(c.keyword);
  } catch (e) {
    toast("打开失败：" + e);
  }
}

async function loadPlaylistOf(src, ref, title) {
  const view = state.view = { type: "playlist", src: src, ref: ref };
  notifyBack();
  $("view").innerHTML = '<div class="loading">加载中…</div>';
  const j = await api("/api/playlist?source=" + encodeURIComponent(src) +
    "&ref=" + encodeURIComponent(ref));
  if (state.view !== view) return;
  renderList(j.songs || [], title || j.title || "歌单");
}

const BILI_FEED_CACHE_TTL = 15 * 60 * 1000;  // 个性推荐、短视频暂存 15 分钟
const BILI_LIST_MAX = 200;  // B站推荐/热门/短视频列表与播放列表最多保留 200 条
const mobBiliCache = {};  // mode("feed"|"short") -> { songs, pn, ended, at, scrollTop }

function trimMobileBiliQueue(max) {
  const limit = max || BILI_LIST_MAX;
  while (state.queue.length > limit) {
    const rmIdx = (state.index === 0 && state.queue.length > 1) ? 1 : 0;
    state.queue.splice(rmIdx, 1);
    if (state.index > rmIdx) state.index--;
  }
}

function trimMobileBiliView(listEl, max) {
  const limit = max || BILI_LIST_MAX;
  if (state.viewSongs.length <= limit) return;
  const cur = state.index >= 0 ? state.queue[state.index] : null;
  const playingKey = cur ? songKey(cur) : "";
  let removed = 0;
  let removedH = 0;
  while (state.viewSongs.length > limit) {
    const rmIdx = (playingKey && songKey(state.viewSongs[0]) === playingKey && state.viewSongs.length > 1) ? 1 : 0;
    state.viewSongs.splice(rmIdx, 1);
    if (listEl && listEl.children[rmIdx]) {
      removedH += listEl.children[rmIdx].offsetHeight || 0;
      listEl.children[rmIdx].remove();
    }
    removed++;
  }
  if (removed && listEl) {
    const rows = listEl.children;
    for (let i = 0; i < rows.length; i++) {
      rows[i].dataset.i = String(i);
      const idxEl = rows[i].querySelector(".idx");
      if (idxEl) idxEl.textContent = String(i + 1);
      rows[i].querySelectorAll("[data-card-more]").forEach((el) => { el.dataset.cardMore = String(i); });
      rows[i].querySelectorAll("[data-card-up]").forEach((el) => { el.dataset.cardUp = String(i); });
    }
    if (removedH > 0) window.scrollBy(0, -removedH);
  }
}

function isMobCachedBiliMode(mode) {
  return mode === "feed" || mode === "short";
}
function saveMobBiliScroll() {
  const v = state.view;
  if (v && v.type === "recommend" && v.src === "bilibili" && isMobCachedBiliMode(v.mode)) {
    const c = mobBiliCache[v.mode];
    if (c) c.scrollTop = pageScrollTop();
  }
}

async function loadRecommend(opts, title, forceRefresh) {
  saveMobBiliScroll();
  const src = state.source;
  const mode = (opts && opts.mode) || "";
  const view = state.view = Object.assign(
    { type: "recommend", src: src, pn: 1, loading: false, ended: false }, opts || {});
  notifyBack();
  const useCardFeed = src === "bilibili" && ["feed", "hot", "short"].includes(mode || "feed");
  const cached = (!forceRefresh && src === "bilibili" && isMobCachedBiliMode(mode)) ? mobBiliCache[mode] : null;
  if (cached && cached.songs.length && (Date.now() - cached.at) < BILI_FEED_CACHE_TTL) {
    view.pn = cached.pn || 1;
    view.ended = !!cached.ended;
    renderList(cached.songs.slice(), title || "推荐", {
      noCount: true,
      canLoadMore: !view.ended,
      cardFeed: useCardFeed,
    });
    window.scrollTo(0, cached.scrollTop || 0);
    return;
  }
  $("view").innerHTML = '<div class="loading">加载中…</div>';
  // 网易云/QQ 接口支持大分页, 直接全量拉取; B站按页取, 触底在下方追加
  const limit = (src === "netease" || src === "qq") ? 300 : (src === "bilibili" ? 20 : 60);
  const params = Object.assign({ source: src, limit: limit, pn: 1 }, opts || {});
  const q = new URLSearchParams(params);
  const j = await api("/api/recommend?" + q.toString());
  if (state.view !== view) return;
  const songs = j.songs || [];
  if (j.no_more) view.ended = true;
  if (src === "bilibili" && isMobCachedBiliMode(mode) && songs.length) {
    mobBiliCache[mode] = {
      songs: songs.slice(), pn: 1, ended: !!view.ended, at: Date.now(), scrollTop: 0,
    };
  }
  // B站推荐/热门/短视频不显示条数统计, 支持触底在下方继续追加
  renderList(songs, title || "推荐", {
    noCount: src === "bilibili",
    canLoadMore: src === "bilibili" && !view.ended,
    cardFeed: useCardFeed,
  });
}

function canLoadMoreView() {
  const v = state.view;
  if (!v || v.loading || v.ended) return false;
  if (v.type === "live" && (v.src === "bilibili" || v.src === "douyu")) return !!document.querySelector("#view .blive-grid");
  if (v.src !== "bilibili") return false;
  if (v.type === "recommend" || v.type === "history") return !!document.querySelector("#view .list");
  if (v.type === "bangumi") return !!document.querySelector("#view .bangumi-grid");
  return false;
}

// B站推荐/热门/短视频: 触底加载下一页并直接在下方追加, 不重写列表也不跳回顶部
async function loadMoreRecommend() {
  const v = state.view;
  if (!v || v.type !== "recommend" || v.src !== "bilibili" || v.loading || v.ended) return;
  v.loading = true;
  setListFoot("正在加载更多…");
  const nextPn = (v.pn || 1) + 1;
  const q = new URLSearchParams({ source: v.src, limit: 20, pn: nextPn });
  if (v.mode) q.set("mode", v.mode);
  let j;
  try { j = await api("/api/recommend?" + q.toString()); } catch (e) {
    v.loading = false;
    setListFoot("加载失败，点击重试");
    return;
  }
  if (state.view !== v) return;
  v.loading = false;
  const seen = new Set(state.viewSongs.map(songKey));
  const fresh = (j.songs || []).filter((s) => !seen.has(songKey(s)));
  if (fresh.length) {
    v.pn = nextPn;
    const list = document.querySelector("#view .list");
    if (list) {
      const baseIdx = state.viewSongs.length;
      const useCards = list.classList.contains("bili-cards");
      state.viewSongs.push(...fresh);
      list.insertAdjacentHTML("beforeend", fresh.map((s, idx) => (useCards ? biliCardHtml : rowHtml)(s, baseIdx + idx)).join(""));
      trimMobileBiliView(list, BILI_LIST_MAX);
      markRows();
    }
    if (isMobCachedBiliMode(v.mode)) {
      const prev = mobBiliCache[v.mode];
      mobBiliCache[v.mode] = {
        songs: state.viewSongs.slice(), pn: v.pn, ended: !!v.ended,
        at: prev ? prev.at : Date.now(), scrollTop: pageScrollTop(),
      };
    }
    if (mobBiliFeedCtx && mobBiliFeedCtx.mode === (v.mode || "feed") && mbCurrentBiliSong()) {
      mobBiliFeedCtx.pn = Math.max(mobBiliFeedCtx.pn || 1, nextPn);
      const qSeen = new Set(state.queue.map(songKey));
      for (const s of fresh) {
        if (!qSeen.has(songKey(s))) state.queue.push(s);
      }
      trimMobileBiliQueue(BILI_LIST_MAX);
      markRows();
      savePlayerState();
    }
  }
  if (!(j.songs || []).length || j.no_more) {
    v.ended = true;
    setListFoot("没有更多了");
  } else {
    setListFoot("上滑加载更多");
  }
}

// B站历史记录: 游标分页在下方追加后续历史, 保持当前滚动位置不跳回顶部
async function loadMoreHistory() {
  const v = state.view;
  if (!v || v.type !== "history" || v.src !== "bilibili" || v.loading || v.ended) return;
  const cur = v.cursor || {};
  if (!cur.max || !cur.view_at) {
    v.ended = true;
    setListFoot("没有更多历史记录");
    return;
  }
  v.loading = true;
  setListFoot("正在加载更多历史…");
  const q = new URLSearchParams({
    limit: "30",
    max: String(cur.max),
    view_at: String(cur.view_at),
    business: cur.business || "",
  });
  let j;
  try { j = await api("/api/bili/history?" + q.toString()); } catch (e) {
    v.loading = false;
    setListFoot("加载失败，点击重试");
    return;
  }
  if (state.view !== v) return;
  v.loading = false;
  if (j.cursor) v.cursor = j.cursor;
  const seen = new Set(state.viewSongs.map(songKey));
  const fresh = (j.songs || []).filter((s) => !seen.has(songKey(s)));
  if (fresh.length) {
    const list = document.querySelector("#view .list");
    if (list) {
      const baseIdx = state.viewSongs.length;
      state.viewSongs.push(...fresh);
      list.insertAdjacentHTML("beforeend", fresh.map((s, idx) => biliHistRowHtml(s, baseIdx + idx)).join(""));
      markRows();
    }
  }
  if (!fresh.length || !j.has_more) {
    v.ended = true;
    setListFoot("没有更多历史记录");
  } else {
    setListFoot("上滑加载更多");
  }
}

const BANGUMI_PROG_KEY = "mh_bangumi_prog_v1";
const bangumiSeasonCache = new Map(); // season_id(str) -> { season, songs }
let activeBangumi = null;             // { season, songs }
let bangumiLoadSeq = 0;
let bangumiOpening = false;

function isBangumiSong(s) {
  return !!(s && s.source === "bilibili" && s.extra && (s.extra.ep_id || s.extra.season_id || s.extra.is_bangumi));
}
function loadBangumiProgressMap() {
  try {
    const raw = localStorage.getItem(BANGUMI_PROG_KEY);
    const obj = raw ? JSON.parse(raw) : {};
    return (obj && typeof obj === "object") ? obj : {};
  } catch (e) {
    return {};
  }
}
function getBangumiProgress(seasonId) {
  const sid = String(seasonId || "").trim();
  if (!sid) return null;
  const map = loadBangumiProgressMap();
  return map[sid] || null;
}
function saveBangumiProgress(song, seasonIdOverride) {
  if (!isBangumiSong(song)) return;
  const sid = String(seasonIdOverride || song.extra?.season_id || activeBangumi?.season?.season_id || "").trim();
  if (!sid) return;
  const map = loadBangumiProgressMap();
  map[sid] = {
    ep_id: Number(song.extra?.ep_id || 0),
    bvid: String(song.id || ""),
    title: String(song.extra?.ep_label || song.title || ""),
    at: Date.now(),
  };
  const keys = Object.keys(map);
  if (keys.length > 120) {
    keys.sort((a, b) => (map[a]?.at || 0) - (map[b]?.at || 0));
    for (const k of keys.slice(0, keys.length - 120)) delete map[k];
  }
  try { localStorage.setItem(BANGUMI_PROG_KEY, JSON.stringify(map)); } catch (e) {}
}
async function playBangumiSeason(season, opts) {
  const sid = season && (season.id || season.season_id);
  if (!sid || bangumiOpening) return;
  bangumiOpening = true;
  toast("正在加载番剧…", 1200);
  try {
    const j = await api("/api/bili/bangumi/episodes?season=" + encodeURIComponent(sid));
    if (j.error) throw new Error(j.error);
    const episodes = j.songs || [];
    if (!episodes.length) {
      toast("暂无可播放剧集");
      return;
    }
    const seasonInfo = j.season || { season_id: Number(sid), title: j.title || season.title || "番剧", cover: season.cover || "" };
    const pack = { season: seasonInfo, songs: episodes };
    bangumiSeasonCache.set(String(seasonInfo.season_id || sid), pack);
    activeBangumi = pack;
    const saved = getBangumiProgress(seasonInfo.season_id || sid);
    let idx = -1;
    if (saved) {
      if (saved.ep_id) idx = episodes.findIndex((e) => Number(e.extra?.ep_id) === Number(saved.ep_id));
      if (idx < 0 && saved.bvid) idx = episodes.findIndex((e) => String(e.id) === String(saved.bvid));
    }
    if (idx < 0 && seasonInfo.last_ep_id) {
      idx = episodes.findIndex((e) => Number(e.extra?.ep_id) === Number(seasonInfo.last_ep_id));
    }
    if (idx < 0) idx = 0;
    if (opts && typeof opts.onOpened === "function") opts.onOpened();
    playFrom(episodes, idx);
    if (idx > 0) {
      const epName = episodes[idx].extra?.ep_label || episodes[idx].title || ("第" + (idx + 1) + "话");
      toast("继续播放：" + epName, 1600);
    }
  } catch (e) {
    toast(e.message || "加载番剧失败");
  } finally {
    bangumiOpening = false;
  }
}

function androidBangumiCardEl(season) {
  const card = document.createElement("button");
  card.type = "button";
  card.className = "bangumi-button bangumi-card";
  if (season.cover) {
    const img = document.createElement("img");
    img.alt = "";
    img.loading = "lazy";
    img.src = coverUrl(season.cover);
    card.append(img);
  }
  const t = document.createElement("strong");
  t.className = "bangumi-title";
  t.textContent = season.title || "番剧";
  const p = document.createElement("small");
  p.className = "bangumi-progress";
  p.textContent = season.progress || "";
  card.append(t, p);
  card.onclick = () => playBangumiSeason(season);
  return card;
}

async function openAndroidBangumiEpisodes(season) {
  const view = state.view = { type: "bangumi_ep", src: "bilibili", seasonId: season.id };
  notifyBack();
  $("view").innerHTML = '<div class="loading">剧集加载中…</div>';
  try {
    const j = await api("/api/bili/bangumi/episodes?season=" + encodeURIComponent(season.id));
    if (state.view !== view) return;
    if (j.error) throw new Error(j.error);
    const episodes = j.songs || [];
    const sec = document.createElement("section");
    sec.className = "section";
    const header = document.createElement("div");
    header.className = "bangumi-toolbar";
    const back = document.createElement("button");
    back.type = "button";
    back.className = "bangumi-button";
    back.textContent = "← 返回番剧";
    back.onclick = () => loadBiliBangumiView();
    const title = document.createElement("strong");
    title.className = "bangumi-title";
    title.textContent = j.title || season.title || "番剧";
    header.append(back, title);
    const grid = document.createElement("div");
    grid.className = "bangumi-grid";
    episodes.forEach((ep, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "bangumi-button";
      btn.textContent = ep.title;
      btn.onclick = () => playFrom(episodes, idx);
      grid.append(btn);
    });
    if (!episodes.length) {
      const emp = document.createElement("div");
      emp.className = "loading";
      emp.textContent = "暂无可播放剧集";
      grid.append(emp);
    }
    sec.append(header, grid);
    $("view").replaceChildren(sec);
  } catch (e) {
    if (state.view !== view) return;
    $("view").innerHTML = '<div class="loading">' + esc(e.message || "加载剧集失败") + "</div>";
  }
}

async function loadBiliBangumiView() {
  const view = state.view = { type: "bangumi", src: "bilibili", pn: 1, loading: false, ended: false, seasons: [] };
  notifyBack();
  $("view").innerHTML = '<div class="loading">番剧加载中…</div>';
  try {
    const j = await api("/api/bili/bangumi/list?page=1&pagesize=20");
    if (state.view !== view) return;
    const seasons = j.seasons || [];
    if (!seasons.length) {
      $("view").innerHTML = '<div class="loading">' + esc(j.error || "暂无番剧内容") + "</div>";
      return;
    }
    view.seasons = seasons.slice();
    view.ended = j.has_more === false;
    const sec = document.createElement("section");
    sec.className = "section";
    const head = document.createElement("div");
    head.className = "sec-head";
    head.innerHTML = "<h3>番剧</h3>";
    const grid = document.createElement("div");
    grid.className = "bangumi-grid";
    seasons.forEach((s) => grid.appendChild(androidBangumiCardEl(s)));
    sec.append(head, grid);
    if (!view.ended) {
      const foot = document.createElement("div");
      foot.className = "loading list-foot";
      foot.id = "list-foot";
      foot.textContent = "上滑加载更多";
      sec.append(foot);
    }
    $("view").replaceChildren(sec);
  } catch (e) {
    if (state.view !== view) return;
    $("view").innerHTML = '<div class="loading">加载失败：' + esc(e) + "</div>";
  }
}

async function loadMoreBiliBangumi() {
  const v = state.view;
  if (!v || v.type !== "bangumi" || v.loading || v.ended) return;
  v.loading = true;
  setListFoot("正在加载更多番剧…");
  const nextPn = (v.pn || 1) + 1;
  let j;
  try { j = await api("/api/bili/bangumi/list?page=" + nextPn + "&pagesize=20"); } catch (e) {
    v.loading = false;
    setListFoot("加载失败，点击重试");
    return;
  }
  if (state.view !== v) return;
  v.loading = false;
  const seen = new Set((v.seasons || []).map((x) => String(x.id)));
  const fresh = (j.seasons || []).filter((x) => !seen.has(String(x.id)));
  if (fresh.length) {
    v.pn = nextPn;
    const grid = document.querySelector("#view .bangumi-grid");
    if (grid) {
      fresh.forEach((s) => {
        v.seasons.push(s);
        grid.appendChild(androidBangumiCardEl(s));
      });
    }
  }
  if (!fresh.length || j.has_more === false) {
    v.ended = true;
    setListFoot("没有更多番剧");
  } else {
    setListFoot("上滑加载更多");
  }
}

async function loadBiliLiveView() {
  const view = state.view = { type: "live", src: "bilibili", loading: false, ended: false };
  notifyBack();
  const sec = document.createElement("section");
  sec.className = "section";
  const host = document.createElement("div");
  const foot = document.createElement("div");
  foot.className = "loading list-foot";
  foot.id = "list-foot";
  foot.textContent = "";
  sec.append(host, foot);
  $("view").replaceChildren(sec);
  if (window.BiliLive) {
    await window.BiliLive.renderDirectory(host, {
      platform: "bilibili",
      mobile: true,
      onFoot: (text) => {
        if (state.view !== view) return;
        setListFoot(text || "");
        view.ended = text === "已加载全部直播";
      },
      onClose: () => notifyBack(),
    });
  } else {
    host.innerHTML = '<div class="loading">直播模块未加载</div>';
  }
}

async function loadDouyuLiveView() {
  const view = state.view = { type: "live", src: "douyu", loading: false, ended: false };
  notifyBack();
  const sec = document.createElement("section");
  sec.className = "section";
  const host = document.createElement("div");
  const foot = document.createElement("div");
  foot.className = "loading list-foot";
  foot.id = "list-foot";
  foot.textContent = "";
  sec.append(host, foot);
  $("view").replaceChildren(sec);
  if (window.BiliLive) {
    await window.BiliLive.renderDirectory(host, {
      platform: "douyu",
      mobile: true,
      onFoot: (text) => {
        if (state.view !== view) return;
        setListFoot(text || "");
        view.ended = text === "已加载全部直播";
      },
      onClose: () => notifyBack(),
    });
  } else {
    host.innerHTML = '<div class="loading">直播模块未加载</div>';
  }
}

const mobDouyinCache = { songs: [], nextIndex: 1, ended: false, at: 0 };
let mobDouyinFeedCtx = null;

function douyinCardHtml(s, i) {
  const cov = coverUrl(s.cover);
  const dur = s.duration ? fmt(s.duration) : "";
  const author = (s.artist || "").trim() || "抖音作者";
  return '<div class="row dy-card" data-i="' + i + '">' +
    '<div class="dy-cover"' + (cov ? ' style="background-image:url(\'' + esc(cov) + '\')"' : "") + ">" +
    (cov ? "" : '<span class="dy-cov-ph">♪</span>') +
    (dur ? '<span class="dy-dur">' + esc(dur) + "</span>" : "") +
    "</div>" +
    '<div class="dy-meta">' +
    '<div class="dy-title">' + esc(s.title || "抖音视频") + "</div>" +
    '<div class="dy-sub"><span>@' + esc(author) + "</span>" +
    '<button class="bc-more" type="button" data-card-more="' + i + '" aria-label="更多操作">' + BC_IC_MORE + "</button>" +
    "</div></div></div>";
}

function renderDouyinFeedDom(songs, canLoadMore) {
  state.viewSongs = songs.slice();
  const bodyHtml = songs.length
    ? '<div class="list douyin-cards">' + songs.map(douyinCardHtml).join("") + "</div>" +
      (canLoadMore ? '<div class="loading list-foot" id="list-foot">上滑加载更多</div>' : "")
    : '<div class="loading">暂无抖音推荐，可点击刷新或在上方粘贴抖音分享链接直达</div>';
  $("view").innerHTML =
    '<section class="section section-douyin-cards">' +
    '<div class="sec-head"><h3>抖音 · 推荐</h3>' +
    '<button class="sec-refresh" id="mob-dy-refresh" type="button">↻ 刷新</button></div>' +
    '<form class="dy-resolve-bar" id="mob-dy-resolve-form">' +
    '<input id="mob-dy-resolve-input" type="text" placeholder="粘贴抖音视频链接或分享口令直达播放…" autocomplete="off">' +
    '<button type="submit" class="watch-mini-btn primary">直达</button></form>' +
    bodyHtml + "</section>";
  const rf = $("mob-dy-refresh");
  if (rf) rf.onclick = () => loadDouyinFeedView(true);
  const form = $("mob-dy-resolve-form");
  if (form) {
    form.onsubmit = async (e) => {
      e.preventDefault();
      const inp = $("mob-dy-resolve-input");
      const text = (inp && inp.value || "").trim();
      if (!text) { toast("请先粘贴抖音分享链接或口令"); return; }
      toast("正在解析抖音链接…", 1500);
      try {
        const j = await api("/api/douyin/resolve?text=" + encodeURIComponent(text));
        const song = j.song || ((j.songs || [])[0]);
        if (!song) { toast(j.error || "未能解析该抖音链接"); return; }
        if (inp) inp.value = "";
        mobDouyinFeedCtx = null;
        playFrom([song], 0);
      } catch (err) {
        toast("解析失败：" + err);
      }
    };
  }
  markRows();
}

async function loadDouyinFeedView(nocache) {
  const view = state.view = { type: "douyinfeed", src: "douyin", nextIndex: 1, loading: false, ended: false };
  notifyBack();
  if (!nocache && mobDouyinCache.songs.length && (Date.now() - mobDouyinCache.at) < BILI_FEED_CACHE_TTL) {
    view.nextIndex = mobDouyinCache.nextIndex;
    view.ended = mobDouyinCache.ended;
    renderDouyinFeedDom(mobDouyinCache.songs, !view.ended);
    return;
  }
  $("view").innerHTML = '<div class="loading">抖音推荐加载中…</div>';
  try {
    const j = await api("/api/douyin/feed?limit=20&index=1");
    if (state.view !== view) return;
    const songs = uniqueSongs(j.songs || []);
    view.nextIndex = j.next_index || 2;
    view.ended = !songs.length;
    mobDouyinCache.songs = songs.slice();
    mobDouyinCache.nextIndex = view.nextIndex;
    mobDouyinCache.ended = view.ended;
    mobDouyinCache.at = Date.now();
    renderDouyinFeedDom(songs, !view.ended);
  } catch (e) {
    if (state.view !== view) return;
    renderDouyinFeedDom([], false);
    toast("抖音推荐加载失败：" + e);
  }
}

async function loadMoreDouyinFeed() {
  const v = state.view;
  if (!v || v.type !== "douyinfeed" || v.src !== "douyin" || v.loading || v.ended) return;
  v.loading = true;
  setListFoot("正在加载更多抖音视频…");
  let j;
  try { j = await api("/api/douyin/feed?limit=20&index=" + (v.nextIndex || 2)); } catch (e) {
    v.loading = false;
    setListFoot("加载失败，点击重试");
    return;
  }
  if (state.view !== v) return;
  v.loading = false;
  const seen = new Set(state.viewSongs.map(songKey));
  const fresh = (j.songs || []).filter((s) => !seen.has(songKey(s)));
  v.nextIndex = j.next_index || ((v.nextIndex || 2) + 1);
  if (fresh.length) {
    const list = document.querySelector("#view .douyin-cards");
    if (list) {
      const baseIdx = state.viewSongs.length;
      state.viewSongs.push(...fresh);
      list.insertAdjacentHTML("beforeend", fresh.map((s, idx) => douyinCardHtml(s, baseIdx + idx)).join(""));
      trimMobileBiliView(list, BILI_LIST_MAX);
      markRows();
    }
    mobDouyinCache.songs = state.viewSongs.slice();
    mobDouyinCache.nextIndex = v.nextIndex;
    mobDouyinCache.at = Date.now();
  }
  if (!fresh.length) {
    v.ended = true;
    mobDouyinCache.ended = true;
    setListFoot("没有更多视频了");
  } else {
    setListFoot("上滑加载更多");
  }
}

async function extendMobileDouyinForPlayback() {
  const ctx = mobDouyinFeedCtx;
  if (!ctx || ctx.loading || ctx.ended) return;
  ctx.loading = true;
  try {
    const j = await api("/api/douyin/feed?limit=20&index=" + (ctx.nextIndex || 2));
    if (mobDouyinFeedCtx !== ctx) return;
    const raw = j.songs || [];
    ctx.nextIndex = j.next_index || ((ctx.nextIndex || 2) + 1);
    const seen = new Set(state.queue.map(songKey));
    const fresh = raw.filter((s) => !seen.has(songKey(s)));
    if (fresh.length) {
      for (const s of fresh) state.queue.push(s);
      trimMobileBiliQueue(BILI_LIST_MAX);
      mobDouyinCache.songs = uniqueSongs(mobDouyinCache.songs.concat(fresh)).slice(-BILI_LIST_MAX);
      mobDouyinCache.nextIndex = ctx.nextIndex;
      mobDouyinCache.at = Date.now();
      markRows();
    }
    if (!raw.length) ctx.ended = true;
  } catch (e) {}
  finally {
    ctx.loading = false;
  }
}

function loadMoreCurrentView() {
  const v = state.view;
  if (!v || v.loading || v.ended) return;
  if (v.type === "live" && (v.src === "bilibili" || v.src === "douyu") && window.BiliLive) {
    return window.BiliLive.loadMoreDirectory();
  }
  if (v.src === "douyin" && v.type === "douyinfeed") return loadMoreDouyinFeed();
  if (v.src !== "bilibili") return;
  if (v.type === "recommend") return loadMoreRecommend();
  if (v.type === "history") return loadMoreHistory();
  if (v.type === "bangumi") return loadMoreBiliBangumi();
}

/* ---------------- 搜索 ---------------- */
const HISTORY_KEY = "mh.search.history";
const mobileHotCache = {};
let historyMem = null;
let historySynced = false;
let historyDirty = false;

function readLocalHistory() {
  try {
    const arr = JSON.parse(localStorage.getItem(HISTORY_KEY) || "[]");
    return Array.isArray(arr) ? arr.filter((x) => x && x.kw) : [];
  } catch (e) {
    return [];
  }
}
function loadHistory() {
  if (Array.isArray(historyMem)) return historyMem.slice();
  historyMem = readLocalHistory();
  return historyMem.slice();
}
function persistHistoryDisk(list) {
  api("/api/search/history", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ items: list }),
  }).catch(() => {});
}
function saveHistory(list) {
  const clean = (list || []).slice(0, 30);
  historyMem = clean.slice();
  historyDirty = true;
  try { localStorage.setItem(HISTORY_KEY, JSON.stringify(clean)); } catch (e) {}
  persistHistoryDisk(clean);
}
async function syncHistory(onUpdate) {
  if (historySynced) return;
  try {
    const j = await api("/api/search/history");
    historySynced = true;
    const remote = Array.isArray(j.items) ? j.items.filter((x) => x && x.kw) : [];
    if (historyDirty) return;
    if (remote.length) {
      historyMem = remote.slice(0, 30);
      try { localStorage.setItem(HISTORY_KEY, JSON.stringify(historyMem)); } catch (e) {}
      if (onUpdate) onUpdate();
    } else {
      const local = readLocalHistory();
      if (local.length) persistHistoryDisk(local.slice(0, 30));
    }
  } catch (e) {}
}
function addHistory(kw, src) {
  kw = (kw || "").trim();
  if (!kw) return;
  const list = loadHistory().filter((x) => !(x.kw === kw && x.source === src));
  list.unshift({ kw: kw, source: src, ts: Date.now() });
  saveHistory(list);
}
function renderHistory() {
  const list = loadHistory();
  if (!list.length) return '<section class="hist" id="sh-hist-wrap"><div class="sh-empty">暂无搜索记录</div></section>';
  return '<section class="hist" id="sh-hist-wrap"><div class="hist-head"><h3>搜索记录</h3>' +
    '<button id="hist-clear" type="button">清空</button></div>' +
    list.map((h, i) => '<button class="hist-row" type="button" data-hi="' + i + '">' +
      '<span class="hist-kw">' + esc(h.kw) + "</span>" +
      '<span class="hist-src">' + esc(SRC_NAME[h.source] || h.source || "") + "</span></button>").join("") +
    "</section>";
}
async function renderSearchLanding(forceHot) {
  const src = state.source;
  const rev = searchRevision;
  const showDiscover = src === "bilibili";
  const showHot = src !== "migu" && src !== "douyin";
  let html = renderHistory();
  if (showDiscover) {
    html += '<section class="hist sh-sec" id="sh-disc-wrap"><div class="hist-head"><h3>搜索发现</h3>' +
      '<button id="sh-disc-ref" type="button">换一批</button></div>' +
      '<div id="sh-disc-body" class="sh-empty">加载中…</div></section>';
  }
  if (showHot) {
    html += '<section class="hist sh-sec" id="sh-hot-wrap"><div class="hist-head"><h3>热点推荐</h3>' +
      '<button id="sh-hot-ref" type="button">刷新</button></div>' +
      '<div id="sh-hot-body" class="sh-empty">加载中…</div></section>';
  }
  $("sresults").innerHTML = html;
  syncHistory(() => {
    if (rev !== searchRevision || $("searchpage").classList.contains("hidden")) return;
    const old = $("sh-hist-wrap");
    if (old) old.outerHTML = renderHistory();
  });
  if (!showDiscover && !showHot) return;
  const paintDiscover = (items) => {
    const body = $("sh-disc-body");
    if (!body || rev !== searchRevision) return;
    if (!items || !items.length) {
      body.className = "sh-empty";
      body.textContent = "暂无搜索发现";
      return;
    }
    body.className = "sh-chips";
    body.innerHTML = items.slice(0, 12).map((it) =>
      '<button class="sh-chip" type="button" data-kw="' + esc(it.keyword) + '">' +
      esc(it.show_name || it.keyword) + "</button>"
    ).join("");
  };
  const paintHot = (items) => {
    const body = $("sh-hot-body");
    if (!body || rev !== searchRevision) return;
    if (!items || !items.length) {
      body.className = "sh-empty";
      body.textContent = "暂无热点推荐";
      return;
    }
    body.className = "sh-hot-list";
    body.innerHTML = items.slice(0, 20).map((it, idx) =>
      '<button class="sh-hot-item" type="button" data-kw="' + esc(it.keyword) + '">' +
      '<span class="sh-rank' + (idx < 3 ? " top" : "") + '">' + (idx + 1) + "</span>" +
      '<span class="sh-hot-txt">' + esc(it.show_name || it.keyword) + "</span>" +
      (it.tag ? '<span class="sh-tag' + (it.tag === "新" ? " new" : "") + '">' + esc(it.tag) + "</span>" : "") +
      "</button>"
    ).join("");
  };
  const ttl = showDiscover ? 180000 : 300000;
  const cached = !forceHot && mobileHotCache[src];
  if (cached && Date.now() - cached.at < ttl) {
    if (showDiscover) paintDiscover(cached.discover || []);
    if (showHot) paintHot(cached.items || []);
    return;
  }
  try {
    const q = "/api/search/hot?source=" + encodeURIComponent(src) + (forceHot ? "&force=1" : "");
    const j = await api(q);
    if (rev !== searchRevision) return;
    const items = j.items || [];
    const discover = j.discover || [];
    if (items.length || discover.length) mobileHotCache[src] = { at: Date.now(), items, discover };
    if (showDiscover) paintDiscover(discover);
    if (showHot) paintHot(items);
  } catch (e) {
    if (showDiscover) paintDiscover([]);
    if (showHot) paintHot([]);
  }
}

let searchRevision = 0;
async function openAndroidSearchBangumiEpisodes(season, revision, onBack) {
  const box = $("sresults");
  box.innerHTML = '<div class="loading">剧集加载中…</div>';
  try {
    const j = await api("/api/bili/bangumi/episodes?season=" + encodeURIComponent(season.id));
    if (revision !== searchRevision || $("searchpage").classList.contains("hidden")) return;
    if (j.error) throw new Error(j.error);
    const episodes = j.songs || [];
    const header = document.createElement("div");
    header.className = "bangumi-toolbar";
    const back = document.createElement("button");
    back.type = "button";
    back.className = "bangumi-button";
    back.textContent = "← 返回搜索结果";
    back.onclick = onBack;
    const title = document.createElement("strong");
    title.className = "bangumi-title";
    title.textContent = j.title || season.title || "番剧";
    header.append(back, title);
    const grid = document.createElement("div");
    grid.className = "bangumi-grid";
    episodes.forEach((ep, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "bangumi-button";
      btn.textContent = ep.title;
      btn.onclick = () => {
        playFrom(episodes, idx);
        closeSearchPage();
      };
      grid.append(btn);
    });
    if (!episodes.length) {
      const emp = document.createElement("div");
      emp.className = "loading";
      emp.textContent = "暂无可播放剧集";
      grid.append(emp);
    }
    box.replaceChildren(header, grid);
  } catch (e) {
    if (revision !== searchRevision) return;
    box.innerHTML = '<div class="loading">' + esc(e.message || "加载剧集失败") + "</div>";
  }
}

async function doSearch(kw, srcOverride) {
  kw = (kw || "").trim();
  if (!kw) return;
  const src = srcOverride || state.source;
  const revision = ++searchRevision;
  addHistory(kw, src);
  showSearchPageEl();
  $("sinput").value = kw;
  $("sresults").innerHTML = '<div class="loading">搜索中…</div>';
  try {
    let j;
    if (src === "douyin" && /(?:https?:\/\/|douyin\.com|iesdouyin\.com)/i.test(kw)) {
      const r = await api("/api/douyin/resolve?text=" + encodeURIComponent(kw));
      const one = r.song || ((r.songs || [])[0]);
      j = one ? { songs: [one] } : { songs: [], error: r.error || "未能解析该抖音链接" };
    } else {
      j = await api("/api/search?source=" + encodeURIComponent(src) +
        "&keyword=" + encodeURIComponent(kw) + "&limit=40");
    }
    if (revision !== searchRevision) return;
    const songs = uniqueSongs(j.songs || []);
    const seasons = src === "bilibili" ? (j.seasons || []) : [];
    const liveRooms = (src === "bilibili" || src === "douyu") ? (j.live_rooms || []) : [];
    state.searchSongs = songs;
    if (!songs.length && !seasons.length && !liveRooms.length) {
      $("sresults").innerHTML = '<div class="loading">' + esc(j.error || "没有结果") + "</div>";
      return;
    }
    const box = $("sresults");
    box.innerHTML = "";
    if (liveRooms.length && window.BiliLive) {
      const liveSec = window.BiliLive.createSearchSection(liveRooms, {
        platform: src === "douyu" ? "douyu" : "bilibili",
        mobile: true,
        max: src === "douyu" ? 30 : 4,
        title: src === "douyu" ? "斗鱼直播间" : "相关直播",
        onClose: () => notifyBack(),
      });
      if (liveSec) box.append(liveSec);
    }
    if (seasons.length) {
      const sec = document.createElement("div");
      sec.className = "sec-head";
      sec.innerHTML = "<h3>相关番剧</h3>";
      const grid = document.createElement("div");
      grid.className = "bangumi-grid";
      seasons.slice(0, 6).forEach((season) => {
        const card = document.createElement("button");
        card.type = "button";
        card.className = "bangumi-button bangumi-card";
        if (season.cover) {
          const img = document.createElement("img");
          img.alt = "";
          img.loading = "lazy";
          img.src = coverUrl(season.cover);
          card.append(img);
        }
        const t = document.createElement("strong");
        t.className = "bangumi-title";
        t.textContent = season.title || "番剧";
        const p = document.createElement("small");
        p.className = "bangumi-progress";
        p.textContent = season.progress || "";
        card.append(t, p);
        card.onclick = () => playBangumiSeason(season, { onOpened: () => $("sinput")?.blur() });
        grid.append(card);
      });
      box.append(sec, grid);
    }
    if (songs.length) {
      if (seasons.length || liveRooms.length) {
        const vhead = document.createElement("div");
        vhead.className = "sec-head";
        vhead.innerHTML = "<h3>相关视频</h3>";
        box.append(vhead);
      }
      const wrap = document.createElement("div");
      wrap.innerHTML = songs.map(rowHtml).join("");
      box.append(wrap);
    }
  } catch (e) {
    if (revision !== searchRevision) return;
    $("sresults").innerHTML = '<div class="loading">搜索失败：' + esc(e) + "</div>";
  }
}

/* ---------------- 播放器 ---------------- */
// 移动端 B站 个性推荐 / 热门 / 短视频 播放列表自动续拉上下文(类似抖音机制)
let mobBiliFeedCtx = null;
// 移动端 UP主投稿独立播放列表状态(左滑进入, 右滑返回默认视频播放列表)
let upSpaceState = null;
let upSpaceSaved = null;
let upSpaceEntering = false;

function updateUpSpaceBanner() {
  const banner = $("video-up-banner");
  const label = $("video-up-label");
  if (!banner || !label) return;
  if (!upSpaceState) {
    banner.classList.add("hidden");
    label.textContent = "";
    return;
  }
  const idx = state.index >= 0 ? state.index + 1 : 0;
  label.textContent = "UP主投稿 · " + upSpaceState.name +
    (state.queue.length ? " (" + idx + "/" + state.queue.length + ")" : "") + " · 右滑返回";
  banner.classList.remove("hidden");
}

function clearUpSpaceState() {
  upSpaceState = null;
  upSpaceSaved = null;
  updateUpSpaceBanner();
}

async function extendUpSpaceQueue() {
  const st = upSpaceState;
  if (!st || st.loading || st.ended) return;
  st.loading = true;
  try {
    const nextPage = (st.page || 1) + 1;
    const j = await api("/api/bili/up_videos?mid=" + encodeURIComponent(st.mid) +
      "&page=" + nextPage + "&size=20");
    if (upSpaceState !== st) return;
    const raw = j.songs || [];
    const seen = new Set(state.queue.map(songKey));
    const fresh = raw.filter((x) => !seen.has(songKey(x)));
    if (fresh.length) {
      st.page = nextPage;
      for (const x of fresh) state.queue.push(x);
      updateUpSpaceBanner();
      markRows();
    }
    if (!raw.length || !j.has_more) st.ended = true;
  } catch (e) {}
  finally {
    st.loading = false;
  }
}

async function enterUpSpacePlaylist() {
  if (upSpaceEntering) return;
  const s = state.queue[state.index];
  if (!s || s.source !== "bilibili") {
    toast("仅支持查看 B 站视频的 UP 主投稿");
    return;
  }
  if (upSpaceState && s.extra && s.extra.mid && String(s.extra.mid) === String(upSpaceState.mid)) {
    toast("已在「" + upSpaceState.name + "」的投稿列表，右滑返回默认列表");
    return;
  }
  upSpaceEntering = true;
  toast("正在加载 UP 主投稿…", 1500);
  try {
    const q = new URLSearchParams({ bvid: s.id, page: "1", size: "20" });
    if (s.extra && s.extra.mid) q.set("mid", String(s.extra.mid));
    const j = await api("/api/bili/up_videos?" + q.toString());
    if (state.queue[state.index] !== s) return;
    const songs = uniqueSongs(j.songs || []);
    if (!songs.length) {
      toast(j.error || "该 UP 主暂无可播放投稿");
      return;
    }
    // 仅在从默认播放列表进入时保存快照, 确保右滑始终能回到默认视频播放列表
    if (!upSpaceSaved) {
      upSpaceSaved = {
        queue: state.queue.slice(),
        index: state.index,
        time: audio.currentTime || 0,
        feedCtx: mobBiliFeedCtx,
      };
    }
    mobBiliFeedCtx = null;
    upSpaceState = {
      mid: j.mid || String((s.extra && s.extra.mid) || ""),
      name: j.name || s.artist || "UP主",
      page: 1,
      loading: false,
      ended: !j.has_more,
    };
    const startIdx = (songs.length > 1 && songKey(songs[0]) === songKey(s)) ? 1 : 0;
    if (window.WatchRoom?.active) {
      WatchRoom.beforePlay(songs[startIdx], songs);
    } else {
      state.queue = songs.slice();
      loadTrack(startIdx, true);
    }
    updateUpSpaceBanner();
    toast("已进入「" + upSpaceState.name + "」投稿列表，右滑返回", 2400);
  } catch (e) {
    toast("加载 UP 主投稿失败");
  } finally {
    upSpaceEntering = false;
  }
}

function exitUpSpacePlaylist() {
  if (!upSpaceState || !upSpaceSaved) return;
  const saved = upSpaceSaved;
  upSpaceState = null;
  upSpaceSaved = null;
  updateUpSpaceBanner();
  mobBiliFeedCtx = saved.feedCtx || null;
  const queue = (saved.queue || []).slice();
  if (!queue.length) {
    toast("默认列表为空");
    return;
  }
  const idx = Math.max(0, Math.min(saved.index || 0, queue.length - 1));
  if (window.WatchRoom?.active) {
    WatchRoom.beforePlay(queue[idx], queue);
  } else {
    state.queue = queue;
    loadTrack(idx, true);
    if (saved.time > 2) resumePending = { time: saved.time };
  }
  toast("已返回默认视频播放列表");
}
async function extendMobileBiliForPlayback() {
  const ctx = mobBiliFeedCtx;
  if (!ctx || ctx.loading || ctx.ended) return;
  const cur = state.queue[state.index];
  if (!cur || cur.source !== "bilibili") return;
  ctx.loading = true;
  try {
    const nextPn = (ctx.pn || 1) + 1;
    const q = new URLSearchParams({ source: "bilibili", limit: 20, pn: nextPn, mode: ctx.mode });
    const j = await api("/api/recommend?" + q.toString());
    if (mobBiliFeedCtx !== ctx) return;
    const raw = j.songs || [];
    const seen = new Set(state.queue.map(songKey));
    const fresh = raw.filter((x) => !seen.has(songKey(x)));
    if (fresh.length) {
      ctx.pn = nextPn;
      for (const x of fresh) state.queue.push(x);
      trimMobileBiliQueue(BILI_LIST_MAX);
      // 若页面正停留在同一 B站二级菜单, 同步追加列表项并同样保持最多 200 条
      const v = state.view;
      if (v && v.type === "recommend" && v.src === "bilibili" && (v.mode || "feed") === ctx.mode) {
        v.pn = Math.max(v.pn || 1, nextPn);
        const list = document.querySelector("#view .list");
        const vSeen = new Set(state.viewSongs.map(songKey));
        const vFresh = fresh.filter((x) => !vSeen.has(songKey(x)));
        if (list && vFresh.length) {
          const baseIdx = state.viewSongs.length;
          state.viewSongs.push(...vFresh);
          list.insertAdjacentHTML("beforeend", vFresh.map((s, idx) => rowHtml(s, baseIdx + idx)).join(""));
          trimMobileBiliView(list, BILI_LIST_MAX);
        }
        if (isMobCachedBiliMode(ctx.mode)) {
          const prev = mobBiliCache[ctx.mode];
          mobBiliCache[ctx.mode] = {
            songs: state.viewSongs.slice(), pn: v.pn, ended: !!v.ended,
            at: prev ? prev.at : Date.now(), scrollTop: pageScrollTop(),
          };
        }
      }
      markRows();
      savePlayerState();
    }
    if (!raw.length || j.no_more) ctx.ended = true;
  } catch (e) {}
  finally {
    ctx.loading = false;
  }
}

// 播放当前视图里的第 i 首: 把视图列表作为新的播放队列
function playView(i) {
  const v = state.view;
  const ctx = (v && v.type === "recommend" && v.src === "bilibili" &&
    ["feed", "hot", "short"].includes(v.mode || "feed"))
    ? { mode: v.mode || "feed", pn: v.pn || 1, loading: false, ended: !!v.ended }
    : (v && v.type === "douyinfeed" && v.src === "douyin")
      ? { douyin: true, nextIndex: v.nextIndex || 2, loading: false, ended: !!v.ended }
      : null;
  playFrom(state.viewSongs, i, ctx);
}
function playFrom(list, index, biliCtx) {
  if (!list[index]) return;
  if (window.WatchRoom?.beforePlay(list[index], list, true)) return;
  clearUpSpaceState();
  mobBiliFeedCtx = (biliCtx && !biliCtx.douyin && ["feed", "hot", "short"].includes(biliCtx.mode)) ? biliCtx : null;
  mobDouyinFeedCtx = (biliCtx && biliCtx.douyin) ? biliCtx : null;
  state.queue = list.slice();
  loadTrack(index, true);
}
function playAt(i) {
  if (!state.queue[i] || window.WatchRoom?.beforePlay(state.queue[i], state.queue)) return;
  loadTrack(i, true);
}
function loadTrack(i, playing, showPlayer = true) {
  const prevSong = state.index >= 0 ? state.queue[state.index] : null;
  const nextSong = state.queue[i];
  if (nextSong && window.BiliLive?.isLiveFeedSong?.(nextSong)) {
    state.index = i;
    try { audio.pause(); } catch (e) {}
    const seed = window.BiliLive.songToRoomSeed(nextSong);
    window.BiliLive.openRoom(seed, { platform: seed.platform, fromFeed: true, onClose: () => notifyBack() });
    return;
  }
  if (window.BiliLive?.isActive?.()) window.BiliLive.closeRoom(true);
  if (prevSong && prevSong.source === "bilibili" && nextSong && songKey(prevSong) !== songKey(nextSong) && audio.currentTime >= 0.5) {
    reportMobileBiliHistory({ song: prevSong, pos: audio.currentTime, force: true });
  }
  state.index = i;
  const s = nextSong;
  updateUpSpaceBanner();
  if (s && s.source === "bilibili") {
    if (upSpaceState && i >= state.queue.length - 2) extendUpSpaceQueue();
    else if (mobBiliFeedCtx && i >= state.queue.length - 2) extendMobileBiliForPlayback();
    else if (mobDouyinFeedCtx && s.source === "douyin" && i >= state.queue.length - 2) extendMobileDouyinForPlayback();
  }
  resumePending = null;
  lastPosition = 0;
  reloadStream = false;
  try { audio.pause(); } catch (e) {}
  state.playing = false;
  audio.src = proxyUrl(s);
  audio.load();
  updatePlayerBar(s);
  if (playing) playAudio();
  else {
    setToggleIcon(false);
    pushMedia(true);
  }
  markRows();
  savePlayerState(true);
  // 一起看在列表页换片时继续同步音频，点击底部播放条后再加载画面。
  if (!showPlayer) return;
  // 视频源(B站/抖音): 打开静音画面并跟随音频; 音频源: 一起看自动打开卡拉OK同步页, 普通模式开着时直接续播歌词
  if (isVideoSong(s)) { closeKaraoke(); openVideo(s); }
  else {
    closeVideo();
    if (window.WatchRoom?.active) openKaraoke(s);
    else if (karaokeVisible()) loadKaraoke(s);
  }
}
let mediaRevision = 0;
function updatePlayerBar(s) {
  $("player").classList.remove("hidden");
  $("ptitle").innerHTML = esc(s.title || "未在播放") + vipTag(s);
  $("partist").textContent = (s.artist || "未知") + " · " + (SRC_NAME[s.source] || s.source || "");
  const cov = coverUrl(s.cover);
  const box = $("pcover");
  const revision = ++mediaRevision;
  pushMedia(true);
  box.textContent = "♪";
  if (!cov) return;
  const img = new Image();
  img.alt = "";
  const native = mediaBridge();
  if (native && typeof native.setMediaArtwork === "function") {
    img.onload = () => {
      if (revision !== mediaRevision) return;
      try {
        const thumb = resizedCanvas(img, 256).toDataURL("image/jpeg", 0.85);
        native.setMediaArtwork(revision, thumb.slice(thumb.indexOf(",") + 1));
      } catch (e) {
        console.warn("无法读取当前歌曲的封面缩略图", e.name);
      }
    };
    if (/^https?:\/\//i.test(cov) && new URL(cov).origin !== location.origin) {
      img.crossOrigin = "anonymous";
      // 第三方未开放跨域读取时，播放器仍可显示原图。
      img.onerror = () => {
        img.onload = img.onerror = null;
        img.removeAttribute("crossorigin");
        img.src = cov;
      };
    }
  }
  box.textContent = "";
  box.appendChild(img);
  img.src = cov;
}
function setToggleIcon(showCtl = true) {
  const room = window.WatchRoom;
  const clock = room?.active ? room.clock() : null;
  const playing = clock ? (clock.playing || isAudioPlaying()) : isAudioPlaying();
  $("ptoggle").textContent = playing ? "❚❚" : "▶";
  $("videopage").classList.toggle("video-playing", playing);
  $("video-play").setAttribute("aria-label", playing ? "暂停" : "播放");
  if (showCtl) showVideoControls();
}

/* ---------------- 播放记录: 记住上次的歌曲与播放列表 ---------------- */
const PLAYER_STORE = "mh.player.v1";
let resumePending = null;   // 上次进度, 音频元数据就绪后恢复
let playerSavedAt = 0;
let lastPosition = 0;
let reloadStream = false;

function isAudioPlaying() {
  return !audio.paused && !audio.error && !(reloadStream && audio.readyState < audio.HAVE_FUTURE_DATA);
}

function playAudio() {
  const revision = mediaRevision;
  audio.play().catch((e) => {
    if (e.name === "AbortError" || revision !== mediaRevision) return;
    if (e.name !== "NotAllowedError") reloadStream = true;
    setToggleIcon();
    pushMedia(true);
    toast("播放失败，请检查网络或音源登录状态后重试");
  });
}

function resumeAudio() {
  const s = state.queue[state.index];
  if (!s || !audio.src) return;
  if (reloadStream || audio.error || audio.networkState === audio.NETWORK_NO_SOURCE) {
    const time = resumePending ? resumePending.time : (audio.currentTime || lastPosition);
    resumePending = { time };
    const retry = "&retry=" + Date.now();
    audio.src = proxyUrl(s) + retry;
    audio.load();
    if (isVideoSong(s) && !$("videopage").classList.contains("hidden")) {
      if (videoInBackground) {
        deferredVideoSongKey = songKey(s);
      } else {
        vid.src = videoUrl(s) + retry;
        vid.load();
      }
    }
    reloadStream = false;
  }
  playAudio();
}

function savePlayerState(force) {
  if (window.WatchRoom?.active) return;
  const now = Date.now();
  if (!force && now - playerSavedAt < 4000) return;
  playerSavedAt = now;
  try {
    localStorage.setItem(PLAYER_STORE, JSON.stringify({
      songs: state.queue,
      index: state.index,
      time: resumePending ? resumePending.time : (audio.currentTime || (audio.error ? lastPosition : 0)),
      duration: audio.duration || 0,
      at: now,
    }));
  } catch (e) {}
}

function restorePlayerState() {
  let d = null;
  try { d = JSON.parse(localStorage.getItem(PLAYER_STORE) || "null"); } catch (e) { d = null; }
  if (!d || !Array.isArray(d.songs) || !d.songs.length) return;
  state.queue = d.songs;
  const idx = Number(d.index);
  state.index = (idx >= 0 && idx < d.songs.length) ? idx : -1;
  if (state.index < 0) return;
  const s = d.songs[state.index];
  updatePlayerBar(s);
  const t = Number(d.time) || 0, dur = Number(d.duration) || 0;
  resumePending = { time: t };
  $("ptcur").textContent = fmt(t);
  $("ptdur").textContent = fmt(dur);
  if (dur > 0) $("pfill").style.width = Math.min(100, (t / dur) * 100) + "%";
  audio.src = proxyUrl(s);
  pushMedia(true);
}
audio.addEventListener("loadedmetadata", () => {
  if (!resumePending) return;
  const d = audio.duration || 0;
  const t = Math.min(resumePending.time, d > 1 ? d - 1 : 0);
  resumePending = null;
  if (t > 0) { try { audio.currentTime = t; } catch (e) {} }
  paintPlaybackTime();
});
window.addEventListener("pagehide", () => savePlayerState(true));
document.addEventListener("visibilitychange", () => {
  if (document.hidden) savePlayerState(true);
});

/* ---------------- 系统通知 / 锁屏播放信息 ---------------- */
let mediaPushedAt = 0;
function mediaBridge() {
  const n = window.MHNative;
  return n && typeof n.updateMedia === "function" ? n : null;
}
function pushMedia(force) {
  if (window.BiliLive?.isActive?.()) return;
  const n = mediaBridge();
  if (!n) return;
  const now = Date.now();
  if (!force && now - mediaPushedAt < 1000) return;
  mediaPushedAt = now;
  const s = state.index >= 0 ? state.queue[state.index] : null;
  try {
    n.updateMedia(
      s ? (s.title || "未命名") : "未在播放",
      s ? ((s.artist || "未知") + " · " + (SRC_NAME[s.source] || s.source || "")) : "",
      isAudioPlaying(),
      Math.round((audio.currentTime || 0) * 1000),
      Math.round((audio.duration || 0) * 1000), mediaRevision);
  } catch (e) {}
}
// 通知栏 / 锁屏控制回调(原生 MediaSession 与通知按钮会调用)
window.mhPushMedia = () => {
  if (window.BiliLive?.isActive?.()) {
    window.BiliLive.pushMedia?.();
    return;
  }
  pushMedia(true);
};
function watchIntent(type, local, payload = {}) {
  const room = window.WatchRoom;
  if (!room?.active || !room.intent(type, payload, local)) local();
}
window.mhPlay = () => {
  if (window.BiliLive?.isActive?.()) {
    window.BiliLive.setWatchPlaying(true);
    return;
  }
  watchIntent("play", resumeAudio);
};
window.mhPause = () => {
  if (window.BiliLive?.isActive?.()) {
    window.BiliLive.setWatchPlaying(false);
    return;
  }
  watchIntent("pause", () => { if (audio.src) audio.pause(); });
};
window.mhTogglePlay = () => {
  if (window.BiliLive?.isActive?.()) {
    window.BiliLive.togglePlay();
    return;
  }
  if (window.WatchRoom?.active && WatchRoom.toggle()) return;
  if (!audio.src) return;
  if (isAudioPlaying()) audio.pause(); else resumeAudio();
};
window.mhNext = () => playStep(1);
window.mhPrev = () => playStep(-1);
window.mhSeekAt = (sec) => {
  const d = audio.duration || (window.WatchRoom?.active ? (WatchRoom.clock().duration || 0) : 0);
  if (!d) return;
  const t = Math.min(Math.max(0, Number(sec) || 0), Math.max(0, d - 0.3));
  watchIntent("seek", () => { audio.currentTime = t; }, {time: t});
};
function markRows() {
  const cur = state.index >= 0 ? state.queue[state.index] : null;
  const key = cur ? songKey(cur) : "";
  if (!key) {
    document.querySelectorAll(".row.on").forEach((el) => el.classList.remove("on"));
    return;
  }
  // 视图行按视图列表取歌, 队列行按播放队列取歌
  document.querySelectorAll("#view .row").forEach((el) => {
    const s = state.viewSongs[Number(el.dataset.i)];
    el.classList.toggle("on", !!s && songKey(s) === key);
  });
  const list = $("queue-list");
  if (list) {
    const isLiveTab = state.sheetTab === "live" && Array.isArray(state.liveQueue) && state.liveQueue.length;
    list.querySelectorAll(".row").forEach((el) => {
      const idx = Number(el.dataset.i);
      if (isLiveTab) {
        el.classList.toggle("on", idx === state.liveIndex && !!window.BiliLive?.isActive?.());
      } else {
        const s = state.queue[idx];
        el.classList.toggle("on", !!s && songKey(s) === key && !window.BiliLive?.isActive?.());
      }
    });
  }
  document.querySelectorAll("#sresults .row").forEach((el) => {
    const s = state.searchSongs[Number(el.dataset.i)];
    el.classList.toggle("on", !!s && songKey(s) === key);
  });
}
function playMobileLiveAt(i) {
  const lq = state.liveQueue || [];
  if (i < 0 || i >= lq.length) return;
  const target = lq[i];
  if (!target || !window.BiliLive) return;
  state.liveIndex = i;
  try { audio.pause(); } catch (e) {}
  const seed = window.BiliLive.songToRoomSeed(target);
  window.BiliLive.openRoom(seed, { platform: seed.platform, fromFeed: true, onClose: () => notifyBack() });
}
async function playStep(step) {
  if (window.BiliLive?.isActive?.()) {
    const lq = state.liveQueue || [];
    if (lq.length > 1) {
      const cur = state.liveIndex >= 0 ? state.liveIndex : 0;
      playMobileLiveAt((cur + step + lq.length) % lq.length);
    }
    return;
  }
  if (!state.queue.length) return;
  if (window.WatchRoom?.isMember()) {
    WatchRoom.intent(step < 0 ? "prev" : "next", {});
    return;
  }
  if (step > 0 && state.mode !== "single" && state.index >= state.queue.length - 1) {
    if (upSpaceState) await extendUpSpaceQueue();
    else if (mobBiliFeedCtx) await extendMobileBiliForPlayback();
  }
  const n = state.queue.length;
  if (state.mode === "single" && step > 0) {
    lastPosition = 0;
    resumePending = null;
    audio.currentTime = 0;
    window.mhPlay();
    return;
  }
  let i = state.index;
  if (state.mode === "shuffle") {
    i = Math.floor(Math.random() * n);
  } else {
    i = i + step;
    if (i < 0) i = state.mode === "order" ? 0 : n - 1;
    if (i >= n) i = state.mode === "order" ? n - 1 : 0;
  }
  playAt(i);
}

/* ---------------- 队列面板 (独立直播列表 + 播放列表) ---------------- */
function renderQueueSheet() {
  const hasLive = Array.isArray(state.liveQueue) && state.liveQueue.length > 0;
  if (state.sheetTab === "live" && !hasLive) state.sheetTab = "queue";
  const showLive = hasLive && state.sheetTab === "live";
  const tabs = $("sheet-tabs");
  if (tabs) {
    tabs.classList.toggle("hidden", !hasLive);
    tabs.querySelectorAll(".sheet-tab").forEach((b) =>
      b.classList.toggle("on", b.dataset.tab === (showLive ? "live" : "queue")));
  }
  const titleEl = $("sheet-title");
  if (titleEl) titleEl.textContent = showLive ? "直播列表" : "播放队列";
  const items = showLive ? state.liveQueue : state.queue;
  const list = $("queue-list");
  list.innerHTML = items.length
    ? items.map(rowHtml).join("")
    : (showLive ? '<div class="loading">直播列表为空</div>' : '<div class="loading">队列为空</div>');
  markRows();
}
function openQueue() {
  const hasLive = Array.isArray(state.liveQueue) && state.liveQueue.length > 0;
  state.sheetTab = (hasLive && window.BiliLive?.isActive?.()) ? "live" : "queue";
  renderQueueSheet();
  $("sheet").classList.remove("hidden");
  notifyBack();
}

/* ---------------- 长按操作菜单 ---------------- */
let lpTimer = null, lpStart = null, lpMoved = false, suppressClick = false;
let menuActions = [];

// 歌曲身份: 音源 + ID + extra(键序无关), 与后端口径一致;
// 用 JSON.stringify 直接比较 extra 会因键顺序不同把同一首歌判成两首。
function canonJson(v) {
  if (Array.isArray(v)) return "[" + v.map(canonJson).join(",") + "]";
  if (v && typeof v === "object") {
    return "{" + Object.keys(v).sort().map((k) =>
      JSON.stringify(k) + ":" + canonJson(v[k])).join(",") + "}";
  }
  return JSON.stringify(v === undefined ? null : v);
}
function songKey(s) {
  return s ? (s.source || "") + ":" + s.id + ":" + canonJson(s.extra || {}) : "";
}
function suppressNextClick() {
  suppressClick = true;
  setTimeout(() => { suppressClick = false; }, 800);
}
function consumeSuppress() {
  if (!suppressClick) return false;
  suppressClick = false;
  return true;
}
let menuCancelCb = null;
function openMenu(title, labels, actions, onCancel) {
  if (menuCancelCb) {
    const prev = menuCancelCb;
    menuCancelCb = null;
    try { prev(); } catch (e) {}
  }
  menuActions = actions || [];
  menuCancelCb = typeof onCancel === "function" ? onCancel : null;
  $("menu-title").textContent = title || "操作";
  $("menu-body").innerHTML = labels.map((t, i) =>
    '<button class="menu-item" type="button" data-mi="' + i + '">' + esc(t) + "</button>").join("") +
    '<button class="menu-item cancel" type="button" data-cancel="1">取消</button>';
  $("menu").classList.remove("hidden");
  notifyBack();
}
function closeMenu(fromAction) {
  $("menu").classList.add("hidden");
  notifyBack();
  const cancel = menuCancelCb;
  menuCancelCb = null;
  if (!fromAction && cancel) {
    try { cancel(); } catch (e) {}
  }
}
function showConfirm(msg, okLabel) {
  return new Promise((resolve) => {
    let settled = false;
    const done = (v) => { if (!settled) { settled = true; resolve(v); } };
    openMenu(msg || "确认操作？", [okLabel || "确定"], [() => done(true)], () => done(false));
  });
}
function queueInsert(s, where) {
  if (!s) return;
  const key = songKey(s);
  const exists = state.queue.some((x) => songKey(x) === key);
  if (!exists) {
    if (!state.queue.length || state.index < 0) {
      state.queue.unshift(s);
      if (where === "next") state.index = -1;
    } else {
      const at = where === "next" ? Math.min(state.index + 1, state.queue.length) : state.queue.length;
      state.queue.splice(at, 0, s);
    }
  }
  if (!$("sheet").classList.contains("hidden")) openQueue();
  toast(where === "next" ? "已设为下一首播放" : "已加入播放队列");
}
function openSongMenu(s, play) {
  const labels = ["立即播放", "下一首播放", "加入队列末尾", "收藏到歌单"];
  const actions = [
    () => { if (play) play(); },
    () => queueInsert(s, "next"),
    () => queueInsert(s, "end"),
    () => openFavMenu(s),
  ];
  if (s && s.source === "bilibili") {
    labels.push("查看 UP 主主页");
    actions.push(() => openUpSpacePage({ bvid: s.id, mid: s.extra?.mid, name: s.artist }));
  }
  if (state.view && state.view.type === "cloudpl" && state.view.editable) {
    const cv = state.view;
    labels.push("从该云歌单移除");
    actions.push(() => removeFromCloudList(cv, s));
  }
  if (state.view && state.view.type === "history" && state.view.src === "bilibili") {
    labels.push("删除该条历史记录");
    actions.push(() => deleteMobileBiliHistory(s));
  }
  openMenu(s.title || "歌曲", labels, actions);
}

/* ---------------- 本机歌单: 新建 / 重命名 / 删除 / 收藏 ---------------- */
let inputCb = null;
function askText(title, value, cb) {
  inputCb = cb;
  $("input-title").textContent = title || "输入";
  $("input-field").value = value || "";
  $("inputsheet").classList.remove("hidden");
  notifyBack();
  setTimeout(() => { try { $("input-field").focus(); } catch (e) {} }, 50);
}
function closeInput() {
  $("inputsheet").classList.add("hidden");
  inputCb = null;
  notifyBack();
}
async function localPl(action, payload) {
  const r = await fetch("/api/localplaylist/" + action, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-MH-Token": TOKEN },
    body: JSON.stringify(payload || {}),
  });
  try { return await r.json(); } catch (e) { return { error: String(e) }; }
}
async function cloudPl(action, payload) {
  const r = await fetch("/api/cloudplaylist/" + action, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-MH-Token": TOKEN },
    body: JSON.stringify(payload || {}),
  });
  try { return await r.json(); } catch (e) { return { error: String(e) }; }
}
function newCloudList(src) {
  askText("新建" + (SRC_NAME[src] || "") + "歌单", "", async (name) => {
    const r = await cloudPl("create", { source: src, name: name });
    if (r.error) { toast(r.error); return; }
    toast("已创建云歌单");
    loadMylistsOf(src, { type: "mylists", src: src });
  });
}
function openCloudListMenu(src, p) {
  const labels = ["打开歌单"];
  const actions = [() => openCloudPlaylist(src, p)];
  if (p.editable && !p.isLike) {
    labels.push("重命名歌单", "删除云歌单");
    actions.push(
      () => askText("重命名云歌单", p.name || "", async (name) => {
        const r = await cloudPl("rename", { source: src, id: p.id, dirid: p.dirid, name: name });
        if (r.error) { toast(r.error); return; }
        toast("已重命名");
        loadMylistsOf(src, { type: "mylists", src: src });
      }),
      async () => {
        if (!await showConfirm("删除" + (SRC_NAME[src] || "") + "歌单「" + (p.name || "") + "」？此操作将同步删除云端歌单。")) return;
        const r = await cloudPl("delete", { source: src, id: p.id, dirid: p.dirid, subscribed: false });
        if (r.error) { toast(r.error); return; }
        toast("已删除歌单");
        loadMylistsOf(src, { type: "mylists", src: src });
      }
    );
  } else if (src === "netease" && p.subscribed) {
    labels.push("取消收藏歌单");
    actions.push(async () => {
      if (!await showConfirm("取消收藏网易云歌单「" + (p.name || "") + "」？")) return;
      const r = await cloudPl("delete", { source: src, id: p.id, subscribed: true });
      if (r.error) { toast(r.error); return; }
      toast("已取消收藏");
      loadMylistsOf(src, { type: "mylists", src: src });
    });
  }
  openMenu(p.name || "云歌单", labels, actions);
}
async function openCloudPlaylist(src, p) {
  if (!p) return;
  const view = state.view = {
    type: "cloudpl", src: src, id: p.id, dirid: p.dirid,
    name: p.name || "歌单", editable: !!p.editable, playlist: p,
  };
  notifyBack();
  $("view").innerHTML = '<div class="loading">加载中…</div>';
  const j = await api("/api/playlist?source=" + encodeURIComponent(src) + "&ref=" + encodeURIComponent(p.id));
  if (state.view !== view) return;
  if (j.error) {
    $("view").innerHTML = '<div class="loading">' + esc(j.error) + "</div>";
    return;
  }
  const songs = j.songs || [];
  if (!songs.length) {
    $("view").innerHTML = '<div class="loading">该云歌单暂无歌曲，可在歌曲上长按“收藏到歌单”添加</div>';
    return;
  }
  renderList(songs, p.name || "云歌单");
}
async function addToCloudList(src, p, s) {
  const r = await cloudPl("add", { source: src, id: p.id, dirid: p.dirid, song: s });
  if (r.error) { toast(r.error); return; }
  toast(r.existed ? "该云歌单已包含此曲" : "已添加到云歌单「" + (p.name || "") + "」");
}
async function removeFromCloudList(cv, s) {
  if (!cv || !s) return;
  if (!await showConfirm("从云歌单「" + (cv.name || "") + "」移除《" + (s.title || "") + "》？")) return;
  const r = await cloudPl("remove", { source: cv.src, id: cv.id, dirid: cv.dirid, song: s });
  if (r.error) { toast(r.error); return; }
  toast("已从云歌单移除");
  openCloudPlaylist(cv.src, cv.playlist);
}
function newLocalList() {
  askText("新建歌单", "", async (name) => {
    const r = await localPl("create", { name: name });
    if (r.error) { toast(r.error); return; }
    toast("已创建歌单");
    await loadMineView();
    const p = (state.mineLists || []).find((x) => x.id === r.id);
    // 创建后可选自定义封面; 不设置则默认用第一首歌的封面
    openMenu("设置歌单封面", ["选择图片", "跳过（用第一首歌封面）"], [
      () => p && pickPlaylistCover(p),
      () => {},
    ]);
  });
}

function resizedCanvas(img, max) {
  const scale = Math.min(1, max / Math.max(img.naturalWidth, img.naturalHeight));
  const cv = document.createElement("canvas");
  cv.width = Math.max(1, Math.round(img.naturalWidth * scale));
  cv.height = Math.max(1, Math.round(img.naturalHeight * scale));
  cv.getContext("2d").drawImage(img, 0, 0, cv.width, cv.height);
  return cv;
}

/* 自定义歌单封面: 选图 -> 压到 512px 内 -> seticon */
function resizeImage(src, max, cb) {
  const img = new Image();
  img.onload = () => cb(resizedCanvas(img, max).toDataURL("image/jpeg", 0.85));
  img.onerror = () => cb(src);
  img.src = src;
}
function pickPlaylistCover(p) {
  if (!p) return;
  const inp = document.createElement("input");
  inp.type = "file";
  inp.accept = "image/*";
  inp.onchange = () => {
    const f = inp.files && inp.files[0];
    if (!f) return;
    const fr = new FileReader();
    fr.onload = () => {
      resizeImage(String(fr.result || ""), 512, async (dataUrl) => {
        const r = await localPl("seticon", { id: p.id, icon: dataUrl });
        if (r.error) { toast(r.error); return; }
        toast("封面已更新");
        loadMineView();
      });
    };
    fr.readAsDataURL(f);
  };
  inp.click();
}
function openMineCreateMenu() {
  openMenu("我的歌单", ["新建歌单"], [newLocalList]);
}
function openLocalMenu(p) {
  openMenu(p.name || "歌单", ["重命名", "修改封面", "删除"], [
    () => askText("重命名歌单", p.name, async (name) => {
      const r = await localPl("rename", { id: p.id, name: name });
      if (r.error) { toast(r.error); return; }
      toast("已重命名");
      loadMineView();
    }),
    () => pickPlaylistCover(p),
    () => openMenu("删除「" + (p.name || "歌单") + "」？", ["删除", "取消"], [
      async () => {
        const r = await localPl("delete", { id: p.id });
        if (r.error) { toast(r.error); return; }
        toast("已删除");
        loadMineView();
      },
      () => {},
    ]),
  ]);
}
async function openFavMenu(s) {
  const canCloud = !!(s && (s.source === "netease" || s.source === "qq") && loggedIn(s.source));
  let lists = [];
  let cloudLists = [];
  try {
    const [j, cj] = await Promise.all([
      api("/api/locallists"),
      canCloud ? api("/api/mylists?source=" + encodeURIComponent(s.source)).catch(() => null) : Promise.resolve(null),
    ]);
    lists = j.lists || [];
    if (cj && !cj.error && Array.isArray(cj.playlists)) {
      cloudLists = cj.playlists.filter((p) => p && p.editable);
    }
  } catch (e) {}
  const labels = [];
  const actions = [];
  if (canCloud) {
    cloudLists.forEach((p) => {
      labels.push("☁ 云歌单：" + (p.name || "歌单"));
      actions.push(() => addToCloudList(s.source, p, s));
    });
    labels.push("☁ ＋ 新建" + (SRC_NAME[s.source] || "") + "歌单并收藏");
    actions.push(() => askText("新建" + (SRC_NAME[s.source] || "") + "歌单", "", async (name) => {
      const r = await cloudPl("create", { source: s.source, name: name });
      if (r.error) { toast(r.error); return; }
      addToCloudList(s.source, { id: r.id, dirid: r.dirid, name: name }, s);
    }));
  }
  lists.forEach((p) => {
    labels.push("♪ 本地歌单：" + (p.name || "歌单"));
    actions.push(() => addToLocalList(p.id, s));
  });
  labels.push("＋ 新建本地歌单并收藏");
  actions.push(() => askText("新建歌单", "", async (name) => {
    const r = await localPl("create", { name: name });
    if (r.error) { toast(r.error); return; }
    addToLocalList(r.id, s);
  }));
  openMenu("收藏到歌单", labels, actions);
}
async function addToLocalList(pid, s) {
  const r = await localPl("add", { id: pid, song: s });
  if (r.error) { toast(r.error); return; }
  toast(r.existed ? "已在歌单中" : "已收藏");
}
$("input-close").addEventListener("click", closeInput);
$("input-cancel").addEventListener("click", closeInput);
$("input-ok").addEventListener("click", () => {
  const v = ($("input-field").value || "").trim();
  if (!v) { toast("请输入名称"); return; }
  const cb = inputCb;
  closeInput();
  if (cb) cb(v);
});
$("input-field").addEventListener("keydown", (e) => {
  if (e.key === "Enter") $("input-ok").click();
});
function bindLongPress(root, resolve) {
  if (!root) return;
  root.addEventListener("touchstart", (e) => {
    if (e.touches.length !== 1) return;
    const el = e.target.closest(".row, .card");
    if (!el) return;
    const t = e.touches[0];
    lpStart = { x: t.clientX, y: t.clientY };
    lpMoved = false;
    if (lpTimer) { clearTimeout(lpTimer); lpTimer = null; }
    lpTimer = setTimeout(() => {
      lpTimer = null;
      if (lpMoved) return;
      suppressNextClick();
      const r = resolve(el);
      if (!r) return;
      if (r.song) openSongMenu(r.song, r.play);
      else if (r.card) openMenu(r.card.title || "操作", ["打开"], [() => openCard(r.card)]);
      else if (r.local) openLocalMenu(r.local);
      else if (r.cloud) openCloudListMenu(r.cloud.src, r.cloud.pl);
    }, 550);
  }, { passive: true });
  root.addEventListener("touchmove", (e) => {
    if (!lpTimer || !lpStart) return;
    const t = e.touches[0];
    if (Math.abs(t.clientX - lpStart.x) > 10 || Math.abs(t.clientY - lpStart.y) > 10) {
      lpMoved = true;
      clearTimeout(lpTimer);
      lpTimer = null;
    }
  }, { passive: true });
  const stop = () => { if (lpTimer) { clearTimeout(lpTimer); lpTimer = null; } };
  root.addEventListener("touchend", stop, { passive: true });
  root.addEventListener("touchcancel", stop, { passive: true });
}

/* ---------------- 事件绑定 ---------------- */
function chipHtml(key, label, on, act) {
  return '<button class="chip' + (on ? " on" : "") + '" data-src="' + key + '"' +
    (act ? ' data-act="' + act + '"' : "") + ">" + esc(label) + "</button>";
}
function renderSources() {
  const el = $("sources");
  // 一级导航固定: 我的 + 五个音源
  const sig = "mine|" + SRC_ORDER.join(",");
  if (el.dataset.sig !== sig) {
    el.innerHTML = chipHtml("mine", "我的", state.root === "mine", "mine") +
      SRC_ORDER.map((k) =>
        chipHtml(k, SRC_NAME[k], state.root !== "mine" && k === state.source)).join("");
    el.dataset.sig = sig;
  } else {
    // 结构不变时只切换高亮, 不重建 DOM
    el.querySelectorAll(".chip").forEach((b) => {
      const on = b.dataset.act === "mine" ? state.root === "mine"
        : (state.root !== "mine" && b.dataset.src === state.source);
      b.classList.toggle("on", on);
    });
  }
  const on = el.querySelector(".chip.on");
  if (!on) return;
  // 只在选中项超出可视范围时做最小幅度滚动, 且不做平滑动画;
  // 否则切到右侧音源(咪咕/B站/抖音)时整条导航会来回滑动, 看起来像界面左右抖动
  const er = el.getBoundingClientRect(), cr = on.getBoundingClientRect();
  if (cr.left < er.left) el.scrollLeft -= er.left - cr.left + 12;
  else if (cr.right > er.right) el.scrollLeft += cr.right - er.right + 12;
}

/* ---------------- 页签: 推荐 / 歌单 / 历史 ---------------- */
function tabsForSrc(src) {
  if (src === "bilibili") {
    return [
      { key: "home", label: "个性推荐" },
      { key: "hot", label: "热门" },
      { key: "short", label: "短视频" },
      { key: "bangumi", label: "番剧" },
      { key: "live", label: "直播" },
      { key: "history", label: "历史" },
    ];
  }
  const tabs = [{ key: "home", label: "推荐" }];
  if (src === "netease" || src === "qq") tabs.push({ key: "mylists", label: "歌单" });
  if (src === "douyin") tabs.push({ key: "history", label: "历史" });
  return tabs;
}
function renderTabs() {
  const el = $("tabs");
  if (state.root === "mine") {
    el.classList.add("hidden");
    el.innerHTML = "";
    el.dataset.sig = "";
    return;
  }
  const tabs = tabsForSrc(state.source);
  if (tabs.length < 2) {
    el.classList.add("hidden");
    el.innerHTML = "";
    el.dataset.sig = "";
    return;
  }
  el.classList.remove("hidden");
  const sig = tabs.map((t) => t.key + ":" + t.label).join("|");
  if (el.dataset.sig !== sig) {
    el.innerHTML = tabs.map((t) => {
      const on = t.key === (state.tab || "home");
      return '<button class="tab' + (on ? " on" : "") + '" type="button" data-tab="' +
        t.key + '">' + esc(t.label) + "</button>";
    }).join("") + '<i class="tab-ink"></i>';
    el.dataset.sig = sig;
    // 新建页签时直接把下划线放到当前位置, 不做从 0 滑入
    const a0 = el.querySelector(".tab.on"), k0 = el.querySelector(".tab-ink");
    if (a0 && k0) {
      k0.style.transition = "none";
      k0.style.left = a0.offsetLeft + "px";
      k0.style.width = a0.offsetWidth + "px";
      requestAnimationFrame(() => { k0.style.transition = ""; });
    }
  } else {
    el.querySelectorAll(".tab").forEach((b) =>
      b.classList.toggle("on", b.dataset.tab === (state.tab || "home")));
  }
  // 下划线移动到当前页签
  const active = el.querySelector(".tab.on");
  const ink = el.querySelector(".tab-ink");
  if (active && ink) {
    ink.style.left = active.offsetLeft + "px";
    ink.style.width = active.offsetWidth + "px";
  }
}

/* 页面切换动画: dir>0 从右侧滑入, dir<0 从左侧滑入 */
function animateView(dir) {
  if (!dir) return;
  const v = $("view");
  v.classList.remove("anim-next", "anim-prev");
  void v.offsetWidth;
  v.classList.add(dir > 0 ? "anim-next" : "anim-prev");
}

function switchTab(key) {
  if (state.root === "mine") return;
  const tabs = tabsForSrc(state.source);
  const cur = tabs.findIndex((t) => t.key === (state.tab || "home"));
  const nxt = tabs.findIndex((t) => t.key === key);
  animateView(nxt >= cur ? 1 : -1);
  state.tab = key;
  renderTabs();
  if (key === "mylists") return loadMyListsView();
  if (key === "history") return loadHistoryView();
  if (state.source === "bilibili" && key === "hot") return loadRecommend({ mode: "hot" }, "热门");
  if (state.source === "bilibili" && key === "short") return loadRecommend({ mode: "short" }, "短视频");
  if (state.source === "bilibili" && key === "bangumi") return loadBiliBangumiView();
  if (state.source === "bilibili" && key === "live") return loadBiliLiveView();
  return loadHome();
}

/* ---------------- 全局翻页(侧滑): 我的 -> 各音源的推荐/歌单/历史 ---------------- */
function pageList() {
  const pages = [{ root: "mine", tab: "mine" }];
  SRC_ORDER.forEach((src) => {
    tabsForSrc(src).forEach((t) => pages.push({ root: "src", src: src, tab: t.key }));
  });
  return pages;
}
function currentPageIndex() {
  if (state.root === "mine") return 0;
  return pageList().findIndex((p) =>
    p.root === "src" && p.src === state.source && p.tab === (state.tab || "home"));
}
function openPage(p, dir) {
  if (!p) return;
  if (dir) animateView(dir);
  if (p.root === "mine") {
    state.root = "mine";
    renderSources();
    renderTabs();
    return loadMineView();
  }
  state.root = "src";
  if (state.source !== p.src) {
    state.source = p.src;
  }
  // 从「我的」滑回音源时 source 可能本就等于目标音源, 这里必须刷新一级导航高亮
  renderSources();
  state.tab = p.tab;
  renderTabs();
  if (p.tab === "mylists") return loadMyListsView();
  if (p.tab === "history") return loadHistoryView();
  if (state.source === "bilibili" && p.tab === "hot") return loadRecommend({ mode: "hot" }, "热门");
  if (state.source === "bilibili" && p.tab === "short") return loadRecommend({ mode: "short" }, "短视频");
  if (state.source === "bilibili" && p.tab === "bangumi") return loadBiliBangumiView();
  if (state.source === "bilibili" && p.tab === "live") return loadBiliLiveView();
  return loadHome();
}
function stepPage(step) {
  const pages = pageList();
  if (!pages.length) return;
  let i = currentPageIndex();
  if (i < 0) i = 0;
  openPage(pages[(i + step + pages.length) % pages.length], step);
}

$("sources").addEventListener("click", (e) => {
  const b = e.target.closest(".chip");
  if (!b) return;
  if (b.dataset.act === "mine") {
    if (state.root === "mine") return;
    animateView(-1);
    state.root = "mine";
    renderSources();
    renderTabs();
    loadMineView();
    return;
  }
  if (b.dataset.src === "mine") return;
  const fromIdx = state.root === "mine" ? -1 : SRC_ORDER.indexOf(state.source);
  const toIdx = SRC_ORDER.indexOf(b.dataset.src);
  animateView(toIdx >= fromIdx ? 1 : -1);
  state.root = "src";
  state.source = b.dataset.src;
  state.tab = "home";
  renderSources();
  renderTabs();
  loadHome();
});
$("tabs").addEventListener("click", (e) => {
  const b = e.target.closest(".tab");
  if (!b || !b.dataset.tab || b.dataset.tab === (state.tab || "home")) return;
  switchTab(b.dataset.tab);
});

$("view").addEventListener("click", (e) => {
  if (consumeSuppress()) return;
  if (e.target.closest("[data-refresh]")) { loadHome(true); return; }
  if (e.target.closest("[data-daily]")) { openDaily(); return; }
  const newCloudBtn = e.target.closest("[data-new-cloud-pl]");
  if (newCloudBtn) { newCloudList(newCloudBtn.dataset.newCloudPl); return; }
  const cpl = e.target.closest(".row[data-cloud-pl]");
  if (cpl) {
    const p = (state.cloudLists || [])[Number(cpl.dataset.cloudPl)];
    if (p) openCloudPlaylist(cpl.dataset.cloudSrc, p);
    return;
  }
  const lr = e.target.closest(".row[data-li]");
  if (lr) { openLocalList(Number(lr.dataset.li)); return; }
  const card = e.target.closest(".card");
  if (card) {
    const sec = state.homeCards[Number(card.dataset.si)];
    if (sec) openCard(sec[1][Number(card.dataset.ci)]);
    return;
  }
  const bhDel = e.target.closest("[data-bili-hist-del]");
  if (bhDel) {
    const idx = Number(bhDel.dataset.biliHistDel);
    const s = state.viewSongs[idx];
    if (s) deleteMobileBiliHistory(s);
    return;
  }
  const cardMore = e.target.closest("[data-card-more]");
  if (cardMore) {
    const idx = Number(cardMore.dataset.cardMore);
    const s = state.viewSongs[idx];
    if (s) openSongMenu(s, () => playView(idx));
    return;
  }
  const cardUp = e.target.closest("[data-card-up]");
  if (cardUp) {
    const idx = Number(cardUp.dataset.cardUp);
    const s = state.viewSongs[idx];
    if (s && s.source === "bilibili") {
      openUpSpacePage({ bvid: s.id, mid: s.extra?.mid, name: s.artist });
    }
    return;
  }
  const row = e.target.closest(".row");
  if (row && row.dataset.i != null) playView(Number(row.dataset.i));
});

let searchCloseTimer = null;
function showSearchPageEl() {
  if (searchCloseTimer) { clearTimeout(searchCloseTimer); searchCloseTimer = null; }
  const sp = $("searchpage");
  sp.style.transition = "";
  sp.style.transform = "";
  sp.style.opacity = "";
  sp.classList.remove("hidden");
}
function closeSearchPage() {
  if (searchCloseTimer) { clearTimeout(searchCloseTimer); searchCloseTimer = null; }
  const sp = $("searchpage");
  if (sp.classList.contains("hidden")) return;
  $("sinput").blur();
  sp.classList.add("hidden");
  sp.style.transition = "";
  sp.style.transform = "";
  sp.style.opacity = "";
  notifyBack();
}

$("search-open").addEventListener("click", () => {
  showSearchPageEl();
  searchRevision++;
  // 每次打开都清空输入与旧结果, 展示搜索记录 + 搜索发现/热点推荐
  $("sinput").value = "";
  state.searchSongs = [];
  renderSearchLanding(false);
  $("sinput").focus();
  notifyBack();
});
$("sback").addEventListener("click", closeSearchPage);
// 搜索页面左滑手势退出搜索(跟手左移 + 释放关闭/回弹)
(function bindSearchSwipeClose() {
  const sp = $("searchpage");
  if (!sp) return;
  let swipe = null;
  const resetStyle = (animate) => {
    sp.style.transition = animate ? "transform .16s ease, opacity .16s ease" : "";
    sp.style.transform = "";
    sp.style.opacity = "";
  };
  sp.addEventListener("touchstart", (e) => {
    if (e.touches.length !== 1 || sp.classList.contains("hidden")) { swipe = null; return; }
    if (e.target.closest("input, textarea")) { swipe = null; return; }
    const t = e.touches[0];
    // 左缘保留给系统/右滑返回手势
    if (t.clientX <= 24) { swipe = null; return; }
    if (searchCloseTimer) { clearTimeout(searchCloseTimer); searchCloseTimer = null; }
    swipe = { x: t.clientX, y: t.clientY, at: Date.now(), dragging: false };
  }, { passive: true });
  sp.addEventListener("touchmove", (e) => {
    if (!swipe) return;
    const t = e.touches[0];
    const dx = t.clientX - swipe.x, dy = t.clientY - swipe.y;
    if (!swipe.dragging) {
      if (Math.abs(dy) > 14 && Math.abs(dy) >= Math.abs(dx)) { swipe = null; return; }
      if (dx < -12 && Math.abs(dx) > Math.abs(dy) * 1.2) {
        swipe.dragging = true;
        $("sinput").blur();
      } else {
        return;
      }
    }
    const shift = Math.min(0, dx);
    sp.style.transition = "none";
    sp.style.transform = "translateX(" + shift + "px)";
    sp.style.opacity = String(Math.max(0.35, 1 + shift / (Math.max(window.innerWidth, 320) * 1.2)));
  }, { passive: true });
  sp.addEventListener("touchend", (e) => {
    const s = swipe;
    swipe = null;
    if (!s) return;
    const t = e.changedTouches[0];
    const dx = t.clientX - s.x, dy = Math.abs(t.clientY - s.y);
    const dt = Date.now() - s.at;
    const shouldClose = (dx <= -55 && Math.abs(dx) > dy * 1.2 && dt < 1000) ||
      (s.dragging && dx <= -window.innerWidth * 0.28);
    if (shouldClose) {
      sp.style.transition = "transform .16s ease, opacity .16s ease";
      sp.style.transform = "translateX(-100%)";
      sp.style.opacity = "0";
      searchCloseTimer = setTimeout(closeSearchPage, 160);
    } else if (s.dragging) {
      resetStyle(true);
    }
  }, { passive: true });
  sp.addEventListener("touchcancel", () => {
    const wasDragging = !!(swipe && swipe.dragging);
    swipe = null;
    if (wasDragging) resetStyle(true);
  }, { passive: true });
  // 触摸板/外接鼠标横向左滑同样支持退出搜索
  let wheelLockUntil = 0;
  sp.addEventListener("wheel", (e) => {
    if (sp.classList.contains("hidden")) return;
    if (e.deltaX <= 38 || Math.abs(e.deltaX) <= Math.abs(e.deltaY) * 1.5) return;
    const now = Date.now();
    if (now < wheelLockUntil) return;
    wheelLockUntil = now + 450;
    closeSearchPage();
  }, { passive: true });
})();
$("sinput").addEventListener("keydown", (e) => {
  if (e.key === "Enter") doSearch($("sinput").value);
});
$("sresults").addEventListener("click", (e) => {
  if (consumeSuppress()) return;
  if (e.target.closest("#hist-clear")) {
    saveHistory([]);
    const old = $("sh-hist-wrap");
    if (old) old.outerHTML = renderHistory();
    else $("sresults").innerHTML = renderHistory();
    return;
  }
  if (e.target.closest("#sh-disc-ref") || e.target.closest("#sh-hot-ref")) {
    delete mobileHotCache[state.source];
    renderSearchLanding(true);
    return;
  }
  const kwBtn = e.target.closest(".sh-chip, .sh-hot-item");
  if (kwBtn && kwBtn.dataset.kw) {
    doSearch(kwBtn.dataset.kw, state.source);
    return;
  }
  const hb = e.target.closest(".hist-row");
  if (hb) {
    const h = loadHistory()[Number(hb.dataset.hi)];
    if (h) doSearch(h.kw, h.source);
    return;
  }
  const row = e.target.closest(".row");
  if (!row) return;
  const idx = Number(row.dataset.i);
  const picked = state.searchSongs[idx];
  $("sinput")?.blur();
  playFrom(state.searchSongs, idx);
  if (!isVideoSong(picked)) closeSearchPage();
});

$("ptoggle").addEventListener("click", window.mhTogglePlay);
$("pprev").addEventListener("click", () => playStep(-1));
$("pnext").addEventListener("click", () => playStep(1));
$("pqueue").addEventListener("click", openQueue);
$("sheet-close").addEventListener("click", () => {
  $("sheet").classList.add("hidden");
  notifyBack();
});
$("sheet-tabs")?.addEventListener("click", (e) => {
  const btn = e.target.closest(".sheet-tab");
  if (!btn) return;
  state.sheetTab = btn.dataset.tab || "queue";
  renderQueueSheet();
});
$("queue-list").addEventListener("click", (e) => {
  if (consumeSuppress()) return;
  const row = e.target.closest(".row");
  if (!row) return;
  const idx = Number(row.dataset.i);
  if (state.sheetTab === "live" && Array.isArray(state.liveQueue) && state.liveQueue[idx]) {
    $("sheet").classList.add("hidden");
    playMobileLiveAt(idx);
    return;
  }
  playAt(idx);
});

$("menu-close").addEventListener("click", closeMenu);
$("menu-body").addEventListener("click", (e) => {
  const b = e.target.closest(".menu-item");
  if (!b) return;
  const idx = b.dataset.mi;
  const isCancel = b.dataset.cancel != null || idx == null;
  closeMenu(!isCancel);
  if (isCancel) return;
  const fn = menuActions[Number(idx)];
  if (fn) fn();
});
// 关闭非输入区域的系统默认长按菜单(保留文本框与可复制正文的原生粘贴/复制菜单)
document.addEventListener("contextmenu", (e) => {
  const t = e.target;
  if (t && t.closest && t.closest('input:not([type="range"]):not([type="checkbox"]):not([type="radio"]):not([type="button"]):not([type="submit"]), textarea, [contenteditable="true"], .mb-cmt-msg, .up-hero-sign, .vd-desc, .vd-bg-detail-text, .room-msg span')) {
    return;
  }
  e.preventDefault();
});

bindLongPress($("view"), (el) => {
  if (el.classList.contains("card")) {
    const sec = state.homeCards[Number(el.dataset.si)];
    const card = sec && sec[1][Number(el.dataset.ci)];
    return card ? { card: card } : null;
  }
  if (el.dataset.li != null) {
    const p = (state.mineLists || [])[Number(el.dataset.li)];
    return p ? { local: p } : null;
  }
  if (el.dataset.cloudPl != null) {
    const p = (state.cloudLists || [])[Number(el.dataset.cloudPl)];
    return p ? { cloud: { src: el.dataset.cloudSrc, pl: p } } : null;
  }
  const i = Number(el.dataset.i);
  const s = state.viewSongs[i];
  return s ? { song: s, play: () => playView(i) } : null;
});
bindLongPress($("sresults"), (el) => {
  const i = Number(el.dataset.i);
  const s = state.searchSongs[i];
  if (!s) return null;
  return { song: s, play: () => {
    $("sinput")?.blur();
    playFrom(state.searchSongs, i);
    if (!isVideoSong(s)) closeSearchPage();
  } };
});
bindLongPress($("queue-list"), (el) => {
  const i = Number(el.dataset.i);
  const s = state.queue[i];
  return s ? { song: s, play: () => playAt(i) } : null;
});

/* ---------------- 我的歌单: 长按空白处新建 ---------------- */
let mineLpTimer = null, mineLpStart = null, mineLpMoved = false;
$("view").addEventListener("touchstart", (e) => {
  if (e.touches.length !== 1) return;
  if (!(state.view && state.view.type === "mine")) return;
  if (!e.target.closest("[data-mine]")) return;
  if (e.target.closest(".row, .card")) return;
  const t = e.touches[0];
  mineLpStart = { x: t.clientX, y: t.clientY };
  mineLpMoved = false;
  if (mineLpTimer) clearTimeout(mineLpTimer);
  mineLpTimer = setTimeout(() => {
    mineLpTimer = null;
    if (mineLpMoved) return;
    suppressNextClick();
    openMineCreateMenu();
  }, 550);
}, { passive: true });
$("view").addEventListener("touchmove", (e) => {
  if (!mineLpTimer || !mineLpStart) return;
  const t = e.touches[0];
  if (Math.abs(t.clientX - mineLpStart.x) > 10 || Math.abs(t.clientY - mineLpStart.y) > 10) {
    mineLpMoved = true;
    clearTimeout(mineLpTimer);
    mineLpTimer = null;
  }
}, { passive: true });
["touchend", "touchcancel"].forEach((ev) =>
  $("view").addEventListener(ev, () => {
    if (mineLpTimer) { clearTimeout(mineLpTimer); mineLpTimer = null; }
  }, { passive: true }));

/* ---------------- 左右滑动: 全局翻页(我的/各音源页签, 跟手滑动 + 释放切页/回弹动画) ---------------- */
let swipeFrom = null;
let viewSwipeTimer = null;
function resetViewSwipeStyle(animate) {
  const v = $("view");
  if (!v) return;
  v.style.transition = animate ? "transform .18s cubic-bezier(.22,.82,.32,1), opacity .18s ease" : "";
  v.style.transform = "";
  v.style.opacity = "";
  if (animate) {
    setTimeout(() => { if (!swipeFrom) v.style.transition = ""; }, 200);
  }
}
document.addEventListener("touchstart", (e) => {
  if (e.touches.length !== 1 || hasOpenLayer()) { swipeFrom = null; return; }
  const t = e.touches[0];
  // 左缘交给返回手势; 顶部导航与播放条自身可横向滚动/操作, 不参与翻页
  if (t.clientX <= 24) { swipeFrom = null; return; }
  if (e.target.closest("#sources, #tabs, #player, #top, .blive-areas, input, textarea")) {
    swipeFrom = null;
    return;
  }
  if (viewSwipeTimer) { clearTimeout(viewSwipeTimer); viewSwipeTimer = null; }
  const v = $("view");
  if (v) {
    v.classList.remove("anim-next", "anim-prev");
    v.style.transition = "";
    v.style.transform = "";
    v.style.opacity = "";
  }
  swipeFrom = { x: t.clientX, y: t.clientY, at: Date.now(), horizontal: false };
}, { passive: true });
document.addEventListener("touchmove", (e) => {
  if (!swipeFrom) return;
  const t = e.touches[0];
  const dx = t.clientX - swipeFrom.x, dy = t.clientY - swipeFrom.y;
  if (!swipeFrom.horizontal) {
    if (Math.abs(dy) > 14 && Math.abs(dy) >= Math.abs(dx)) { swipeFrom = null; return; }
    if (Math.abs(dx) > 12 && Math.abs(dx) > Math.abs(dy) * 1.2) {
      swipeFrom.horizontal = true;
    } else {
      return;
    }
  }
  const v = $("view");
  if (!v) return;
  const w = Math.max(window.innerWidth, 320);
  v.style.transition = "none";
  v.style.transform = "translate3d(" + dx + "px, 0, 0)";
  v.style.opacity = String(Math.max(0.35, 1 - Math.abs(dx) / (w * 1.2)));
}, { passive: true });
document.addEventListener("touchend", (e) => {
  const s = swipeFrom;
  swipeFrom = null;
  if (!s || !s.horizontal) return;
  const t = e.changedTouches[0];
  const dx = t.clientX - s.x;
  const dy = Math.abs(t.clientY - s.y);
  const dt = Date.now() - s.at;
  const w = Math.max(window.innerWidth, 320);
  const commit = (Math.abs(dx) >= 55 && Math.abs(dx) > dy * 1.15 && dt < 1000) ||
    Math.abs(dx) >= w * 0.26;
  const v = $("view");
  if (commit && v) {
    const dir = dx < 0 ? 1 : -1;
    v.style.transition = "transform .15s ease, opacity .15s ease";
    v.style.transform = "translate3d(" + (dir > 0 ? "-100%" : "100%") + ", 0, 0)";
    v.style.opacity = "0";
    viewSwipeTimer = setTimeout(() => {
      viewSwipeTimer = null;
      v.style.transition = "";
      v.style.transform = "";
      v.style.opacity = "";
      stepPage(dir);
    }, 150);
  } else {
    resetViewSwipeStyle(true);
  }
}, { passive: true });
document.addEventListener("touchcancel", () => {
  const wasH = !!(swipeFrom && swipeFrom.horizontal);
  swipeFrom = null;
  if (wasH) resetViewSwipeStyle(true);
}, { passive: true });

/* ---------------- 触底自动在下方追加更多(不跳回顶部, 无滚动条时继续滚轮/上滑也可触发) ---------------- */
function isPageAtBottom(threshold = 280) {
  const scrollH = Math.max(document.documentElement.scrollHeight || 0,
    document.body ? document.body.scrollHeight : 0);
  // 无滚动条时 scrollH <= innerHeight，同样视为已在底部
  return pageScrollTop() + window.innerHeight >= scrollH - threshold;
}
let loadMoreCooldownUntil = 0;
function tryLoadMorePage() {
  if (hasOpenLayer() || !canLoadMoreView()) return;
  const now = Date.now();
  if (now < loadMoreCooldownUntil) return;
  loadMoreCooldownUntil = now + 260;
  loadMoreCurrentView();
}
window.addEventListener("scroll", () => {
  saveMobBiliScroll();
  if (isPageAtBottom(280)) tryLoadMorePage();
}, { passive: true });
window.addEventListener("wheel", (e) => {
  if (e.deltaY <= 0 || Math.abs(e.deltaY) < Math.abs(e.deltaX)) return;
  if (isPageAtBottom(280)) tryLoadMorePage();
}, { passive: true });
let pullUpFrom = null;
document.addEventListener("touchstart", (e) => {
  if (e.touches.length !== 1 || hasOpenLayer() || !canLoadMoreView()) { pullUpFrom = null; return; }
  if (e.target.closest("#sources, #tabs, #player, #top, .blive-areas, input, textarea")) { pullUpFrom = null; return; }
  const t = e.touches[0];
  pullUpFrom = { x: t.clientX, y: t.clientY, at: Date.now(), atBottom: isPageAtBottom(280) };
}, { passive: true });
document.addEventListener("touchend", (e) => {
  const s = pullUpFrom;
  pullUpFrom = null;
  if (!s || Date.now() - s.at > 1000) return;
  const t = e.changedTouches[0];
  const dx = t.clientX - s.x, dy = t.clientY - s.y;
  if (dy <= -40 && Math.abs(dy) > Math.abs(dx) * 1.2 && (s.atBottom || isPageAtBottom(280))) {
    tryLoadMorePage();
  }
}, { passive: true });
document.addEventListener("touchcancel", () => { pullUpFrom = null; }, { passive: true });
$("view").addEventListener("click", (e) => {
  if (e.target.closest("#list-foot")) loadMoreCurrentView();
});

/* 进度条: 点击或拖动都可跳转 */
function seekToX(clientX, commit = true) {
  if (window.WatchRoom?.isMember() && !WatchRoom.canControl()) return;
  const d = audio.duration;
  if (!d) return;
  const r = $("pbar").getBoundingClientRect();
  const ratio = Math.min(1, Math.max(0, (clientX - r.left) / r.width));
  if (commit) window.mhSeekAt(ratio * d);
  $("pfill").style.width = ratio * 100 + "%";
  $("ptcur").textContent = fmt(ratio * d);
  return ratio * d;
}
let seekDragging = false;
let pendingBarSeek = null;
$("pbar").addEventListener("touchstart", (e) => {
  if (window.BiliLive?.isActive?.()) return;
  if (!audio.src || !audio.duration || (window.WatchRoom?.isMember() && !WatchRoom.canControl())) return;
  seekDragging = true;
  pendingBarSeek = seekToX(e.touches[0].clientX, !window.WatchRoom?.active);
  e.preventDefault();
}, { passive: false });
document.addEventListener("touchmove", (e) => {
  if (!seekDragging) return;
  pendingBarSeek = seekToX(e.touches[0].clientX, !window.WatchRoom?.active);
  e.preventDefault();
}, { passive: false });
["touchend", "touchcancel"].forEach((ev) =>
  document.addEventListener(ev, () => {
    if (!seekDragging) return;
    seekDragging = false;
    if (ev === "touchend" && window.WatchRoom?.active && Number.isFinite(pendingBarSeek)) window.mhSeekAt(pendingBarSeek);
    pendingBarSeek = null;
    savePlayerState(true);
  }, { passive: true }));
$("pbar").addEventListener("click", (e) => {
  if (window.BiliLive?.isActive?.()) return;
  if (!audio.duration) return;
  seekToX(e.clientX);
});

let audioStallTimer = null;
let audioAutoRetryAt = 0;
function clearAudioStallTimer() {
  if (audioStallTimer) {
    clearTimeout(audioStallTimer);
    audioStallTimer = null;
  }
}
function autoRecoverBackgroundAudio(reason) {
  if (window.WatchRoom?.active || !audio.src) return false;
  if (navigator.onLine === false) return false;
  const now = Date.now();
  if (now - audioAutoRetryAt < 10000) return false;
  audioAutoRetryAt = now;
  const s = state.queue[state.index];
  if (!s) return false;
  const pos = audio.currentTime || lastPosition || 0;
  resumePending = { time: pos };
  reloadStream = true;
  resumeAudio();
  return true;
}

audio.addEventListener("play", () => { state.playing = true; setToggleIcon(); pushMedia(true); });
audio.addEventListener("playing", () => { clearAudioStallTimer(); reloadStream = false; setToggleIcon(); pushMedia(true); });
audio.addEventListener("canplay", () => { clearAudioStallTimer(); });
audio.addEventListener("pause", () => { clearAudioStallTimer(); state.playing = false; setToggleIcon(); savePlayerState(true); pushMedia(true); });
audio.addEventListener("timeupdate", () => {
  const t = audio.currentTime || 0;
  if (!audio.error && !resumePending && t > 0) {
    if (Math.abs(t - lastPosition) > 0.15) clearAudioStallTimer();
    lastPosition = t;
  }
  paintPlaybackTime();
  syncKaraoke();
  savePlayerState();
  pushMedia();
});
audio.addEventListener("ended", () => { clearAudioStallTimer(); if (!window.WatchRoom?.active && !audio.error && audio.ended) playStep(1); });
function markStreamInterrupted() {
  if (!audio.src) return;
  reloadStream = true;
  setToggleIcon();
  pushMedia(true);
}
window.addEventListener("offline", markStreamInterrupted);
audio.addEventListener("stalled", () => {
  if (window.WatchRoom?.active || audio.paused || !audio.src) return;
  if (audio.readyState >= audio.HAVE_FUTURE_DATA) return;
  if (audioStallTimer) return;
  // 防抖 7s: 避免经典模式首播并发加载/网络瞬时抖动误判停播并撤掉系统媒体通知
  audioStallTimer = setTimeout(() => {
    audioStallTimer = null;
    if (window.WatchRoom?.active || audio.paused || !audio.src) return;
    if (audio.readyState >= audio.HAVE_FUTURE_DATA) return;
    if (!autoRecoverBackgroundAudio("stalled")) markStreamInterrupted();
  }, 7000);
});
audio.addEventListener("error", () => {
  clearAudioStallTimer();
  if (!audio.error || !audio.src || window.WatchRoom?.active) return;
  if (autoRecoverBackgroundAudio("error")) return;
  markStreamInterrupted();
  toast("音频加载失败，网络恢复后可点播放重试");
});
/* 播放模式: 播放器上的模式按钮循环切换 */
const MODE_ORDER = ["loop", "order", "single", "shuffle"];
const MODE_NAME = { loop: "列表循环", order: "顺序播放", single: "单曲循环", shuffle: "随机播放" };
const MODE_ICON = { loop: "↻", order: "→", single: "↻1", shuffle: "⇄" };
function setModeIcon() {
  const b = $("pmode");
  if (!b) return;
  b.textContent = MODE_ICON[state.mode] || "↻";
  b.classList.toggle("alt", state.mode !== "loop");
}
function cycleMode() {
  state.mode = MODE_ORDER[(MODE_ORDER.indexOf(state.mode) + 1) % MODE_ORDER.length];
  setModeIcon();
  toast(MODE_NAME[state.mode], 1200);
}
$("pmode").addEventListener("click", cycleMode);
setModeIcon();

/* ---------------- 返回 / 侧滑手势 ---------------- */
const BACK_LAYERS = [
  ["watch-room-panel", () => window.WatchRoom?.closePanel()],
  ["video-settings-mask", () => closeVideoSettings()],
  ["vd-parts-mask", () => closeVdPartsPanel()],
  ["vd-bangumi-mask", () => closeBangumiDetailPanel()],
  ["mb-coin-mask", () => closeMobileCoinPanel()],
  ["mb-cmt-mask", () => closeMobileCmtPanel()],
  ["mb-rel-mask", () => closeMobileRelPanel()],
  ["settingspage", closeMobileSettings],
  ["inputsheet", () => closeInput()],
  ["menu", () => closeMenu()],
  ["loginpage", () => closeLogin()],
  ["up-space-page", () => closeUpSpacePage()],
  ["videopage", () => handleVideoBack()],
  ["karaokepage", () => closeKaraoke()],
  ["searchpage", closeSearchPage],
  ["sheet", () => $("sheet").classList.add("hidden")],
];
function hasOpenLayer() {
  if (window.BiliLive?.isOpen?.()) return true;
  return BACK_LAYERS.some(([id]) => !$(id).classList.contains("hidden"));
}
// 通知原生: 有可返回的内容时才拦截系统返回键, 否则交还给系统退出应用
function notifyBack() {
  const canBack = hasOpenLayer() || !!(state.view && state.view.type !== "home");
  const native = window.MHNative;
  if (native && native.setBackAvailable) {
    try { native.setBackAvailable(canBack); } catch (e) {}
  }
}
// 原生返回键/侧滑系统手势都会调到这个函数
let lastMhBackAt = 0;
window.mhBack = function () {
  lastMhBackAt = Date.now();
  if (window.WatchRoom?.closeUpdateModal?.()) return true;
  if (window.MusicHubControls?.closeConfirm?.()) return true;
  if (!$("watch-room-panel").classList.contains("hidden")) {
    window.WatchRoom?.closePanel();
    notifyBack();
    return true;
  }
  if (window.BiliLive?.handleBack?.()) {
    notifyBack();
    return true;
  }
  if (closeSelect(true)) return true;
  if (videoLocked && !videoPage.classList.contains("hidden")) {
    showVideoControls();
    toast("屏幕已锁定，请点击左侧锁图标解锁", 1400);
    return true;
  }
  for (const [id, close] of [
    ["video-settings-mask", closeVideoSettings],
    ["vd-parts-mask", closeVdPartsPanel],
    ["vd-bangumi-mask", closeBangumiDetailPanel],
    ["mb-coin-mask", closeMobileCoinPanel],
    ["mb-cmt-mask", closeMobileCmtPanel],
    ["mb-rel-mask", closeMobileRelPanel],
  ]) {
    if (!$(id).classList.contains("hidden")) {
      close();
      notifyBack();
      return true;
    }
  }
  if (isVideoFullscreen() && $("watch-room-panel").classList.contains("hidden")) {
    exitVideoFullscreen();
    return true;
  }
  for (const [id, close] of BACK_LAYERS) {
    if (!$(id).classList.contains("hidden")) {
      close();
      notifyBack();
      return true;
    }
  }
  if (state.root === "mine") {
    // 我的: 歌单详情先回到我的歌单列表, 列表页再返回则回到当前音源推荐
    if (state.view && state.view.type === "localpl") {
      loadMineView();
      return true;
    }
    state.root = "src";
    state.tab = "home";
    renderSources();
    renderTabs();
    loadHome();
    return true;
  }
  if (state.view && state.view.type === "cloudpl") {
    loadMylistsOf(state.view.src, { type: "mylists", src: state.view.src });
    return true;
  }
  if (state.view && state.view.type === "bangumi_ep") {
    loadBiliBangumiView();
    return true;
  }
  if (state.view && state.view.type !== "home") {
    loadHome();
    return true;
  }
  return false;
};
// 手动侧滑: 左缘右滑返回(三键导航或个别机型系统未接管时生效)
let edgeX = null, edgeY = 0, edgeAt = 0;
document.addEventListener("touchstart", (e) => {
  if (e.touches.length !== 1) { edgeX = null; return; }
  const t = e.touches[0];
  edgeX = t.clientX <= 24 ? t.clientX : null;
  edgeY = t.clientY;
  edgeAt = Date.now();
}, { passive: true });
document.addEventListener("touchend", (e) => {
  if (edgeX == null) return;
  const t = e.changedTouches[0];
  const dx = t.clientX - edgeX;
  const dy = Math.abs(t.clientY - edgeY);
  const ok = dx > 60 && dy < dx * 0.6 && Date.now() - edgeAt < 700;
  edgeX = null;
  if (ok && (Date.now() - lastMhBackAt) >= 450) window.mhBack();
}, { passive: true });
document.addEventListener("touchcancel", () => { edgeX = null; }, { passive: true });

/* ---------------- 视频画面(B站/抖音) ---------------- */
const vid = $("vid");
const videoPage = $("videopage");
const videoFullscreenRoot = $("video-fullscreen-root");
const videoFullscreenButton = $("video-fullscreen");
let videoTimer = null;
let videoQuality = null;
let videoParts = [];
let videoPartsMeta = { kind: "parts", title: "分P选集" };
let videoScrubbing = false;
let videoControlsTimer = null;
let nativeVideoFullscreen = false;
let changingVideoFullscreen = false;
let videoLocked = false;
let videoLayoutMode = "vertical";  // "vertical"(默认竖屏沉浸) | "detail"(经典模式)
let userPreferredVideoLayout = "vertical";
let vdActiveTab = "intro";         // detail 模式子标签: "intro" | "cmt"
let videoBackStack = [];           // 视频页返回栈: { type: "up-space" } | { type: "video", ... }
let videoFromInternalNav = false;
let androidAppVisible = true;
let videoInBackground = false;
let deferredVideoSongKey = "";
let deferredDetailRefresh = false;
const danmakuLayer = $("video-danmaku");
const danmakuForm = $("video-danmaku-form");
const danmakuInput = $("video-danmaku-input");
const danmakuToggle = $("video-danmaku-toggle");
const videoDanmaku = {song: null, request: null, items: [], index: 0, time: -1, mode: "full", scrollLanes: [], fixedLanes: {}};

function resetVideoDanmaku() {
  videoDanmaku.time = -1;
  videoDanmaku.scrollLanes = [];
  videoDanmaku.fixedLanes = {};
  danmakuLayer.replaceChildren();
}
function applyVideoDanmakuMode() {
  const label = {full: "全屏", half: "半屏", off: "关闭"}[videoDanmaku.mode];
  const badgeText = {full: "✓", half: "半", off: "✕"}[videoDanmaku.mode];
  const isOff = videoDanmaku.mode === "off";
  for (const btn of [danmakuToggle, $("video-fs-dm-toggle"), $("vd-dm-toggle")]) {
    if (!btn) continue;
    btn.setAttribute("aria-label", "弹幕显示：" + label + "，点击切换");
    btn.setAttribute("aria-pressed", String(!isOff));
  }
  for (const id of ["video-dm-badge", "video-fs-dm-badge", "vd-dm-badge"]) {
    const b = $(id);
    if (b) {
      b.textContent = badgeText;
      b.classList.toggle("off", isOff);
    }
  }
  const areaWrap = $("vs-dm-area-chips");
  if (areaWrap) {
    for (const c of areaWrap.querySelectorAll("[data-dm-area]")) {
      c.classList.toggle("active", c.dataset.dmArea === videoDanmaku.mode);
    }
  }
  resetVideoDanmaku();
}
function syncDanmakuControlsVisibility(song) {
  const isBili = song?.source === "bilibili";
  danmakuForm.classList.toggle("hidden", !isBili);
  $("vd-dm-form")?.classList.toggle("hidden", !isBili);
  $("video-fs-dm-toggle")?.classList.toggle("hidden", !isBili);
  $("video-fs-dm-set")?.classList.toggle("hidden", !isBili);
  $("vs-grp-danmaku")?.classList.toggle("hidden", !isBili);
}
async function loadVideoDanmaku(song) {
  if (videoDanmaku.song === song) return;
  videoDanmaku.request?.abort();
  videoDanmaku.song = song;
  videoDanmaku.items = [];
  videoDanmaku.index = 0;
  resetVideoDanmaku();
  danmakuInput.value = "";
  danmakuForm.classList.remove("has-text");
  if ($("vd-dm-input")) $("vd-dm-input").value = "";
  $("vd-dm-form")?.classList.remove("has-text");
  syncDanmakuControlsVisibility(song);
  if (song?.source !== "bilibili") return;
  const request = new AbortController();
  videoDanmaku.request = request;
  const room = window.WatchRoom;
  const params = new URLSearchParams({id: song.id, extra: JSON.stringify(song.extra || {})});
  const url = room?.isMember() ? room.metadata("danmaku", song) : "/api/bili/danmaku?" + params;
  try {
    const result = await api(url, {signal: request.signal});
    if (!request.signal.aborted && Array.isArray(result.danmaku)) {
      videoDanmaku.items = result.danmaku;
      videoDanmaku.time = -1;
    }
  } catch (error) {}
}
let _mobileDmMeasureCtx = null;
let _mobileDmMeasureFont = "";
function measureMobileDmWidth(text, fontPx) {
  const s = String(text || "");
  if (!s) return 0;
  try {
    if (!_mobileDmMeasureCtx) {
      const cv = document.createElement("canvas");
      _mobileDmMeasureCtx = cv.getContext("2d");
    }
    if (_mobileDmMeasureCtx) {
      const f = "600 " + fontPx + "px sans-serif";
      if (_mobileDmMeasureFont !== f) {
        _mobileDmMeasureCtx.font = f;
        _mobileDmMeasureFont = f;
      }
      return Math.ceil(_mobileDmMeasureCtx.measureText(s).width) + 6;
    }
  } catch (e) {}
  return Math.ceil(s.length * fontPx * 0.9) + 6;
}
function showVideoDanmaku(item, ctx) {
  const curCount = ctx ? ctx.count : danmakuLayer.childElementCount;
  if (videoDanmaku.mode === "off" || videoInBackground || curCount >= 24) return false;
  const width = ctx ? ctx.width : danmakuLayer.clientWidth;
  const height = ctx ? ctx.height : danmakuLayer.clientHeight;
  const laneHeight = 22;
  const available = Math.floor(height / laneHeight);
  const lanes = Math.min(12, videoDanmaku.mode === "half" ? Math.floor(available / 2) : available);
  if (!width || !lanes) return false;
  const nowMs = ctx ? ctx.nowMs : performance.now();
  const scrollLanes = videoDanmaku.scrollLanes;
  if (scrollLanes.length < lanes) {
    while (scrollLanes.length < lanes) scrollLanes.push(0);
  }
  const fixedLanes = videoDanmaku.fixedLanes;
  const scrolling = item.mode !== 4 && item.mode !== 5;
  const fs = Math.min(18, Math.max(13, (item.size || 25) * .7));
  let lane = -1;
  if (!scrolling) {
    const key = item.mode === 4 ? "bottom" : "top";
    const fmap = fixedLanes[key] || (fixedLanes[key] = {});
    if (item.mode === 4) {
      for (let i = lanes - 1; i >= 0; i--) {
        if ((fmap[i] || 0) <= nowMs) { lane = i; break; }
      }
    } else {
      for (let i = 0; i < lanes; i++) {
        if ((fmap[i] || 0) <= nowMs) { lane = i; break; }
      }
    }
    if (lane < 0) return false;
    const until = nowMs + 4000;
    fmap[lane] = until;
    scrollLanes[lane] = Math.max(scrollLanes[lane] || 0, until);
  } else {
    for (let i = 0; i < lanes; i++) {
      if ((scrollLanes[i] || 0) <= nowMs) { lane = i; break; }
    }
    if (lane < 0) return false;
  }
  const element = document.createElement("div");
  element.className = "video-danmaku-item";
  element.textContent = item.text;
  element.dataset.lane = lane;
  element.style.top = lane * laneHeight + "px";
  element.style.color = "#" + ((Number(item.color ?? 16777215) >>> 0) & 0xffffff).toString(16).padStart(6, "0");
  element.style.fontSize = fs + "px";
  element.onanimationend = () => element.remove();
  if (!scrolling) {
    element.style.insetInline = "0";
    element.style.textAlign = "center";
  } else {
    const tw = measureMobileDmWidth(item.text, fs);
    const distance = width + tw;
    scrollLanes[lane] = nowMs + (tw + 14) * 9;
    element.classList.add("scrolling");
    element.style.setProperty("--danmaku-travel", -distance + "px");
    element.style.animationDuration = distance * 9 + "ms";
  }
  (ctx ? ctx.frag : danmakuLayer).appendChild(element);
  return true;
}
function tickVideoDanmaku() {
  const {items, time, mode} = videoDanmaku;
  if (!items.length || mode === "off" || videoInBackground || audio.paused || audio.seeking) return;
  const now = audio.currentTime;
  if (time < 0 || now < time || now - time > 1.5) {
    resetVideoDanmaku();
    let first = 0;
    let end = items.length;
    while (first < end) {
      const middle = Math.floor((first + end) / 2);
      if (items[middle].time < Math.max(0, now - .25)) first = middle + 1;
      else end = middle;
    }
    videoDanmaku.index = first;
  }
  videoDanmaku.time = now;
  const width = danmakuLayer.clientWidth;
  const height = danmakuLayer.clientHeight;
  if (!width || !height) return;
  const ctx = {
    width, height,
    nowMs: performance.now(),
    frag: document.createDocumentFragment(),
    count: danmakuLayer.childElementCount,
  };
  let displayed = 0;
  while (videoDanmaku.index < items.length && items[videoDanmaku.index].time <= now) {
    const item = items[videoDanmaku.index++];
    if (displayed++ < 8 && showVideoDanmaku(item, ctx)) ctx.count++;
  }
  if (ctx.frag.childNodes.length) danmakuLayer.appendChild(ctx.frag);
}
function cycleVideoDanmakuMode() {
  const next = {full: "half", half: "off", off: "full"};
  videoDanmaku.mode = next[videoDanmaku.mode];
  applyVideoDanmakuMode();
  toast("弹幕：" + {full: "全屏", half: "半屏", off: "关闭"}[videoDanmaku.mode], 900);
}
danmakuToggle.onclick = cycleVideoDanmakuMode;
$("video-fs-dm-toggle")?.addEventListener("click", cycleVideoDanmakuMode);
$("vd-dm-toggle")?.addEventListener("click", cycleVideoDanmakuMode);
danmakuInput.addEventListener("input", () => {
  danmakuForm.classList.toggle("has-text", !!danmakuInput.value.trim());
});
$("vd-dm-input")?.addEventListener("input", () => {
  $("vd-dm-form")?.classList.toggle("has-text", !!$("vd-dm-input").value.trim());
});
async function submitVideoDanmaku(inputEl, button, formEl) {
  const song = videoDanmaku.song;
  const message = inputEl.value.trim();
  if (!song || !message || button.disabled) return;
  const mode = Number($("video-danmaku-mode").value);
  const color = Number($("video-danmaku-color").value);
  const progress = audio.currentTime;
  button.disabled = true;
  try {
    const result = await api("/api/bili/send_dm", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({id: song.id, extra: song.extra || {}, text: message, mode, color,
        fontsize: 25, progress, length: Math.floor(audio.duration || 0)}),
    });
    if (!result.ok) throw new Error(result.error || "弹幕发送失败");
    if (videoDanmaku.song === song) {
      if (inputEl.value.trim() === message) {
        inputEl.value = "";
        formEl?.classList.remove("has-text");
      }
      showVideoDanmaku({text: message, mode, color, size: 25});
    }
    toast("弹幕已发送");
  } catch (error) {
    toast(error.message || "弹幕发送失败");
  } finally {
    button.disabled = false;
  }
}
danmakuForm.onsubmit = (event) => {
  event.preventDefault();
  submitVideoDanmaku(danmakuInput, $("video-danmaku-send"), danmakuForm);
};
$("vd-dm-form")?.addEventListener("submit", (event) => {
  event.preventDefault();
  submitVideoDanmaku($("vd-dm-input"), $("vd-dm-send"), $("vd-dm-form"));
});
audio.addEventListener("seeking", resetVideoDanmaku);
applyVideoDanmakuMode();

function isVideoFullscreen() {
  return nativeVideoFullscreen || document.fullscreenElement === videoFullscreenRoot;
}
function hasVideoSubPanelOpen() {
  return ["video-settings-mask", "vd-parts-mask", "vd-bangumi-mask", "mb-coin-mask", "mb-cmt-mask", "mb-rel-mask"]
    .some((id) => $(id) && !$(id).classList.contains("hidden"));
}
function showVideoControls() {
  clearTimeout(videoControlsTimer);
  videoPage.classList.remove("video-controls-hidden");
  if (videoPage.classList.contains("hidden")) return;
  if (videoLocked) {
    videoControlsTimer = setTimeout(() => {
      if (videoLocked) videoPage.classList.add("video-controls-hidden");
    }, 3500);
    return;
  }
  if (!isVideoFullscreen() || !isAudioPlaying()) return;
  videoControlsTimer = setTimeout(() => {
    if (videoScrubbing || hasVideoSubPanelOpen() || document.activeElement === danmakuInput || videoPage.querySelector(".set-select.open")) {
      showVideoControls();
    } else if ($("watch-room-panel").classList.contains("hidden")) {
      videoPage.classList.add("video-controls-hidden");
    }
  }, 5000);
}
function syncVideoFullscreen() {
  const expanded = isVideoFullscreen();
  const label = expanded ? "退出全屏" : "全屏";
  videoPage.classList.toggle("video-fs", expanded);
  videoFullscreenButton.setAttribute("aria-pressed", String(expanded));
  videoFullscreenButton.setAttribute("aria-label", label);
  videoFullscreenButton.title = label;
  danmakuInput.placeholder = expanded ? "发个友善的弹幕见证当下" : "发弹幕";
  try { window.MHNative?.setVideoLandscape?.(expanded); } catch (e) {}
  try {
    if (expanded) screen.orientation?.lock?.("landscape")?.catch?.(() => {});
    else screen.orientation?.unlock?.();
  } catch (e) {}
  updateVideoVisibility();
  showVideoControls();
}
function updateVideoVisibility() {
  const nativeFullscreen = !!window.MHNative && isVideoFullscreen();
  const background = !androidAppVisible || (document.hidden && !nativeFullscreen);
  if (videoInBackground === background) return;
  videoInBackground = background;
  resetVideoDanmaku();
  if (background) {
    vid.pause();
    if (isAudioPlaying()) pushMedia(true);
  } else if (!videoPage.classList.contains("hidden")) {
    const cur = state.queue[state.index];
    if (cur && isVideoSong(cur)) {
      const url = videoUrl(cur);
      if (vid.getAttribute("src") !== url || deferredVideoSongKey) {
        deferredVideoSongKey = "";
        vid.src = url;
        loadVideoOptions(cur);
      }
      if (deferredDetailRefresh) {
        deferredDetailRefresh = false;
        loadVideoDanmaku(cur);
        if (videoLayoutMode === "detail" && cur.source === "bilibili") {
          if (vdActiveTab === "cmt") mbLoadComments(false);
          else mbLoadRelated(false);
        }
      }
    }
  }
  if (window.WatchRoom?.active) WatchRoom.updateVideoVisibility(vid, !background);
  else if (!background && !videoPage.classList.contains("hidden")) syncVideo();
}

window.mhSetAppVisible = (visible) => {
  androidAppVisible = visible;
  window.WatchRoom?.appVisibility(visible);
  updateVideoVisibility();
};
async function exitVideoFullscreen() {
  resetVideoBrightness();
  if (nativeVideoFullscreen) {
    window.MHNative.setVideoImmersive(false);
    nativeVideoFullscreen = false;
  }
  if (document.fullscreenElement === videoFullscreenRoot) {
    try { await document.exitFullscreen(); }
    catch (error) { toast("无法退出全屏，请使用系统返回键"); }
  }
  syncVideoFullscreen();
}
async function toggleVideoFullscreen() {
  if (changingVideoFullscreen) return;
  changingVideoFullscreen = true;
  try {
    if (isVideoFullscreen()) {
      await exitVideoFullscreen();
    } else {
      if (videoFullscreenRoot.requestFullscreen) {
        try {
          await videoFullscreenRoot.requestFullscreen();
          if (videoPage.classList.contains("hidden")) await exitVideoFullscreen();
          return;
        } catch (error) {}
      }
      const native = window.MHNative;
      if (native && typeof native.setVideoImmersive === "function") {
        native.setVideoImmersive(true);
        nativeVideoFullscreen = true;
      } else {
        toast("当前浏览器未允许进入全屏");
      }
    }
  } finally {
    changingVideoFullscreen = false;
    syncVideoFullscreen();
  }
}

document.addEventListener("fullscreenchange", syncVideoFullscreen);
document.addEventListener("visibilitychange", updateVideoVisibility);
videoFullscreenButton.onclick = toggleVideoFullscreen;
videoPage.addEventListener("pointerdown", (e) => {
  if (!e.target.closest("#video-picture") || e.target.closest("#video-center-play")) {
    showVideoControls();
  }
});
videoPage.addEventListener("focusin", showVideoControls);
function shortQualityLabel(desc) {
  const s = String(desc || "").trim();
  if (!s) return "清晰度";
  if (/8K/i.test(s)) return "8K";
  if (/4K/i.test(s)) return "4K";
  if (/杜比/.test(s)) return "杜比";
  if (/HDR/i.test(s)) return "HDR";
  if (/1080P\s*60/i.test(s)) return "1080P60";
  if (/1080P\s*高码/i.test(s)) return "1080P+";
  const m = s.match(/\d{3,4}P/i);
  return m ? m[0].toUpperCase() : s.slice(0, 6);
}
function syncVideoSettingsChips() {
  const room = window.WatchRoom;
  const restricted = !!(room?.isMember() && !room.canControl());
  const renderSelectChips = (selId, wrapId, grpId, onPick) => {
    const sel = $(selId);
    const wrap = $(wrapId);
    const grp = grpId ? $(grpId) : null;
    if (!sel || !wrap) return;
    const opts = [...sel.options];
    if (grp) grp.classList.toggle("hidden", opts.length === 0);
    wrap.replaceChildren(...opts.map((o) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "vs-chip" + (o.value === sel.value ? " active" : "");
      b.textContent = o.textContent;
      b.disabled = restricted;
      b.onclick = () => {
        if (sel.value !== o.value) {
          sel.value = o.value;
          sel.dispatchEvent(new Event("change", {bubbles: true}));
        }
        if (onPick) onPick(o);
      };
      return b;
    }));
  };
  renderSelectChips("video-quality", "vs-quality-chips", "vs-grp-quality", () => closeVideoSettings());
  renderSelectChips("lo-speed", "vs-speed-chips", "vs-grp-speed", () => closeVideoSettings());
  renderSelectChips("video-part", "vs-part-chips", "vs-grp-part", () => closeVideoSettings());

  const qSel = $("video-quality");
  const qBtn = $("video-fs-quality-btn");
  if (qBtn && qSel) {
    const hasQ = qSel.options.length > 0;
    qBtn.classList.toggle("hidden", !hasQ);
    qBtn.disabled = restricted;
    const curOpt = qSel.selectedOptions[0];
    qBtn.textContent = curOpt ? shortQualityLabel(curOpt.textContent) : "清晰度";
  }
  const sSel = $("lo-speed");
  const sBtn = $("video-fs-speed-btn");
  if (sBtn && sSel) {
    sBtn.disabled = restricted;
    const v = Number(sSel.value) || 1;
    sBtn.textContent = v === 1 ? "倍速" : (v + "×");
  }
  const pSel = $("video-part");
  const pBtn = $("video-fs-part-btn");
  if (pBtn && pSel) {
    const hasP = pSel.options.length > 1;
    pBtn.classList.toggle("hidden", !hasP);
    pBtn.disabled = restricted;
    const curSong = state.queue[state.index];
    if (hasP && isBangumiSong(curSong)) {
      pBtn.textContent = curSong.extra?.ep_label || "选集";
    } else if (hasP && videoPartsMeta.kind === "ugc_season") {
      pBtn.textContent = "合集";
    } else {
      pBtn.textContent = hasP ? ("P" + (Number(pSel.value) + 1)) : "分P";
    }
  }
}
function openVideoSettings(section) {
  const mode = section || "all";
  syncVideoSettingsChips();
  const song = state.queue[state.index];
  const isBili = song?.source === "bilibili";
  const isBg = isBangumiSong(song);
  const titles = {all: "播放设置", speed: "播放倍速", quality: "清晰度", part: isBg ? "选集" : "分P选集", danmaku: "弹幕设置"};
  $("vs-title").textContent = titles[mode] || "播放设置";
  const showGrp = (id, cond) => $(id)?.classList.toggle("hidden", !cond);
  showGrp("vs-grp-layout", mode === "all" && !isVideoFullscreen() && !isBg);
  showGrp("vs-grp-up", mode === "all" && isBili && !isBg);
  showGrp("vs-grp-transport", mode === "all");
  showGrp("vs-grp-quality", (mode === "all" || mode === "quality") && $("video-quality").options.length > 0);
  showGrp("vs-grp-speed", mode === "all" || mode === "speed");
  showGrp("vs-grp-part", (mode === "all" || mode === "part") && $("video-part").options.length > 1);
  showGrp("vs-grp-danmaku", (mode === "all" || mode === "danmaku") && isBili);
  $("video-settings-mask").classList.remove("hidden");
  showVideoControls();
  notifyBack();
}
function closeVideoSettings() {
  const mask = $("video-settings-mask");
  if (!mask || mask.classList.contains("hidden")) return;
  closeSelect();
  mask.classList.add("hidden");
  showVideoControls();
  notifyBack();
}
$("video-more-btn")?.addEventListener("click", () => openVideoSettings("all"));
$("video-fs-speed-btn")?.addEventListener("click", () => openVideoSettings("speed"));
$("video-fs-quality-btn")?.addEventListener("click", () => openVideoSettings("quality"));
$("video-fs-part-btn")?.addEventListener("click", () => openVideoSettings("part"));
$("video-fs-dm-set")?.addEventListener("click", () => openVideoSettings("danmaku"));
$("vs-close")?.addEventListener("click", closeVideoSettings);
$("video-settings-mask")?.addEventListener("click", (e) => {
  if (e.target === $("video-settings-mask")) closeVideoSettings();
});
$("vs-dm-area-chips")?.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-dm-area]");
  if (!btn) return;
  videoDanmaku.mode = btn.dataset.dmArea;
  applyVideoDanmakuMode();
});
$("video-info-author")?.addEventListener("click", () => {
  const s = state.queue[state.index];
  if (s?.source === "bilibili") openUpSpacePage({ bvid: s.id, mid: mb.stat?.up_mid || s.extra?.mid, name: s.artist });
});
$("video-up-follow")?.addEventListener("click", (e) => {
  e.stopPropagation();
  toggleFollowCurrentUp();
});
$("vs-up-space-btn")?.addEventListener("click", () => {
  closeVideoSettings();
  const s = state.queue[state.index];
  if (s?.source === "bilibili") openUpSpacePage({ bvid: s.id, mid: mb.stat?.up_mid || s.extra?.mid, name: s.artist });
});
$("vs-up-follow-btn")?.addEventListener("click", () => toggleFollowCurrentUp());
function setVideoLocked(locked) {
  videoLocked = !!locked;
  videoPage.classList.toggle("video-locked", videoLocked);
  const btn = $("video-lock-btn");
  if (btn) btn.setAttribute("aria-pressed", String(videoLocked));
  const lbl = $("video-lock-label");
  if (lbl) lbl.textContent = videoLocked ? "已锁" : "锁定";
  if (videoLocked) {
    closeVideoSettings();
    closeMobileBiliPanel();
    toast("屏幕已锁定，点击左侧锁图标解锁", 1300);
  } else {
    toast("已解锁", 900);
  }
  showVideoControls();
}
function fallbackShareUrl(s) {
  if (!s) return "";
  if (s.source === "bilibili") {
    const ex = s.extra || {};
    if (ex.ep_id) return "https://b23.tv/ep" + encodeURIComponent(ex.ep_id);
    const bvid = String(s.id || "").trim();
    const p = Number(ex.page) > 1 ? ("?p=" + Number(ex.page)) : "";
    if (/^BV/i.test(bvid)) return "https://b23.tv/" + bvid + p;
    if (/^ep\d+$/i.test(bvid)) return "https://b23.tv/" + bvid.toLowerCase();
    return "https://b23.tv/av" + bvid.replace(/^av/i, "") + p;
  }
  if (s.source === "douyin") {
    return (s.extra && (s.extra.share_url || s.extra.url)) || ("https://www.douyin.com/video/" + encodeURIComponent(s.id || ""));
  }
  return "";
}
let shareBusy = false;
async function shareCurrentVideo() {
  const s = state.queue[state.index];
  if (!s || shareBusy) return;
  const title = s.title || "视频分享";
  let url = fallbackShareUrl(s);
  if (s.source === "bilibili") {
    shareBusy = true;
    try {
      const j = await api("/api/bili/share", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: s.id, extra: s.extra || {} }),
      });
      if (j && j.ok && j.url) url = j.url;
    } catch (e) {} finally {
      shareBusy = false;
    }
  }
  const sharePayload = url || title;
  if (window.MHNative && typeof window.MHNative.shareText === "function") {
    try { window.MHNative.shareText(title, sharePayload); return; } catch (e) {}
  }
  if (navigator.share) {
    navigator.share({ title, url: url || undefined, text: url ? undefined : title }).catch(() => {});
    return;
  }
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(sharePayload).then(() => toast("已复制分享链接：" + sharePayload)).catch(() => toast(sharePayload));
  } else {
    toast("分享链接：" + sharePayload);
  }
}
function screenshotCurrentVideo() {
  if (!vid || !vid.videoWidth || !vid.videoHeight) {
    toast("视频尚未加载画面");
    return;
  }
  try {
    const c = document.createElement("canvas");
    c.width = vid.videoWidth;
    c.height = vid.videoHeight;
    const ctx = c.getContext("2d");
    ctx.drawImage(vid, 0, 0, c.width, c.height);
    const dataUrl = c.toDataURL("image/png");
    const s = state.queue[state.index];
    const tag = String((s && s.id) || "video").replace(/[^a-zA-Z0-9_-]/g, "").slice(0, 20) || "video";
    const fname = "Galaxveil_" + tag + "_" + Date.now() + ".png";
    if (window.MHNative && typeof window.MHNative.saveScreenshot === "function") {
      const res = String(window.MHNative.saveScreenshot(dataUrl, fname) || "");
      if (res.startsWith("ok:")) {
        toast("截图已保存到相册");
        return;
      }
    }
    const a = document.createElement("a");
    a.href = dataUrl;
    a.download = fname;
    document.body.appendChild(a);
    a.click();
    a.remove();
    toast("截图已保存");
  } catch (e) {
    toast("截图失败：" + (e.message || "无法读取画面"));
  }
}
function setVideoLayoutMode(mode, silent) {
  const cur = state.queue[state.index];
  const isBg = isBangumiSong(cur);
  const nextMode = isBg ? "detail" : (mode === "detail" ? "detail" : "vertical");
  if (!isBg && !silent) userPreferredVideoLayout = nextMode;
  videoLayoutMode = nextMode;
  const isDetail = videoLayoutMode === "detail";
  videoPage.classList.toggle("video-detail-mode", isDetail);
  const btn = $("video-layout-btn");
  if (btn) {
    btn.classList.toggle("hidden", isBg);
    const tip = isDetail ? "切换到竖屏模式" : "切换到经典模式";
    btn.setAttribute("aria-label", tip);
    btn.title = tip;
  }
  const chips = $("vs-layout-chips");
  if (chips) {
    chips.querySelectorAll("[data-vlayout]").forEach((c) => {
      c.classList.toggle("active", c.dataset.vlayout === videoLayoutMode);
    });
  }
  if (isDetail) {
    closeMobileBiliPanel();
    videoPage.classList.remove("video-controls-hidden");
    syncVideoDetailInfo(cur);
    renderVdParts();
    if (cur && cur.source === "bilibili") {
      if (videoInBackground) {
        deferredDetailRefresh = true;
      } else if (vdActiveTab === "cmt") {
        mbLoadComments(false);
      } else {
        mbLoadRelated(false);
      }
    }
  } else {
    videoPage.classList.remove("video-controls-hidden");
  }
  if (!silent) toast(isDetail ? "已切换为经典模式" : "已切换为竖屏模式", 900);
}
function switchDetailTab(tab, instant) {
  vdActiveTab = tab === "cmt" ? "cmt" : "intro";
  $("vd-tab-intro")?.classList.toggle("active", vdActiveTab === "intro");
  $("vd-tab-cmt")?.classList.toggle("active", vdActiveTab === "cmt");
  const panes = document.querySelector(".vd-panes");
  if (panes) panes.scrollLeft = 0;
  const track = $("vd-panes-track");
  if (track) {
    track.style.transition = instant ? "none" : "transform .22s cubic-bezier(.22,.82,.32,1)";
    track.style.transform = vdActiveTab === "cmt" ? "translate3d(-100%, 0, 0)" : "translate3d(0, 0, 0)";
    if (instant) {
      requestAnimationFrame(() => { track.style.transition = ""; });
    }
  }
  if (vdActiveTab === "cmt") {
    mbLoadComments(false);
  } else {
    $("vd-cmt-text")?.blur();
    mbLoadRelated(false);
  }
}
function setUpAvatarEl(el, face, name) {
  if (!el) return;
  const fallback = ((name || "U").trim().slice(0, 1) || "U").toUpperCase();
  if (face) {
    el.innerHTML = '<img src="' + esc(coverUrl(face)) + '" alt="" onerror="this.remove()">';
    if (!el.firstChild) el.textContent = fallback;
  } else {
    el.textContent = fallback;
  }
}
function paintVideoUpFollow(following, isSelf, isBili) {
  const show = !!isBili && !isSelf;
  const label = following ? "已关注" : "+ 关注";
  for (const id of ["video-up-follow", "vd-up-follow"]) {
    const b = $(id);
    if (!b) continue;
    b.classList.toggle("hidden", !show);
    b.classList.toggle("following", !!following);
    b.textContent = label;
  }
  const vsb = $("vs-up-follow-btn");
  if (vsb) {
    vsb.classList.toggle("hidden", !show);
    vsb.classList.toggle("active", !!following);
    vsb.textContent = following ? "已关注 UP 主" : "+ 关注 UP 主";
  }
}
function setVdDescExpanded(expanded) {
  const block = $("vd-title-block");
  const desc = $("vd-desc");
  const toggle = $("vd-title-toggle");
  const on = !!expanded;
  block?.classList.toggle("expanded", on);
  desc?.classList.toggle("hidden", !on);
  toggle?.setAttribute("aria-expanded", String(on));
}
function fmtVdPubDate(ts) {
  if (!ts) return "";
  const d = new Date(Number(ts) * 1000);
  if (Number.isNaN(d.getTime())) return "";
  const pad = (n) => String(n).padStart(2, "0");
  return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + " " + pad(d.getHours()) + ":" + pad(d.getMinutes());
}
function paintBangumiInfoCard(s, season) {
  const name = (season && season.title) || (s && (s.extra?.season_title || s.artist)) || "番剧";
  const cover = (season && season.cover) || (s && (s.extra?.season_cover || s.cover)) || "";
  const covEl = $("vd-bg-cover");
  if (covEl) {
    if (cover) {
      covEl.innerHTML = '<img src="' + esc(coverUrl(cover)) + '" alt="" onerror="this.remove()">';
      if (!covEl.firstChild) covEl.textContent = "番";
    } else {
      covEl.textContent = "番";
    }
  }
  if ($("vd-bg-name")) $("vd-bg-name").textContent = name;
  const scEl = $("vd-bg-score");
  if (scEl) {
    const sc = season && season.score;
    scEl.textContent = sc ? (sc + "分") : "";
    scEl.classList.toggle("hidden", !sc);
  }
  const subEl = $("vd-bg-sub");
  if (subEl) {
    const parts = [];
    if (season && season.status) parts.push(season.status);
    else if (season && season.total) parts.push("全" + season.total + "话");
    if (season && season.views) parts.push(mbFmtCount(season.views) + "播放");
    if (season && season.favorites) parts.push(mbFmtCount(season.favorites) + "追番");
    subEl.textContent = parts.join(" · ") || "番剧详情";
  }
  const tagsEl = $("vd-bg-tags");
  if (tagsEl) {
    const tags = (season && season.styles && season.styles.length) ? season.styles.slice(0, 3) : [];
    tagsEl.innerHTML = tags.map((t) => '<span class="vd-bg-tag">' + esc(t) + "</span>").join("");
    tagsEl.classList.toggle("hidden", !tags.length);
  }
}

function selectVdPartOrEpisode(idx) {
  if (window.WatchRoom?.isMember() && !WatchRoom.canControl()) {
    toast("房主已限制成员操作");
    return;
  }
  const song = state.queue[state.index];
  if (!song) return;
  if (isBangumiSong(song)) {
    const eps = (activeBangumi && activeBangumi.songs && activeBangumi.songs.length) ? activeBangumi.songs : videoParts;
    const ep = eps[idx];
    if (!ep) return;
    closeVdPartsPanel();
    // 若当前队列就是本番剧集, 直接切索引; 否则以本番全集切入播放
    const existingIdx = state.queue.findIndex((x) =>
      (ep.extra?.ep_id && Number(x.extra?.ep_id) === Number(ep.extra.ep_id)) ||
      (x.id === ep.id && String(x.extra?.cid || "") === String(ep.extra?.cid || ""))
    );
    if (existingIdx >= 0 && state.queue.length >= eps.length) {
      playAt(existingIdx, true);
    } else {
      playFrom(eps, idx);
    }
    return;
  }
  const part = videoParts[idx];
  if (!part) return;
  closeVdPartsPanel();
  if (videoPartsMeta.kind === "ugc_season" || (part.id && part.id !== song.id)) {
    playFrom(videoParts, idx);
    return;
  }
  const queue = state.queue.slice();
  queue[state.index] = Object.assign({}, song, {extra: Object.assign({}, song.extra, part.extra), duration: part.duration});
  playFrom(queue, state.index);
  syncVideoSettingsChips();
}

function buildVdPartCard(item, idx, isActive, isBg) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "vd-part-card" + (isActive ? " active" : "");
  const isUgc = !isBg && videoPartsMeta.kind === "ugc_season";
  const label = isBg
    ? (item.extra?.ep_label || ("第" + (idx + 1) + "话"))
    : (isUgc ? ("第" + (idx + 1) + "集") : ("P" + (idx + 1)));
  const sub = isBg
    ? (item.extra?.ep_long_title || (item.title && item.title !== label ? item.title : ""))
    : (item.title || "");
  const badge = isBg ? (item.extra?.badge || "") : "";
  const badgeCls = badge.includes("预告") ? " preview" : "";
  btn.innerHTML =
    (badge ? '<span class="vd-part-badge' + badgeCls + '">' + esc(badge) + "</span>" : "") +
    '<div class="vd-part-label">' + esc(label) + "</div>" +
    (sub ? '<div class="vd-part-sub">' + esc(sub) + "</div>" : "");
  btn.addEventListener("click", () => selectVdPartOrEpisode(idx));
  return btn;
}

function getVdPartsState() {
  const cur = state.queue[state.index];
  if (!cur) return { items: [], activeIdx: -1, isBg: false };
  const isBg = isBangumiSong(cur);
  if (isBg) {
    const eps = (activeBangumi && activeBangumi.songs && activeBangumi.songs.length) ? activeBangumi.songs : [];
    const activeIdx = eps.findIndex((e) =>
      (cur.extra?.ep_id && Number(e.extra?.ep_id) === Number(cur.extra.ep_id)) ||
      (String(e.extra?.cid || "") && String(e.extra?.cid || "") === String(cur.extra?.cid || ""))
    );
    return { items: eps, activeIdx, isBg: true };
  }
  if (videoParts.length > 1) {
    let activeIdx = videoParts.findIndex((p) =>
      (videoPartsMeta.kind === "ugc_season" && String(p.id) === String(cur.id)) ||
      (cur.extra?.cid && String(p.extra?.cid) === String(cur.extra?.cid))
    );
    if (activeIdx < 0) activeIdx = Math.max(0, videoParts.findIndex((p) => String(p.id) === String(cur.id)));
    return { items: videoParts, activeIdx: Math.max(0, activeIdx), isBg: false };
  }
  return { items: [], activeIdx: -1, isBg: false };
}

function renderVdParts() {
  const sec = $("vd-parts-section");
  const strip = $("vd-parts-strip");
  if (!sec || !strip) return;
  const { items, activeIdx, isBg } = getVdPartsState();
  if (!items.length || (!isBg && items.length <= 1)) {
    sec.classList.add("hidden");
    strip.innerHTML = "";
    return;
  }
  const isUgc = !isBg && videoPartsMeta.kind === "ugc_season";
  sec.classList.remove("hidden");
  if ($("vd-parts-title")) {
    $("vd-parts-title").textContent = isBg ? "选集" : (isUgc ? ("合集 · " + (videoPartsMeta.title || "选集")) : "分P选集");
  }
  if ($("vd-parts-sub")) {
    $("vd-parts-sub").textContent = isBg
      ? ((activeBangumi?.season?.status) || ("全" + items.length + "话"))
      : (isUgc ? ("共 " + items.length + " 集") : ("共 " + items.length + " P"));
  }
  strip.innerHTML = "";
  let activeEl = null;
  items.forEach((it, idx) => {
    const card = buildVdPartCard(it, idx, idx === activeIdx, isBg);
    if (idx === activeIdx) activeEl = card;
    strip.appendChild(card);
  });
  if (activeEl) {
    requestAnimationFrame(() => {
      const targetLeft = activeEl.offsetLeft - Math.max(0, (strip.clientWidth - activeEl.offsetWidth) / 2);
      strip.scrollLeft = Math.max(0, Math.min(Math.max(0, strip.scrollWidth - strip.clientWidth), targetLeft));
      const panes = document.querySelector(".vd-panes");
      if (panes) panes.scrollLeft = 0;
    });
  }
}

function openVdPartsPanel() {
  const { items, activeIdx, isBg } = getVdPartsState();
  if (!items.length) return;
  const isUgc = !isBg && videoPartsMeta.kind === "ugc_season";
  if ($("vd-parts-panel-title")) {
    $("vd-parts-panel-title").textContent = isBg ? "全部剧集" : (isUgc ? (videoPartsMeta.title || "合集选集") : "全部分P");
  }
  if ($("vd-parts-panel-count")) {
    $("vd-parts-panel-count").textContent = isBg ? ("共" + items.length + "话") : (isUgc ? ("共" + items.length + "集") : ("共" + items.length + "P"));
  }
  const grid = $("vd-parts-grid");
  if (grid) {
    grid.innerHTML = "";
    let activeEl = null;
    items.forEach((it, idx) => {
      const card = buildVdPartCard(it, idx, idx === activeIdx, isBg);
      if (idx === activeIdx) activeEl = card;
      grid.appendChild(card);
    });
    if (activeEl) {
      requestAnimationFrame(() => {
        const targetTop = activeEl.offsetTop - Math.max(0, (grid.clientHeight - activeEl.offsetHeight) / 2);
        grid.scrollTop = Math.max(0, Math.min(Math.max(0, grid.scrollHeight - grid.clientHeight), targetTop));
      });
    }
  }
  $("vd-parts-mask")?.classList.remove("hidden");
  notifyBack();
}
function closeVdPartsPanel() {
  const m = $("vd-parts-mask");
  if (!m || m.classList.contains("hidden")) return;
  m.classList.add("hidden");
  notifyBack();
}

function openBangumiDetailPanel() {
  const cur = state.queue[state.index];
  const season = activeBangumi?.season;
  if (!season && !isBangumiSong(cur)) return;
  const s = season || { title: cur?.extra?.season_title || cur?.artist || "番剧", cover: cur?.extra?.season_cover || cur?.cover || "" };
  const body = $("vd-bangumi-body");
  if (body) {
    const coverHtml = s.cover
      ? '<img class="vd-bg-hero-cover" src="' + esc(coverUrl(s.cover)) + '" alt="" onerror="this.style.visibility=\'hidden\'">'
      : '<div class="vd-bg-hero-cover"></div>';
    const scoreHtml = s.score
      ? '<div class="vd-bg-hero-score"><b>' + esc(String(s.score)) + "分</b>" +
        (s.score_count ? "<span>" + esc(mbFmtCount(s.score_count)) + "人评分</span>" : "") + "</div>"
      : "";
    const metaLines = [];
    if (s.status) metaLines.push(s.status);
    const pubArea = [s.pub_time, (s.areas || []).join(" / ")].filter(Boolean).join(" · ");
    if (pubArea) metaLines.push(pubArea);
    const tagsHtml = (s.styles && s.styles.length)
      ? '<div class="vd-bg-hero-tags">' + s.styles.map((t) => '<span class="vd-bg-tag">' + esc(t) + "</span>").join("") + "</div>"
      : "";
    const statCells = [
      ["总播放", s.views ? mbFmtCount(s.views) : "—"],
      ["追番", s.favorites ? mbFmtCount(s.favorites) : "—"],
      ["弹幕", s.danmakus ? mbFmtCount(s.danmakus) : "—"],
      ["投币", s.coins ? mbFmtCount(s.coins) : "—"],
    ];
    let html =
      '<div class="vd-bg-hero">' + coverHtml +
      '<div class="vd-bg-hero-meta">' +
      '<div class="vd-bg-hero-title">' + esc(s.title || "番剧") + "</div>" +
      scoreHtml +
      metaLines.map((l) => '<div class="vd-bg-hero-line">' + esc(l) + "</div>").join("") +
      tagsHtml +
      "</div></div>" +
      '<div class="vd-bg-stats-grid">' +
      statCells.map(([k, v]) => '<div class="vd-bg-stat-cell"><b>' + esc(v) + "</b><span>" + esc(k) + "</span></div>").join("") +
      "</div>" +
      '<div><div class="vd-bg-sec-title">简介</div><div class="vd-bg-detail-text">' + esc(s.evaluate || "暂无简介") + "</div></div>";
    if (s.actors) {
      html += '<div><div class="vd-bg-sec-title">声优 / 演员</div><div class="vd-bg-detail-text">' + esc(s.actors) + "</div></div>";
    }
    if (s.staff) {
      html += '<div><div class="vd-bg-sec-title">制作信息</div><div class="vd-bg-detail-text">' + esc(s.staff) + "</div></div>";
    }
    body.innerHTML = html;
    body.scrollTop = 0;
  }
  $("vd-bangumi-mask")?.classList.remove("hidden");
  notifyBack();
}
function closeBangumiDetailPanel() {
  const m = $("vd-bangumi-mask");
  if (!m || m.classList.contains("hidden")) return;
  m.classList.add("hidden");
  notifyBack();
}

async function ensureBangumiSeasonLoaded(song) {
  if (!isBangumiSong(song)) {
    activeBangumi = null;
    return null;
  }
  const sid = String(song.extra?.season_id || "").trim();
  const epId = Number(song.extra?.ep_id || 0);
  const applyPack = (pack) => {
    activeBangumi = pack;
    if (pack?.season?.season_id) saveBangumiProgress(song, pack.season.season_id);
    paintBangumiInfoCard(song, pack.season);
    const eps = pack.songs || [];
    videoParts = eps;
    const partsSel = $("video-part");
    if (partsSel && eps.length) {
      partsSel.replaceChildren(...eps.map((ep, idx) => new Option(ep.title || ("第" + (idx + 1) + "话"), idx)));
      const curIdx = eps.findIndex((e) =>
        (epId && Number(e.extra?.ep_id) === epId) ||
        (String(e.extra?.cid || "") && String(e.extra?.cid || "") === String(song.extra?.cid || ""))
      );
      partsSel.value = String(Math.max(0, curIdx));
    }
    syncVideoSettingsChips();
    renderVdParts();
    // 若简介区尚无视频 desc, 用番剧简介兜底
    if (pack.season?.evaluate && $("vd-desc") && !mb.stat?.desc) {
      const meta = [];
      if (song.extra?.ep_label) meta.push(song.extra.ep_label);
      if (pack.season.status) meta.push(pack.season.status);
      $("vd-desc").innerHTML =
        (meta.length ? '<div class="vd-desc-meta">' + meta.map((m) => "<span>" + esc(m) + "</span>").join("") + "</div>" : "") +
        '<div class="vd-desc-body">' + esc(pack.season.evaluate) + "</div>";
    }
  };
  if (sid && bangumiSeasonCache.has(sid)) {
    const cached = bangumiSeasonCache.get(sid);
    applyPack(cached);
    return cached;
  }
  // 先用已有信息渲染占位卡片
  paintBangumiInfoCard(song, null);
  const seq = ++bangumiLoadSeq;
  try {
    const q = sid ? ("season=" + encodeURIComponent(sid)) : ("ep_id=" + encodeURIComponent(epId));
    const j = await api("/api/bili/bangumi/episodes?" + q);
    const nowCur = state.queue[state.index];
    if (seq !== bangumiLoadSeq || !nowCur || songKey(nowCur) !== songKey(song)) return null;
    if (j && !j.error && j.songs) {
      const seasonInfo = j.season || { season_id: Number(sid || 0), title: j.title || song.artist || "番剧" };
      const pack = { season: seasonInfo, songs: j.songs };
      if (seasonInfo.season_id) bangumiSeasonCache.set(String(seasonInfo.season_id), pack);
      applyPack(pack);
      return pack;
    }
  } catch (e) {}
  return null;
}

function syncVideoDetailInfo(s) {
  if (!s) return;
  const isBili = s.source === "bilibili";
  const isDouyin = s.source === "douyin";
  const isBg = isBangumiSong(s);
  $("vd-up-row")?.classList.toggle("hidden", isBg);
  $("vd-bangumi-row")?.classList.toggle("hidden", !isBg);
  $("video-layout-btn")?.classList.toggle("hidden", isBg || isDouyin);
  if (isBg) {
    const sid = String(s.extra?.season_id || "").trim();
    const cached = sid ? bangumiSeasonCache.get(sid) : null;
    paintBangumiInfoCard(s, cached?.season || activeBangumi?.season || null);
    paintVideoUpFollow(false, false, false);
  } else {
    const author = (s.artist || "").trim() || (isBili ? "哔哩哔哩 UP主" : "抖音作者");
    const sameStat = isBili && mb.stat && mb.song && songKey(mb.song) === songKey(s);
    setUpAvatarEl($("vd-up-avatar"), sameStat ? (mb.stat.up_face || "") : "", author);
    if ($("vd-up-name")) $("vd-up-name").textContent = author;
    if ($("vd-up-sub")) {
      if (!isBili) {
        $("vd-up-sub").textContent = "抖音视频";
      } else if (sameStat && mb.stat.up_fans != null) {
        const subParts = [mbFmtCount(mb.stat.up_fans) + "粉丝"];
        if (mb.stat.up_videos) subParts.push(mb.stat.up_videos + "视频");
        $("vd-up-sub").textContent = subParts.join("  ");
      } else {
        $("vd-up-sub").textContent = "";
      }
    }
    $("vd-up-btn")?.classList.toggle("hidden", !isBili);
    paintVideoUpFollow(sameStat ? !!mb.stat.following : false, sameStat ? !!mb.stat.is_self : false, isBili);
  }
  const sameStat = isBili && mb.stat && mb.song && songKey(mb.song) === songKey(s);
  if ($("vd-title")) $("vd-title").textContent = s.title || "";
  if (!sameStat) setVdDescExpanded(false);
  $("vd-actions")?.classList.toggle("hidden", !isBili);
  $("vd-tab-cmt")?.classList.toggle("hidden", !isBili);
  if (!isBili && vdActiveTab === "cmt") switchDetailTab("intro");
}
$("vd-title-toggle")?.addEventListener("click", () => {
  const block = $("vd-title-block");
  if (!block) return;
  setVdDescExpanded(!block.classList.contains("expanded"));
});
$("vd-bangumi-row")?.addEventListener("click", openBangumiDetailPanel);
$("vd-bg-detail-btn")?.addEventListener("click", (e) => { e.stopPropagation(); openBangumiDetailPanel(); });
$("vd-bangumi-close")?.addEventListener("click", closeBangumiDetailPanel);
$("vd-bangumi-mask")?.addEventListener("click", (e) => { if (e.target === e.currentTarget) closeBangumiDetailPanel(); });
$("vd-parts-all-btn")?.addEventListener("click", openVdPartsPanel);
$("vd-parts-close")?.addEventListener("click", closeVdPartsPanel);
$("vd-parts-mask")?.addEventListener("click", (e) => { if (e.target === e.currentTarget) closeVdPartsPanel(); });
// 经典模式下半区支持跟手左右滑动切换「简介」与「评论」
(function bindDetailTabSwipe() {
  const body = $("video-detail-body");
  const panes = document.querySelector(".vd-panes");
  if (panes) panes.scrollLeft = 0;
  const track = $("vd-panes-track");
  if (!body || !track) return;
  let sw = null;
  const snapBack = () => {
    track.style.transition = "transform .18s cubic-bezier(.22,.82,.32,1)";
    track.style.transform = vdActiveTab === "cmt" ? "translate3d(-100%, 0, 0)" : "translate3d(0, 0, 0)";
  };
  body.addEventListener("touchstart", (e) => {
    if (e.touches.length !== 1 || videoLayoutMode !== "detail" || isVideoFullscreen()) { sw = null; return; }
    const cur = state.queue[state.index];
    if (!cur || cur.source !== "bilibili") { sw = null; return; }
    const t = e.touches[0];
    // 避开屏幕左缘系统返回手势、横向滚动的选集条与输入框
    if (t.clientX <= 24 || e.target.closest("#vd-parts-strip, .vd-parts-strip, input, textarea")) {
      sw = null;
      return;
    }
    const w = Math.max(body.clientWidth || window.innerWidth, 320);
    sw = { x: t.clientX, y: t.clientY, at: Date.now(), w, dragging: false, base: vdActiveTab === "cmt" ? -w : 0 };
  }, { passive: true });
  body.addEventListener("touchmove", (e) => {
    if (!sw) return;
    const t = e.touches[0];
    const dx = t.clientX - sw.x;
    const dy = t.clientY - sw.y;
    if (!sw.dragging) {
      if (Math.abs(dy) > 14 && Math.abs(dy) >= Math.abs(dx)) { sw = null; return; }
      if (Math.abs(dx) > 12 && Math.abs(dx) > Math.abs(dy) * 1.2) {
        sw.dragging = true;
        $("vd-cmt-text")?.blur();
      } else {
        return;
      }
    }
    // 越界方向加柔和阻尼, 可切换方向 1:1 跟手
    let eff = dx;
    if (vdActiveTab === "intro" && dx > 0) eff = dx * 0.22;
    else if (vdActiveTab === "cmt" && dx < 0) eff = dx * 0.22;
    const pos = Math.max(-sw.w * 1.15, Math.min(sw.w * 0.15, sw.base + eff));
    track.style.transition = "none";
    track.style.transform = "translate3d(" + pos + "px, 0, 0)";
  }, { passive: true });
  body.addEventListener("touchend", (e) => {
    const s = sw;
    sw = null;
    if (!s || !s.dragging) return;
    const t = e.changedTouches[0];
    const dx = t.clientX - s.x;
    const dy = Math.abs(t.clientY - s.y);
    const dt = Date.now() - s.at;
    const goCmt = vdActiveTab === "intro" && ((dx <= -50 && Math.abs(dx) > dy * 1.1 && dt < 900) || dx <= -s.w * 0.25);
    const goIntro = vdActiveTab === "cmt" && ((dx >= 50 && Math.abs(dx) > dy * 1.1 && dt < 900) || dx >= s.w * 0.25);
    if (goCmt) switchDetailTab("cmt", false);
    else if (goIntro) switchDetailTab("intro", false);
    else snapBack();
  }, { passive: true });
  body.addEventListener("touchcancel", () => {
    const wasDrag = !!(sw && sw.dragging);
    sw = null;
    if (wasDrag) snapBack();
  }, { passive: true });
})();
$("video-layout-btn")?.addEventListener("click", () => {
  setVideoLayoutMode(videoLayoutMode === "detail" ? "vertical" : "detail");
});
$("vs-layout-chips")?.addEventListener("click", (e) => {
  const b = e.target.closest("[data-vlayout]");
  if (!b) return;
  setVideoLayoutMode(b.dataset.vlayout);
  closeVideoSettings();
});
$("vd-tab-intro")?.addEventListener("click", () => switchDetailTab("intro"));
$("vd-tab-cmt")?.addEventListener("click", () => switchDetailTab("cmt"));
function openCurrentVideoUpSpace() {
  const s = state.queue[state.index];
  if (s?.source === "bilibili") openUpSpacePage({ bvid: s.id, mid: mb.stat?.up_mid || s.extra?.mid, name: s.artist });
}
$("vd-up-btn")?.addEventListener("click", openCurrentVideoUpSpace);
$("vd-up-profile")?.addEventListener("click", openCurrentVideoUpSpace);
$("vd-up-follow")?.addEventListener("click", () => toggleFollowCurrentUp());
$("vd-cmt-jump")?.addEventListener("click", () => switchDetailTab("cmt"));
$("vd-share")?.addEventListener("click", shareCurrentVideo);
$("video-share-btn")?.addEventListener("click", shareCurrentVideo);
$("video-shot-btn")?.addEventListener("click", screenshotCurrentVideo);
$("video-lock-btn")?.addEventListener("click", () => setVideoLocked(!videoLocked));
$("video-center-play").onclick = window.mhTogglePlay;
$("video-up-exit")?.addEventListener("click", exitUpSpacePlaylist);

/* ---------------- 移动端视频手势(全屏亮度/音量/进度拖拽 + 非全屏上滑切集/左滑进UP投稿/右滑返回) ---------------- */
let videoBrightness = 0.7;
let videoBrightnessTouched = false;
let videoHudTimer = null;
const VIDEO_HUD_ICONS = {
  play: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M8 5v14l11-7z"/></svg>',
  pause: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M6.5 5h4v14h-4zm7 0h4v14h-4z"/></svg>',
  ff: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M4 6v12l8-6-8-6zm9 0v12l8-6-8-6z"/></svg>',
  rw: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M20 6v12l-8-6 8-6zm-9 0v12l-8-6 8-6z"/></svg>',
  bright: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32 1.41 1.41M2 12h2m16 0h2M4.93 19.07l1.41-1.41m11.32-11.32 1.41-1.41"/></svg>',
  vol: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M11 5 6 9H2v6h4l5 4V5z"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07M19.07 4.93a10 10 0 0 1 0 14.14"/></svg>',
  mute: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M11 5 6 9H2v6h4l5 4V5z"/><path d="m22 9-6 6m0-6 6 6"/></svg>',
};
function showVideoHud(text, autoHideMs, iconKey) {
  const hud = $("video-gesture-hud");
  if (!hud) return;
  clearTimeout(videoHudTimer);
  const svg = (iconKey && VIDEO_HUD_ICONS[iconKey]) || "";
  hud.innerHTML = svg + "<span>" + esc(text) + "</span>";
  hud.classList.remove("hidden");
  if (autoHideMs > 0) {
    videoHudTimer = setTimeout(() => hud.classList.add("hidden"), autoHideMs);
  }
}
function hideVideoHud(delayMs) {
  const hud = $("video-gesture-hud");
  if (!hud) return;
  clearTimeout(videoHudTimer);
  if (delayMs > 0) videoHudTimer = setTimeout(() => hud.classList.add("hidden"), delayMs);
  else hud.classList.add("hidden");
}
function readVideoBrightness() {
  const n = window.MHNative;
  if (n && typeof n.getScreenBrightness === "function") {
    try {
      const v = Number(n.getScreenBrightness());
      if (Number.isFinite(v) && v >= 0) return Math.max(0.05, Math.min(1, v));
    } catch (e) {}
  }
  return videoBrightness;
}
function applyVideoBrightness(val) {
  val = Math.max(0.05, Math.min(1, Number(val) || 0.5));
  videoBrightness = val;
  videoBrightnessTouched = true;
  const n = window.MHNative;
  if (n && typeof n.setScreenBrightness === "function") {
    try { n.setScreenBrightness(val); return; } catch (e) {}
  }
  vid.style.filter = "brightness(" + (0.3 + val * 0.9).toFixed(3) + ")";
}
function resetVideoBrightness() {
  if (!videoBrightnessTouched) return;
  videoBrightnessTouched = false;
  vid.style.filter = "";
  const n = window.MHNative;
  if (n && typeof n.setScreenBrightness === "function") {
    try { n.setScreenBrightness(-1); } catch (e) {}
  }
}
function readVideoVolume() {
  const n = window.MHNative;
  if (n && typeof n.getMediaVolume === "function") {
    try {
      const v = Number(n.getMediaVolume());
      if (Number.isFinite(v) && v >= 0) return Math.max(0, Math.min(1, v));
    } catch (e) {}
  }
  return Number.isFinite(audio.volume) ? audio.volume : 0.8;
}
function applyVideoVolume(val) {
  val = Math.max(0, Math.min(1, Number(val) || 0));
  const n = window.MHNative;
  if (n && typeof n.setMediaVolume === "function") {
    try { n.setMediaVolume(val); return; } catch (e) {}
  }
  audio.volume = val;
}

(function bindMobileVideoGestures() {
  const pic = $("video-picture");
  if (!pic) return;
  let g = null;
  let lastTap = null;
  let singleTapTimer = null;
  let longPressTimer = null;
  let hold3x = null;

  function stopHold3x() {
    clearTimeout(longPressTimer);
    longPressTimer = null;
    if (hold3x) {
      const { prevRate, roomManaged } = hold3x;
      hold3x = null;
      if (roomManaged && window.WatchRoom?.active) {
        window.WatchRoom.holdSpeed(false);
      } else {
        audio.playbackRate = vid.playbackRate = prevRate;
      }
      hideVideoHud(160);
    }
  }

  pic.addEventListener("touchstart", (e) => {
    if (e.touches.length !== 1 || videoPage.classList.contains("hidden")) { stopHold3x(); g = null; return; }
    if (hasVideoSubPanelOpen() || !$("watch-room-panel").classList.contains("hidden")) {
      stopHold3x();
      g = null;
      return;
    }
    const t = e.touches[0];
    if (videoLocked) {
      g = {
        x: t.clientX, y: t.clientY, at: Date.now(),
        wasHidden: videoPage.classList.contains("video-controls-hidden"),
        lockedTap: true, moved: false,
      };
      return;
    }
    const rect = pic.getBoundingClientRect();
    const fs = isVideoFullscreen();
    const stageGestures = fs || videoLayoutMode === "detail";
    // 避开屏幕最左缘 24px(留给系统/左缘返回手势)及顶部系统手势区
    if (t.clientX <= 24) { g = null; return; }
    if (fs && (t.clientY <= 24 || t.clientX >= window.innerWidth - 20)) { g = null; return; }
    const room = window.WatchRoom;
    const clock = room?.active ? room.clock() : null;
    const dur = clock?.duration || (Number.isFinite(audio.duration) ? audio.duration : 0);
    const cur = clock?.pos ?? (audio.currentTime || 0);
    g = {
      x: t.clientX, y: t.clientY, at: Date.now(), rect, fs, stageGestures,
      wasHidden: videoPage.classList.contains("video-controls-hidden"),
      mode: "", moved: false, longPressed: false,
      startBright: stageGestures ? readVideoBrightness() : 0.7,
      startVol: stageGestures ? readVideoVolume() : 0.8,
      startTime: cur, targetTime: cur, duration: dur,
      seekBlocked: !!(room?.isMember() && !room.canControl()),
    };
    const curG = g;
    clearTimeout(longPressTimer);
    longPressTimer = setTimeout(() => {
      if (g !== curG || g.moved || g.mode || videoLocked) return;
      if (g.seekBlocked) {
        toast("房主已限制成员操作");
        return;
      }
      clearTimeout(singleTapTimer);
      singleTapTimer = null;
      lastTap = null;
      const clockRate = window.WatchRoom?.active ? window.WatchRoom.clock()?.rate : 0;
      const prevRate = clockRate || audio.playbackRate || vid.playbackRate || 1;
      if (window.WatchRoom?.active) {
        if (!window.WatchRoom.holdSpeed(true, prevRate)) return;
        hold3x = { prevRate, roomManaged: true };
      } else {
        hold3x = { prevRate, roomManaged: false };
        audio.playbackRate = vid.playbackRate = 3;
        if (audio.paused) {
          audio.play().catch(() => {});
          vid.play().catch(() => {});
        }
      }
      g.longPressed = true;
      g.mode = "hold3x";
      if (navigator.vibrate) { try { navigator.vibrate(15); } catch (err) {} }
      showVideoHud("3.0× 倍速快进中", 0, "ff");
    }, 320);
  }, { passive: true });

  pic.addEventListener("touchmove", (e) => {
    if (!g || e.touches.length !== 1) return;
    const t = e.touches[0];
    const dx = t.clientX - g.x;
    const dy = t.clientY - g.y;
    if (g.mode === "hold3x") {
      e.preventDefault();
      return;
    }
    if (!g.moved && Math.hypot(dx, dy) < 18) return;
    g.moved = true;
    clearTimeout(longPressTimer);
    longPressTimer = null;
    if (g.lockedTap) return;
    if (g.stageGestures) {
      if (!g.mode) {
        if (Math.abs(dx) > Math.abs(dy) * 1.15) {
          if (g.seekBlocked) {
            toast("房主已限制成员操作");
            g = null;
            return;
          }
          if (!g.duration) { g = null; return; }
          g.mode = "seek";
          videoScrubbing = true;
        } else {
          if (g.fs && !g.wasHidden) {
            g.mode = "blocked";
          } else {
            g.mode = (g.x < g.rect.left + g.rect.width / 2) ? "brightness" : "volume";
          }
        }
      }
      e.preventDefault();
      if (g.mode === "blocked") return;
      if (g.mode === "seek") {
        const span = Math.min(g.duration, Math.max(90, g.duration * 0.45));
        const delta = (dx / Math.max(g.rect.width, 200)) * span;
        const target = Math.max(0, Math.min(g.duration, g.startTime + delta));
        g.targetTime = target;
        const bar = $("video-seek");
        if (bar) {
          bar.max = g.duration;
          bar.value = target;
          bar.style.setProperty("--seek-pct", (g.duration ? Math.min(100, (target / g.duration) * 100) : 0) + "%");
        }
        $("video-time").textContent = fmt(target);
        const diff = Math.round(target - g.startTime);
        const sign = diff >= 0 ? "+" : "";
        showVideoHud(fmt(target) + " / " + fmt(g.duration) + " (" + sign + diff + "s)", 0, diff >= 0 ? "ff" : "rw");
      } else if (g.mode === "brightness") {
        const vSpan = Math.max(g.rect.height, 140) * (g.fs ? 0.65 : 0.78);
        const next = g.startBright - dy / vSpan;
        applyVideoBrightness(next);
        showVideoHud("亮度 " + Math.round(videoBrightness * 100) + "%", 0, "bright");
      } else if (g.mode === "volume") {
        const vSpan = Math.max(g.rect.height, 140) * (g.fs ? 0.65 : 0.78);
        const next = Math.max(0, Math.min(1, g.startVol - dy / vSpan));
        applyVideoVolume(next);
        showVideoHud(next <= 0.005 ? "静音" : ("音量 " + Math.round(next * 100) + "%"), 0, next <= 0.005 ? "mute" : "vol");
      }
    } else {
      e.preventDefault();
    }
  }, { passive: false });

  pic.addEventListener("touchend", (e) => {
    const s = g;
    g = null;
    clearTimeout(longPressTimer);
    longPressTimer = null;
    if (!s) { stopHold3x(); return; }
    if (s.lockedTap) {
      if (!s.moved) {
        if (s.wasHidden) showVideoControls();
        else { clearTimeout(videoControlsTimer); videoPage.classList.add("video-controls-hidden"); }
      }
      return;
    }
    if (s.longPressed || s.mode === "hold3x") {
      stopHold3x();
      return;
    }
    const t = e.changedTouches[0];
    const dx = t.clientX - s.x;
    const dy = t.clientY - s.y;
    const dt = Date.now() - s.at;
    // 轻点判定: 快速双击暂停/播放(优先级高于单击), 单击延迟 270ms 切换控栏显隐
    if (!s.moved && !e.target.closest("#video-center-play")) {
      const now = Date.now();
      if (lastTap && (now - lastTap.at) <= 270 && Math.hypot(t.clientX - lastTap.x, t.clientY - lastTap.y) <= 64) {
        clearTimeout(singleTapTimer);
        singleTapTimer = null;
        lastTap = null;
        window.mhTogglePlay();
        showVideoHud(audio.paused ? "已暂停" : "继续播放", 700, audio.paused ? "pause" : "play");
        return;
      }
      lastTap = { at: now, x: t.clientX, y: t.clientY };
      const wasHidden = s.wasHidden;
      const fsNow = s.fs;
      clearTimeout(singleTapTimer);
      singleTapTimer = setTimeout(() => {
        singleTapTimer = null;
        lastTap = null;
        if (videoLocked || videoPage.classList.contains("hidden")) return;
        if (fsNow) {
          if (wasHidden) showVideoControls();
          else { clearTimeout(videoControlsTimer); videoPage.classList.add("video-controls-hidden"); }
        } else {
          if (wasHidden) videoPage.classList.remove("video-controls-hidden");
          else videoPage.classList.add("video-controls-hidden");
        }
      }, 270);
      return;
    }
    if (s.stageGestures) {
      if (s.mode === "seek") {
        videoScrubbing = false;
        window.mhSeekAt(s.targetTime);
        hideVideoHud(450);
        if (s.fs) showVideoControls();
      } else if (s.mode === "brightness" || s.mode === "volume") {
        hideVideoHud(450);
      }
      return;
    }
    // 非全屏滑动手势: 仅竖屏模式下启用(上滑下一个 / 下滑上一个 / 左滑进UP投稿 / 右滑返回)
    if (videoLayoutMode === "detail") return;
    if (dt >= 950) return;
    if (dy <= -55 && Math.abs(dy) > Math.abs(dx) * 1.25) {
      playStep(1);
    } else if (dy >= 55 && Math.abs(dy) > Math.abs(dx) * 1.25) {
      if (state.index <= 0) return;
      if (window.WatchRoom?.isMember()) WatchRoom.intent("prev", {});
      else playAt(state.index - 1);
    } else if (dx <= -60 && Math.abs(dx) > Math.abs(dy) * 1.25) {
      enterUpSpacePlaylist();
    } else if (dx >= 60 && Math.abs(dx) > Math.abs(dy) * 1.25 && upSpaceState) {
      exitUpSpacePlaylist();
    }
  }, { passive: true });

  pic.addEventListener("touchcancel", () => {
    stopHold3x();
    if (g && g.mode === "seek") videoScrubbing = false;
    g = null;
    hideVideoHud(0);
  }, { passive: true });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden && (hold3x || longPressTimer)) {
      stopHold3x();
      g = null;
    }
  });
})();

function isVideoSong(s) {
  return !!s && (s.source === "bilibili" || s.source === "douyin");
}
function videoUrl(s) {
  const shared = window.WatchRoom?.mediaUrl(s, "video", videoQuality);
  if (shared) return shared;
  const params = new URLSearchParams({source: s.source, id: s.id, kind: "video", extra: JSON.stringify(s.extra || {})});
  if (videoQuality != null && s.source === "bilibili") params.set("qn", videoQuality);
  return withTok("/proxy?" + params);
}
function openVideo(song) {
  const s = song || state.queue[state.index];
  if (!isVideoSong(s)) return;
  const freshOpen = videoPage.classList.contains("hidden");
  if (freshOpen && !videoFromInternalNav) videoBackStack = [];
  videoFromInternalNav = false;
  const titleText = s.title || "";
  const authorText = (s.artist || "").trim();
  $("video-title").textContent = titleText;
  $("video-info-title").textContent = titleText;
  $("video-top-author").textContent = authorText;
  const authorBtn = $("video-info-author");
  if (authorBtn) {
    authorBtn.textContent = authorText ? ("@" + authorText) : "";
    authorBtn.classList.toggle("hidden", !authorText);
  }
  const isBg = isBangumiSong(s);
  if (isBg) saveBangumiProgress(s);
  else activeBangumi = null;
  syncVideoDetailInfo(s);
  $("videopage").classList.remove("hidden");
  if (isBg) {
    if (freshOpen) {
      vdActiveTab = "intro";
      switchDetailTab("intro", true);
    }
    setVideoLayoutMode("detail", true);
  } else if (s.source === "douyin") {
    vdActiveTab = "intro";
    setVideoLayoutMode("vertical", true);
  } else if (freshOpen) {
    vdActiveTab = "intro";
    switchDetailTab("intro", true);
    setVideoLayoutMode(userPreferredVideoLayout || "vertical", true);
  } else {
    renderVdParts();
  }
  if (videoInBackground) {
    // 后台切集/连播时仅走纯音频流, 延迟加载视频轨与详情/弹幕, 避免高码率视频解码与并发请求拖垮后台播放和一起看
    deferredVideoSongKey = songKey(s);
    deferredDetailRefresh = true;
    vid.pause();
  } else {
    deferredVideoSongKey = "";
    deferredDetailRefresh = false;
    loadVideoDanmaku(s);
    syncMobileBiliForSong(s);
    syncVideoSettingsChips();
    const url = videoUrl(s);
    if (vid.getAttribute("src") !== url) {
      vid.src = url;
      loadVideoOptions(s);
    } else if (isBg) {
      ensureBangumiSeasonLoaded(s);
    } else if (s.source === "bilibili" && !videoParts.length) {
      loadVideoOptions(s);
    }
  }
  if (videoTimer) clearInterval(videoTimer);
  videoTimer = null;
  if (!window.WatchRoom?.active) {
    if (!videoInBackground) syncVideo();
    videoTimer = setInterval(syncVideo, 400);
  }
  paintPlaybackTime();
  showVideoControls();
  notifyBack();
}
function handleVideoBack() {
  if (isVideoFullscreen()) {
    exitVideoFullscreen();
    return;
  }
  if (videoBackStack.length) {
    const prev = videoBackStack.pop();
    if (prev.type === "up-space") {
      closeVideo(true);
      const upEl = $("up-space-page");
      if (upEl) {
        upPageState.open = true;
        upEl.classList.remove("hidden");
        notifyBack();
      }
      return;
    }
    if (prev.type === "video" && prev.queue && prev.queue[prev.index]) {
      videoFromInternalNav = true;
      mobBiliFeedCtx = prev.biliCtx || null;
      state.queue = prev.queue.slice();
      loadTrack(prev.index, true);
      if (prev.layout && !isBangumiSong(prev.queue[prev.index])) {
        setVideoLayoutMode(prev.layout, true);
      }
      return;
    }
  }
  closeVideo(false);
}
function closeVideo(keepStack) {
  if (!keepStack) videoBackStack = [];
  if (videoLocked) {
    videoLocked = false;
    videoPage.classList.remove("video-locked");
    $("video-lock-btn")?.setAttribute("aria-pressed", "false");
    const lbl = $("video-lock-label");
    if (lbl) lbl.textContent = "锁定";
  }
  resetVideoBrightness();
  closeSelect();
  closeVideoSettings();
  closeVdPartsPanel();
  closeBangumiDetailPanel();
  closeMobileBiliPanel();
  loadVideoDanmaku(null);
  videoPage.classList.add("hidden");
  if (isVideoFullscreen()) exitVideoFullscreen();
  clearTimeout(videoControlsTimer);
  if (videoTimer) { clearInterval(videoTimer); videoTimer = null; }
  vid.pause();
  if (vid.hasAttribute("src")) {
    vid.removeAttribute("src");
    vid.load();
  }
  videoScrubbing = false;
  notifyBack();
}
function syncVideo() {
  if (window.WatchRoom?.active || videoInBackground) return;
  const s = state.queue[state.index];
  if (!isVideoSong(s)) { closeVideo(); return; }
  if (audio.paused) { if (!vid.paused) vid.pause(); }
  else if (vid.paused) { vid.play().catch(() => {}); }
  vid.playbackRate = audio.playbackRate;
  if (vid.duration && Math.abs(vid.currentTime - audio.currentTime) > 0.7) {
    try { vid.currentTime = audio.currentTime; } catch (e) {}
  }
}

function paintPlaybackTime() {
  if (window.BiliLive?.isActive?.()) return;
  const room = window.WatchRoom;
  const clock = room?.active ? room.clock() : null;
  const pendingTime = (!clock && resumePending && !audio.currentTime) ? Number(resumePending.time) || 0 : null;
  const songDur = Number(state.queue[state.index]?.duration) || 0;
  const duration = clock?.duration || (Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : (pendingTime != null ? songDur : 0));
  const time = clock?.pos ?? (pendingTime != null ? pendingTime : audio.currentTime);
  if (!seekDragging) {
    $("pfill").style.width = (duration ? Math.min(1, time / duration) * 100 : 0) + "%";
    $("ptcur").textContent = fmt(time);
    $("ptdur").textContent = fmt(duration);
  }
  setToggleIcon(false);
  const ks = $("karaoke-room-status");
  if (ks) {
    if (clock && karaokeVisible()) {
      const member = !!room?.isMember();
      const restricted = member && !room.canControl();
      ks.textContent = "一起看 · " + clock.status_text + (restricted ? " · 仅房主可操作" : "");
    } else if (!clock) {
      ks.textContent = "";
    }
  }
  if (karaokeVisible()) {
    syncKaraoke();
  }
  const member = !!room?.isMember();
  const restricted = !!clock && member && !room.canControl();
  if ($("videopage").classList.contains("hidden")) {
    if (!clock) {
      videoPage.classList.remove("has-room-chat");
      $("video-room-status").textContent = "";
      for (const id of ["video-prev", "video-next", "video-fs-prev", "video-fs-next", "video-quality", "video-part", "lo-speed", "video-fs-speed-btn", "video-fs-quality-btn", "video-fs-part-btn"]) {
        if ($(id) && $(id).disabled) $(id).disabled = false;
      }
    }
    return;
  }
  tickVideoDanmaku();
  const bar = $("video-seek");
  bar.disabled = restricted || !duration;
  if (!videoScrubbing) {
    bar.max = duration;
    bar.value = time;
    bar.style.setProperty("--seek-pct", (duration ? Math.min(100, Math.max(0, (time / duration) * 100)) : 0) + "%");
    $("video-time").textContent = fmt(time);
  }
  $("video-duration").textContent = fmt(duration);
  const roomOpenBtn = $("watch-room-open");
  videoPage.classList.toggle("has-room-chat", !!(clock && roomOpenBtn && !roomOpenBtn.classList.contains("hidden")));
  $("video-room-status").textContent = clock ? clock.status_text + (restricted ? " · 仅房主可操作" : "") : "";
  for (const id of ["video-prev", "video-next", "video-fs-prev", "video-fs-next", "video-quality", "video-part", "lo-speed", "video-fs-speed-btn", "video-fs-quality-btn", "video-fs-part-btn"]) {
    if ($(id) && $(id).disabled !== restricted) $(id).disabled = restricted;
  }
}

async function loadVideoOptions(song) {
  const quality = $("video-quality");
  const parts = $("video-part");
  quality.replaceChildren();
  quality.classList.add("hidden");
  const isBg = isBangumiSong(song);
  const sameBgCached = isBg && activeBangumi && activeBangumi.songs?.length &&
    String(activeBangumi.season?.season_id || "") === String(song.extra?.season_id || "");
  if (!sameBgCached) {
    parts.replaceChildren();
    parts.classList.add("hidden");
    videoParts = [];
    videoPartsMeta = { kind: "parts", title: "分P选集" };
  }
  syncVideoSettingsChips();
  renderVdParts();
  if (song.source !== "bilibili") return;
  const room = window.WatchRoom;
  const metadataUrl = (kind, local) => room?.isMember() ? room.metadata(kind, song, videoQuality) : local;
  const ref = encodeURIComponent(song.id);
  const playInfo = "/api/bili/playinfo?id=" + ref + "&extra=" + encodeURIComponent(JSON.stringify(song.extra || {}));
  const [qualities, playlist] = await Promise.all([
    api(metadataUrl("qualities", playInfo + (videoQuality == null ? "" : "&qn=" + videoQuality))).catch(() => null),
    isBg
      ? ensureBangumiSeasonLoaded(song).catch(() => null)
      : api(metadataUrl("parts", "/api/playlist?source=bilibili&ref=" + ref)).catch(() => null),
  ]);
  const nowCur = state.queue[state.index];
  if (!nowCur || songKey(nowCur) !== songKey(song)) return;
  if (qualities?.qualities?.length) {
    const sorted = qualities.qualities.slice().sort((a, b) => Number(b.qn) - Number(a.qn));
    quality.replaceChildren(...sorted.map((item) => new Option(item.desc, item.qn)));
    const picked = Number(qualities.picked) || 0;
    const chosen = (videoQuality == null || videoQuality >= 127)
      ? (sorted.find((q) => Number(q.qn) === picked) || sorted[0])
      : (sorted.find((q) => Number(q.qn) <= Number(videoQuality)) || sorted[sorted.length - 1]);
    quality.value = String(chosen.qn);
  }
  if (!isBg && playlist?.songs?.length > 1) {
    videoParts = playlist.songs;
    videoPartsMeta = {
      kind: playlist.kind === "ugc_season" ? "ugc_season" : "parts",
      title: playlist.title || (playlist.kind === "ugc_season" ? "合集" : "分P选集"),
    };
    const isUgc = videoPartsMeta.kind === "ugc_season";
    parts.replaceChildren(...videoParts.map((part, index) => new Option((isUgc ? ("第" + (index + 1) + "集 ") : ("P" + (index + 1) + " ")) + part.title, index)));
    let curIdx = videoParts.findIndex((part) =>
      (isUgc && String(part.id) === String(song.id)) ||
      (song.extra?.cid && String(part.extra?.cid) === String(song.extra?.cid))
    );
    if (curIdx < 0) curIdx = 0;
    parts.value = String(curIdx);
  }
  syncVideoSettingsChips();
  renderVdParts();
}

$("video-play").onclick = window.mhTogglePlay;
$("video-prev").onclick = () => { closeVideoSettings(); window.mhPrev(); };
$("video-next").onclick = () => { closeVideoSettings(); window.mhNext(); };
$("video-fs-prev").onclick = () => { window.mhPrev(); showVideoControls(); };
$("video-fs-next").onclick = () => { window.mhNext(); showVideoControls(); };
$("video-seek").oninput = (event) => {
  videoScrubbing = true;
  const max = Number(event.target.max) || 0;
  event.target.style.setProperty("--seek-pct", (max ? Math.min(100, Math.max(0, (Number(event.target.value) / max) * 100)) : 0) + "%");
  $("video-time").textContent = fmt(event.target.value);
};
$("video-seek").onchange = (event) => {
  videoScrubbing = false;
  window.mhSeekAt(event.target.value);
  showVideoControls();
};
$("video-seek").onpointercancel = () => { videoScrubbing = false; showVideoControls(); };
$("lo-speed").onchange = (event) => {
  const rate = Number(event.target.value);
  watchIntent("set_rate", () => { audio.playbackRate = vid.playbackRate = rate; }, {rate});
  syncVideoSettingsChips();
};
$("video-quality").onchange = (event) => {
  const qn = Number(event.target.value);
  watchIntent("media_reload", () => {
    videoQuality = qn;
    openVideo();
  }, {qn});
  syncVideoSettingsChips();
};
$("video-part").onchange = (event) => {
  selectVdPartOrEpisode(Number(event.target.value));
};

window.MusicHubPlayer = {
  audio, state, songKey, tick: paintPlaybackTime,
  enterLiveFeed(liveSong, liveList) {
    if (!liveSong) return;
    const list = Array.isArray(liveList) && liveList.length ? liveList.slice() : [liveSong];
    let idx = list.findIndex((x) => songKey(x) === songKey(liveSong));
    if (idx < 0) {
      list.unshift(liveSong);
      idx = 0;
    }
    state.liveQueue = list;
    state.liveIndex = idx;
  },
  updateLiveFeedItem(liveSong) {
    if (!liveSong || !Array.isArray(state.liveQueue) || !state.liveQueue.length) return;
    const idx = state.liveQueue.findIndex((x) => songKey(x) === songKey(liveSong));
    if (idx >= 0) state.liveQueue[idx] = Object.assign({}, state.liveQueue[idx], liveSong);
  },
  exitLiveFeed() {
    state.liveIndex = -1;
    if (state.sheetTab === "live") state.sheetTab = "queue";
  },
  restorePlayerBar() {
    $("player")?.classList.remove("live-mode", "live-paused");
    const s = state.queue[state.index];
    if (s) {
      updatePlayerBar(s);
      paintPlaybackTime();
      setToggleIcon(false);
    } else {
      $("pcover").textContent = "♪";
      $("ptitle").textContent = "未在播放";
      $("partist").textContent = "—";
      $("pfill").style.width = "0";
      $("ptcur").textContent = "0:00";
      $("ptdur").textContent = "0:00";
      setToggleIcon(false);
      pushMedia(true);
    }
  },
};
window.WatchRoomMedia = {
  song: () => state.queue[state.index],
  queue: () => state.queue,
  isOpen: () => !videoPage.classList.contains("hidden") || karaokeVisible(),
  video: () => videoInBackground || videoPage.classList.contains("hidden") ? null : vid,
  audioOnly: () => videoInBackground,
  panelChanged(open) {
    notifyBack();
    showVideoControls();
    window.MHNative?.setWatchDiscovery?.(open);
  },
  restoreHost: true,
  lanAddresses() {
    const native = window.MHNative;
    if (!native || typeof native.watchLanAddresses !== "function") return undefined;
    return String(native.watchLanAddresses() || "").split(",").filter(Boolean);
  },
  save: () => ({queue: state.queue.slice(), index: state.index,
    time: resumePending?.time ?? audio.currentTime,
    duration: (Number.isFinite(audio.duration) && audio.duration > 0) ? audio.duration : (Number(state.queue[state.index]?.duration) || 0),
    rate: audio.playbackRate, quality: videoQuality}),
  fetch(url, options) {
    const headers = Object.assign({}, options.headers, {"X-MH-Token": TOKEN});
    return fetch(url, Object.assign({}, options, {headers}));
  },
  apply(snapshot, showPlayer) {
    state.queue = snapshot.feedQueue;
    audio.playbackRate = snapshot.rate;
    $("lo-speed").value = String(snapshot.rate);
    videoQuality = snapshot.qn;
    syncVideoSettingsChips();
    loadTrack(snapshot.index, false, showPlayer);
    if (!$("sheet")?.classList.contains("hidden")) renderQueueSheet();
    setToggleIcon(false);
    paintPlaybackTime();
  },
  close() {
    if (!videoPage.classList.contains("hidden")) closeVideo();
    if (karaokeVisible()) closeKaraoke();
  },
  clear(hadSong) {
    closeVideo();
    closeKaraoke();
    audio.pause();
    state.playing = false;
    if (hadSong) {
      state.queue = [];
      state.index = -1;
      resumePending = null;
      lastPosition = 0;
      reloadStream = false;
      audio.removeAttribute("src");
      audio.load();
      $("player")?.classList.remove("live-mode", "live-paused");
      $("pcover").textContent = "♪";
      $("ptitle").textContent = "尚未点播";
      $("partist").textContent = "—";
      $("pfill").style.width = "0";
      $("ptcur").textContent = "0:00";
      $("ptdur").textContent = "0:00";
      setToggleIcon(false);
      pushMedia(true);
      markRows();
      if (!$("sheet")?.classList.contains("hidden")) renderQueueSheet();
    }
  },
  restore(saved) {
    this.clear(true);
    state.queue = saved.queue;
    state.index = saved.index;
    videoQuality = saved.quality;
    audio.playbackRate = saved.rate;
    $("lo-speed").value = String(saved.rate);
    refreshSelects();
    syncVideoSettingsChips();
    $("player")?.classList.remove("live-mode", "live-paused");
    videoPage.classList.remove("has-room-chat");
    if ($("video-room-status")) $("video-room-status").textContent = "";
    if ($("karaoke-room-status")) $("karaoke-room-status").textContent = "";
    for (const id of ["video-prev", "video-next", "video-fs-prev", "video-fs-next", "video-quality", "video-part", "lo-speed", "video-fs-speed-btn", "video-fs-quality-btn", "video-fs-part-btn"]) {
      if ($(id)) $(id).disabled = false;
    }
    const song = state.queue[state.index];
    if (song) {
      const t = Number(saved.time) || 0;
      const dur = Number(saved.duration) || Number(song.duration) || 0;
      resumePending = t > 0 ? {time: t} : null;
      lastPosition = t;
      audio.src = proxyUrl(song);
      updatePlayerBar(song);
      $("ptcur").textContent = fmt(t);
      $("ptdur").textContent = fmt(dur);
      $("pfill").style.width = (dur ? Math.min(1, t / dur) * 100 : 0) + "%";
    } else {
      $("pcover").textContent = "♪";
      $("ptitle").textContent = "未在播放";
      $("partist").textContent = "—";
      $("pfill").style.width = "0";
      $("ptcur").textContent = "0:00";
      $("ptdur").textContent = "0:00";
      resumePending = null;
      lastPosition = 0;
      pushMedia(true);
    }
    setToggleIcon(false);
    markRows();
    paintPlaybackTime();
    if (!$("sheet")?.classList.contains("hidden")) renderQueueSheet();
  },
  select(song, list, qn, showPlayer) {
    videoQuality = qn;
    state.queue = uniqueSongs(list.slice());
    let index = state.queue.findIndex((item) => songKey(item) === songKey(song));
    if (index < 0) index = state.queue.push(song) - 1;
    loadTrack(index, true, showPlayer);
  },
  step: playStep,
  rate(value) {
    audio.playbackRate = vid.playbackRate = value;
    const sel = $("lo-speed");
    if (sel && Array.from(sel.options || []).some((opt) => opt.value === String(value))) {
      sel.value = String(value);
      refreshSelects();
      syncVideoSettingsChips();
    }
  },
  quality(qn) {
    videoQuality = qn;
    if (!videoPage.classList.contains("hidden")) openVideo();
  },
};

/* ---------------- 移动端 B站播放器互动(点赞 / 投币面板 / 独立评论区含楼中楼 / 独立相关推荐) ---------------- */
const MB_LIKE_SVG = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M7 22V10.5l4.4-7.9c.7-1.1 2.2-.8 2.5.4.2.8.1 1.7-.2 2.5L13 8h6.2c1.4 0 2.4 1.3 2.1 2.7l-1.5 7.6c-.2 1.2-1.3 2.1-2.5 2.1H7Z"/><rect x="2.5" y="10" width="3.5" height="11.5" rx="1.2"/></svg>';
const mb = {
  song: null, stat: null, statSeq: 0,
  sort: 2, page: 0, end: false, loading: false, cmtReqId: 0, relReqId: 0,
  items: [], myMid: "", replyTo: null, sending: false, likeSending: false,
  cmtFor: null, relFor: null,
  coinSelected: 2, coinSending: false, coinBalance: null,
};
function mbFmtCount(n) {
  n = Number(n) || 0;
  if (n >= 10000) return (n / 10000).toFixed(1).replace(/\.0$/, "") + "万";
  return n ? String(n) : "";
}
function mbCmtTime(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000), diff = (Date.now() - d.getTime()) / 1000;
  if (diff < 3600) return Math.max(1, Math.floor(diff / 60)) + "分钟前";
  if (diff < 86400) return Math.floor(diff / 3600) + "小时前";
  if (diff < 86400 * 30) return Math.floor(diff / 86400) + "天前";
  return (d.getMonth() + 1) + "月" + d.getDate() + "日";
}
function mbCurrentBiliSong() {
  const s = state.queue[state.index];
  return (s && s.source === "bilibili") ? s : null;
}
function mbCurrentCommentSong() {
  const s = state.queue[state.index];
  return (s && (s.source === "bilibili" || s.source === "douyin")) ? s : null;
}
function mbPaintStats(st) {
  const liked = !!(st && st.liked);
  const coined = !!(st && st.coined);
  const likeText = (st && st.like) ? mbFmtCount(st.like) : "点赞";
  const coinText = (st && st.coin) ? mbFmtCount(st.coin) : "投币";
  const cmtText = (st && st.reply) ? mbFmtCount(st.reply) : "评论";
  const cmtNum = (st && st.reply) ? mbFmtCount(st.reply) : "";
  for (const id of ["mb-like", "vd-like"]) $(id)?.classList.toggle("liked", liked);
  for (const id of ["mb-coin", "vd-coin"]) $(id)?.classList.toggle("coined", coined);
  if ($("mb-like-n")) $("mb-like-n").textContent = likeText;
  if ($("vd-like-n")) $("vd-like-n").textContent = likeText;
  if ($("mb-coin-n")) $("mb-coin-n").textContent = coinText;
  if ($("vd-coin-n")) $("vd-coin-n").textContent = coinText;
  if ($("mb-cmt-n")) $("mb-cmt-n").textContent = cmtText;
  if ($("vd-cmt-n")) $("vd-cmt-n").textContent = cmtText;
  if ($("mb-cmt-total")) $("mb-cmt-total").textContent = cmtNum;
  if ($("vd-cmt-count")) $("vd-cmt-count").textContent = cmtNum;
  const statsEl = $("vd-stats");
  if (statsEl) {
    const parts = [];
    if (st && st.view) parts.push("播放 " + mbFmtCount(st.view));
    if (st && st.danmaku) parts.push("弹幕 " + mbFmtCount(st.danmaku));
    if (st && st.pubdate) parts.push(fmtVdPubDate(st.pubdate));
    statsEl.textContent = parts.join("  ·  ");
  }
  const cur = state.queue[state.index];
  const isBili = !!(cur && cur.source === "bilibili");
  const isBg = isBangumiSong(cur);
  const descEl = $("vd-desc");
  if (descEl) {
    if (isBili && st) {
      const meta = [];
      if (st.bvid || cur.id) meta.push(st.bvid || cur.id);
      if (st.tname) meta.push(st.tname);
      const rawDesc = (st.desc && st.desc !== "-") ? st.desc : (isBg ? (activeBangumi?.season?.evaluate || "") : "");
      const body = rawDesc || "暂无简介";
      descEl.innerHTML =
        (meta.length ? '<div class="vd-desc-meta">' + meta.map((m) => "<span>" + esc(m) + "</span>").join("") + "</div>" : "") +
        '<div class="vd-desc-body">' + esc(body) + "</div>";
    } else if (isBg && activeBangumi?.season?.evaluate) {
      descEl.innerHTML = '<div class="vd-desc-body">' + esc(activeBangumi.season.evaluate) + "</div>";
    } else {
      descEl.innerHTML = '<div class="vd-desc-body">' + esc(cur ? (cur.title || "暂无简介") : "暂无简介") + "</div>";
    }
  }
  if (isBili && !isBg && st) {
    if (st.up_face) setUpAvatarEl($("vd-up-avatar"), st.up_face, st.up_name || cur.artist);
    if (st.up_name && $("vd-up-name")) $("vd-up-name").textContent = st.up_name;
    if ($("vd-up-sub")) {
      const subParts = [];
      if (st.up_fans != null) subParts.push(mbFmtCount(st.up_fans) + "粉丝");
      if (st.up_videos) subParts.push(st.up_videos + "视频");
      $("vd-up-sub").textContent = subParts.join("  ");
    }
    paintVideoUpFollow(!!st.following, !!st.is_self, true);
  } else {
    paintVideoUpFollow(false, false, isBili && !isBg);
  }
}
function mbCmtTarget() {
  const inDetail = videoLayoutMode === "detail" && !isVideoFullscreen() && $("mb-cmt-mask").classList.contains("hidden");
  return inDetail
    ? { list: $("vd-cmt-list"), inp: $("vd-cmt-text"), send: $("vd-cmt-send"), tip: $("vd-reply-tip") }
    : { list: $("mb-cmt-list"), inp: $("mb-cmt-text"), send: $("mb-cmt-send"), tip: $("mb-reply-tip") };
}
async function syncMobileBiliForSong(s) {
  const isBili = !!(s && s.source === "bilibili");
  const isDouyin = !!(s && s.source === "douyin");
  $("mb-actions").classList.toggle("hidden", !isBili);
  for (const el of document.querySelectorAll(".vrail-bili")) {
    if (el.id === "mb-cmt") el.classList.toggle("hidden", !(isBili || isDouyin));
    else el.classList.toggle("hidden", !isBili);
  }
  if (!isBili) {
    mb.song = isDouyin ? s : null;
    mb.stat = null;
    mb.cmtFor = null;
    mb.relFor = null;
    paintVideoUpFollow(false, false, false);
    if (!isDouyin) {
      closeMobileBiliPanel();
    } else {
      closeMobileRelPanel();
      closeMobileCoinPanel();
      const dyCnt = Number(s.extra && s.extra.comment_count || 0);
      if ($("mb-cmt-n")) $("mb-cmt-n").textContent = dyCnt ? mbFmtCount(dyCnt) : "评论";
      if ($("mb-cmt-total")) $("mb-cmt-total").textContent = dyCnt ? mbFmtCount(dyCnt) : "";
      if (!$("mb-cmt-mask").classList.contains("hidden")) mbLoadComments(false);
    }
    if ($("vd-rel-list")) $("vd-rel-list").innerHTML = "";
    return;
  }
  const same = mb.song && songKey(mb.song) === songKey(s);
  mb.song = s;
  if (!same) {
    mb.stat = null;
    mb.cmtFor = null;
    mb.relFor = null;
    mb.replyTo = null;
    $("mb-reply-tip")?.classList.add("hidden");
    $("vd-reply-tip")?.classList.add("hidden");
    mbPaintStats(null);
  }
  const seq = ++mb.statSeq;
  try {
    const url = window.WatchRoom?.isMember()
      ? WatchRoom.metadata("stats", s)
      : "/api/bili/stats?id=" + encodeURIComponent(s.id) +
        "&extra=" + encodeURIComponent(JSON.stringify(s.extra || {}));
    const j = await api(url);
    if (seq !== mb.statSeq || mbCurrentBiliSong() !== s) return;
    if (!j.error) {
      mb.stat = j;
      mbPaintStats(j);
    }
  } catch (e) {}
  if (!same) {
    const cmtDrawerOpen = !$("mb-cmt-mask").classList.contains("hidden");
    const relDrawerOpen = !$("mb-rel-mask").classList.contains("hidden");
    const inDetail = videoLayoutMode === "detail" && !isVideoFullscreen();
    if (cmtDrawerOpen || (inDetail && vdActiveTab === "cmt")) mbLoadComments(false);
    if (relDrawerOpen || (inDetail && vdActiveTab === "intro")) mbLoadRelated(true);
  }
}
function openMobileCmtPanel() {
  const s = mbCurrentCommentSong();
  if (!s) return;
  const isDouyin = s.source === "douyin";
  closeMobileRelPanel();
  closeMobileCoinPanel();
  closeVideoSettings();
  $("mb-sort")?.classList.toggle("hidden", isDouyin);
  $("mb-cmt-input")?.classList.toggle("hidden", isDouyin);
  $("mb-cmt-mask").classList.remove("hidden");
  if (!mb.cmtFor || songKey(mb.cmtFor) !== songKey(s) || !$("mb-cmt-list").querySelector(".mb-cmt-item")) {
    mbLoadComments(false);
  }
  showVideoControls();
  notifyBack();
}
function closeMobileCmtPanel() {
  const mask = $("mb-cmt-mask");
  if (!mask || mask.classList.contains("hidden")) return;
  $("mb-cmt-text").blur();
  mask.classList.add("hidden");
  showVideoControls();
  notifyBack();
}
function openMobileRelPanel() {
  const s = mbCurrentBiliSong();
  if (!s) return;
  closeMobileCmtPanel();
  closeMobileCoinPanel();
  closeVideoSettings();
  $("mb-rel-mask").classList.remove("hidden");
  mbLoadRelated(false);
  showVideoControls();
  notifyBack();
}
function closeMobileRelPanel() {
  const mask = $("mb-rel-mask");
  if (!mask || mask.classList.contains("hidden")) return;
  mask.classList.add("hidden");
  showVideoControls();
  notifyBack();
}
function paintCoinBalance() {
  const el = $("mb-coin-balance");
  if (!el) return;
  if (mb.coinBalance != null && Number.isFinite(Number(mb.coinBalance))) {
    el.innerHTML = "(现有硬币: <b>" + esc(String(mb.coinBalance)) + "</b>)";
  } else {
    el.textContent = "";
  }
}
function selectCoinCount(n) {
  mb.coinSelected = n === 1 ? 1 : 2;
  document.querySelectorAll("#mb-coin-panel .mh-coin-card").forEach((c) => {
    c.classList.toggle("active", Number(c.dataset.coinN) === mb.coinSelected);
  });
}
async function openMobileCoinPanel() {
  const s = mbCurrentBiliSong();
  if (!s) return;
  if (mb.stat && Number(mb.stat.coined) >= 2) {
    toast("已经投过 2 枚硬币啦");
    return;
  }
  closeMobileCmtPanel();
  closeMobileRelPanel();
  closeVideoSettings();
  const already = Number(mb.stat && mb.stat.coined) || 0;
  const maxAdd = already >= 1 ? 1 : 2;
  const card2 = document.querySelector('#mb-coin-panel .mh-coin-card[data-coin-n="2"]');
  if (card2) card2.disabled = maxAdd < 2;
  selectCoinCount(maxAdd >= 2 ? 2 : 1);
  const likeBox = $("mb-coin-like");
  if (likeBox) likeBox.checked = !(mb.stat && mb.stat.liked);
  const hint = $("mb-coin-hint");
  if (hint) hint.textContent = already ? ("已投 " + already + " 枚，最多再投 1 枚") : "";
  paintCoinBalance();
  $("mb-coin-mask").classList.remove("hidden");
  showVideoControls();
  notifyBack();
  try {
    const st = await api("/api/bili/status");
    if (st && st.logged_in && st.money != null) {
      mb.coinBalance = st.money;
      paintCoinBalance();
    }
  } catch (e) {}
}
function closeMobileCoinPanel() {
  const mask = $("mb-coin-mask");
  if (!mask || mask.classList.contains("hidden")) return;
  mask.classList.add("hidden");
  showVideoControls();
  notifyBack();
}
function closeMobileBiliPanel() {
  closeMobileCmtPanel();
  closeMobileRelPanel();
  closeMobileCoinPanel();
}
function mbFindCmt(rpid) {
  const key = String(rpid);
  for (const c of mb.items) {
    if (String(c.rpid) === key) return { item: c, root: c, isSub: false };
    for (const sub of (c.sub_replies || [])) {
      if (String(sub.rpid) === key) return { item: sub, root: c, isSub: true };
    }
  }
  return null;
}
function mbRenderSubEl(sub, rootRpid) {
  const el = document.createElement("div");
  el.className = "mb-cmt-sub-item";
  el.dataset.rpid = sub.rpid;
  el.dataset.root = rootRpid;
  const mine = mb.myMid && String(sub.mid) === mb.myMid;
  el.innerHTML =
    '<img class="mb-cmt-sub-face" loading="lazy" src="' + esc(coverUrl(sub.face || "")) + '" onerror="this.style.visibility=\'hidden\'">' +
    '<div class="mb-cmt-body"><div class="mb-cmt-name">' + esc(sub.name) + (mine ? '<span class="mb-cmt-mine">我</span>' : "") + "</div>" +
    '<div class="mb-cmt-msg">' + esc(sub.msg) + "</div>" +
    '<div class="mb-cmt-meta"><span>' + mbCmtTime(sub.time) + "</span>" +
    '<button class="mb-cmt-btn' + (sub.liked ? " on" : "") + '" type="button" data-act="like">' + MB_LIKE_SVG + '<b>' + (mbFmtCount(sub.like) || "0") + "</b></button>" +
    '<button class="mb-cmt-btn" type="button" data-act="reply">回复</button>' +
    (mine ? '<button class="mb-cmt-btn del" type="button" data-act="del">删除</button>' : "") +
    "</div></div>";
  return el;
}
function mbPaintSubs(c, itemEl) {
  let box = itemEl.querySelector(".mb-cmt-subs");
  const subs = c.sub_replies || [];
  const total = Math.max(Number(c._subTotal || c.reply || 0), subs.length);
  if (!subs.length && !total) { if (box) box.remove(); return; }
  if (!box) {
    box = document.createElement("div");
    box.className = "mb-cmt-subs";
    itemEl.querySelector(".mb-cmt-body").appendChild(box);
  }
  box.innerHTML = "";
  for (const sub of subs) box.appendChild(mbRenderSubEl(sub, c.rpid));
  const remain = total - subs.length;
  const hasMore = c._subPage ? !c._subEnd : (total > subs.length || (total > 0 && !subs.length));
  if (hasMore) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "mb-cmt-sub-more";
    b.dataset.act = "more-replies";
    b.textContent = c._subLoading
      ? "回复加载中…"
      : (c._subPage
          ? (remain > 0 ? "查看更多回复（剩余 " + mbFmtCount(remain) + " 条）" : "查看更多回复")
          : ("展开共 " + (mbFmtCount(total) || total) + " 条回复"));
    b.disabled = !!c._subLoading;
    box.appendChild(b);
  }
}
async function mbLoadSubReplies(c, itemEl, reset) {
  const s = mbCurrentBiliSong();
  if (!s || !c || c._subLoading) return;
  const nextPage = reset ? 1 : ((c._subPage || 0) + 1);
  c._subLoading = true;
  mbPaintSubs(c, itemEl);
  try {
    const url = window.WatchRoom?.isMember()
      ? WatchRoom.metadata("cmt_replies", s) + "&root=" + encodeURIComponent(c.rpid) + "&page=" + nextPage + "&size=10"
      : "/api/bili/cmt_replies?id=" + encodeURIComponent(s.id) +
        "&extra=" + encodeURIComponent(JSON.stringify(s.extra || {})) +
        "&root=" + encodeURIComponent(c.rpid) + "&page=" + nextPage + "&size=10";
    const j = await api(url);
    if (mbCurrentBiliSong() !== s) return;
    if (j.error) throw new Error(j.error);
    if (j.my_mid) mb.myMid = String(j.my_mid);
    const incoming = j.replies || [];
    if (nextPage === 1) {
      c.sub_replies = incoming.slice();
    } else {
      const seen = new Set((c.sub_replies || []).map((x) => String(x.rpid)));
      for (const sr of incoming) {
        if (!seen.has(String(sr.rpid))) c.sub_replies.push(sr);
      }
    }
    c._subPage = nextPage;
    c._subTotal = Math.max(Number(j.total || 0), Number(c.reply || 0), c.sub_replies.length);
    c.reply = c._subTotal;
    c._subEnd = !j.has_more || !incoming.length;
    const replyBtn = itemEl.querySelector(":scope > .mb-cmt-body > .mb-cmt-meta [data-act='reply']");
    if (replyBtn) replyBtn.textContent = "回复" + (c.reply ? " " + mbFmtCount(c.reply) : "");
  } catch (e) {
    toast("回复加载失败");
  } finally {
    c._subLoading = false;
    if (itemEl.isConnected) mbPaintSubs(c, itemEl);
  }
}
function mbRenderCmtEl(c) {
  c.sub_replies = Array.isArray(c.sub_replies) ? c.sub_replies : [];
  c._subPage = 0;
  c._subTotal = Number(c.reply || 0);
  c._subEnd = false;
  c._subLoading = false;
  const el = document.createElement("div");
  el.className = "mb-cmt-item";
  el.dataset.rpid = c.rpid;
  const mine = mb.myMid && String(c.mid) === mb.myMid;
  el.innerHTML =
    '<img class="mb-cmt-face" loading="lazy" src="' + esc(coverUrl(c.face || "")) + '" onerror="this.style.visibility=\'hidden\'">' +
    '<div class="mb-cmt-body"><div class="mb-cmt-name">' + esc(c.name) + (mine ? '<span class="mb-cmt-mine">我</span>' : "") + "</div>" +
    '<div class="mb-cmt-msg">' + esc(c.msg) + "</div>" +
    '<div class="mb-cmt-meta"><span>' + mbCmtTime(c.time) + "</span>" +
    '<button class="mb-cmt-btn' + (c.liked ? " on" : "") + '" type="button" data-act="like">' + MB_LIKE_SVG + '<b>' + (mbFmtCount(c.like) || "0") + "</b></button>" +
    '<button class="mb-cmt-btn" type="button" data-act="reply">回复' + (c.reply ? " " + mbFmtCount(c.reply) : "") + "</button>" +
    (mine ? '<button class="mb-cmt-btn del" type="button" data-act="del">删除</button>' : "") +
    "</div></div>";
  mbPaintSubs(c, el);
  return el;
}
async function mbLoadComments(more) {
  const s = mbCurrentCommentSong();
  if (!s || (more && (mb.loading || mb.end))) return;
  const isDouyin = s.source === "douyin";
  const reqId = ++mb.cmtReqId, sort = mb.sort, page = more ? mb.page + 1 : 1;
  const nextCur = more ? Number(mb.nextCursor || 0) : 0;
  const current = () => reqId === mb.cmtReqId && mbCurrentCommentSong() === s && (isDouyin || mb.sort === sort);
  mb.loading = true;
  const list = mbCmtTarget().list;
  if (!list) { mb.loading = false; return; }
  if (!more) {
    list.innerHTML = '<div class="mb-empty">评论加载中…</div>';
    mb.page = 0;
    mb.nextCursor = 0;
    mb.seenRpids = new Set();
    mb.end = false;
  }
  try {
    let url;
    if (isDouyin) {
      const curParam = "&cursor=" + nextCur + "&count=20";
      url = window.WatchRoom?.isMember()
        ? WatchRoom.metadata("comments", s) + curParam
        : "/api/douyin/comments?id=" + encodeURIComponent(s.id) + curParam;
    } else {
      const curParam = "&sort=" + sort + "&page=" + page + "&next=" + nextCur;
      url = window.WatchRoom?.isMember()
        ? WatchRoom.metadata("comments", s) + curParam
        : "/api/bili/comments?id=" + encodeURIComponent(s.id) +
          "&extra=" + encodeURIComponent(JSON.stringify(s.extra || {})) +
          curParam;
    }
    const j = await api(url);
    if (!current()) return;
    if (j.error) throw new Error(j.error);
    mb.cmtFor = s;
    mb.page = page;
    if (isDouyin) {
      mb.nextCursor = Number(j.cursor || 0);
      if (j.total != null && $("mb-cmt-total")) $("mb-cmt-total").textContent = mbFmtCount(j.total);
      const items = j.comments || [];
      if (!more) { list.innerHTML = ""; mb.items = []; mb.seenRpids = new Set(); }
      const seen = mb.seenRpids || (mb.seenRpids = new Set());
      let added = 0;
      for (const c of items) {
        const cid = String(c.id || c.cid || (c.user + "|" + c.text));
        if (seen.has(cid)) continue;
        seen.add(cid);
        added++;
        const el = document.createElement("div");
        el.className = "mb-cmt-item";
        const av = c.avatar ? coverUrl(c.avatar) : "";
        const timeStr = c.time ? mbCmtTime(c.time) : "";
        const likeStr = c.likes ? mbFmtCount(c.likes) : "";
        el.innerHTML =
          (av ? '<img class="mb-cmt-av" src="' + esc(av) + '" alt="" onerror="this.style.visibility=\'hidden\'">' : '<div class="mb-cmt-av"></div>') +
          '<div class="mb-cmt-body">' +
          '<div class="mb-cmt-u">' + esc(c.user || "抖音用户") + "</div>" +
          '<div class="mb-cmt-t">' + esc(c.text || "") + "</div>" +
          '<div class="mb-cmt-ops"><span>' + esc(timeStr) + "</span>" +
          (likeStr ? '<span>♥ ' + esc(likeStr) + "</span>" : "") +
          "</div></div>";
        list.appendChild(el);
      }
      if (!seen.size && !more) list.innerHTML = '<div class="mb-empty">' + esc(j.error || "暂无评论") + "</div>";
      mb.end = !j.has_more || (more && added === 0);
      return;
    }
    mb.nextCursor = Number(j.next || 0);
    if (j.my_mid) mb.myMid = String(j.my_mid);
    const items = j.comments || [];
    if (!more) { list.innerHTML = ""; mb.items = []; mb.seenRpids = new Set(); }
    const seen = mb.seenRpids || (mb.seenRpids = new Set());
    let added = 0;
    for (const c of items) {
      const k = String(c.rpid);
      if (seen.has(k)) continue;
      seen.add(k);
      added++;
      mb.items.push(c);
      list.appendChild(mbRenderCmtEl(c));
    }
    if (!mb.items.length && !more) list.innerHTML = '<div class="mb-empty">暂无评论</div>';
    mb.end = !!(j.is_end || j.cursor) || (more && added === 0) || (more && !mb.nextCursor);
  } catch (e) {
    if (current() && !more) list.innerHTML = '<div class="mb-empty">' + esc(e.message || "评论加载失败") + "</div>";
  } finally {
    if (reqId === mb.cmtReqId) mb.loading = false;
  }
}
function mbPaintRelInto(container, songs) {
  if (!container) return;
  if (!songs.length) { container.innerHTML = '<div class="mb-empty">暂无相关推荐</div>'; return; }
  container.innerHTML = "";
  songs.forEach((r, idx) => {
    const el = document.createElement("div");
    el.className = "mb-rel-item";
    el.innerHTML =
      '<img class="mb-rel-cover" loading="lazy" src="' + esc(coverUrl(r.cover || "")) + '" onerror="this.style.visibility=\'hidden\'">' +
      '<div class="mb-rel-meta"><div class="mb-rel-title">' + esc(r.title || "") + "</div>" +
      '<div class="mb-rel-sub">' + esc(r.artist || "") + (r.duration ? " · " + fmt(r.duration) : "") + "</div></div>";
    el.onclick = () => {
      closeMobileRelPanel();
      const cur = state.queue[state.index];
      if (cur && isVideoSong(cur)) {
        videoBackStack.push({
          type: "video",
          queue: state.queue.slice(),
          index: state.index,
          layout: videoLayoutMode,
          biliCtx: mobBiliFeedCtx ? Object.assign({}, mobBiliFeedCtx) : null,
        });
        if (videoBackStack.length > 20) videoBackStack.shift();
        videoFromInternalNav = true;
      }
      playFrom(songs, idx);
    };
    container.appendChild(el);
  });
}
async function mbLoadRelated(force) {
  const s = mbCurrentBiliSong();
  if (!s) return;
  const targets = [$("mb-rel-list"), $("vd-rel-list")].filter(Boolean);
  if (!force && mb.relFor && songKey(mb.relFor) === songKey(s) && targets.every((t) => t.querySelector(".mb-rel-item"))) return;
  const reqId = ++mb.relReqId;
  const current = () => reqId === mb.relReqId && mbCurrentBiliSong() === s;
  targets.forEach((t) => { t.innerHTML = '<div class="mb-empty">相关推荐加载中…</div>'; });
  try {
    const j = await api("/api/bili/recommend?bvid=" + encodeURIComponent(s.id) + "&limit=30");
    if (!current()) return;
    if (j.error) throw new Error(j.error);
    const songs = j.songs || [];
    mb.relFor = s;
    targets.forEach((t) => mbPaintRelInto(t, songs));
  } catch (e) {
    if (current()) targets.forEach((t) => { t.innerHTML = '<div class="mb-empty">相关推荐加载失败</div>'; });
  }
}
async function mbDoCoin(s, n, selectLike) {
  if (mb.coinSending) return;
  mb.coinSending = true;
  const btn = $("mb-coin-submit");
  if (btn) { btn.disabled = true; btn.textContent = "投币中…"; }
  try {
    const j = await api("/api/bili/coin", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: s.id, extra: s.extra || {}, multiply: n, select_like: selectLike ? 1 : 0 }),
    });
    if (mbCurrentBiliSong() !== s) return;
    if (j.ok) {
      if (!mb.stat) mb.stat = { like: 0, coin: 0, reply: 0, coined: 0, liked: false };
      mb.stat.coined = Number(mb.stat.coined || 0) + n;
      mb.stat.coin = Number(mb.stat.coin || 0) + n;
      if (selectLike && !mb.stat.liked) {
        mb.stat.liked = true;
        mb.stat.like = Number(mb.stat.like || 0) + 1;
      }
      if (mb.coinBalance != null && Number.isFinite(Number(mb.coinBalance))) {
        mb.coinBalance = Math.max(0, Number((Number(mb.coinBalance) - n).toFixed(1)));
      }
      mbPaintStats(mb.stat);
      closeMobileCoinPanel();
      toast("投币成功 ×" + n + (selectLike ? "（已同时点赞）" : ""));
    } else toast(j.error || "投币失败");
  } catch (e) {
    toast("投币失败");
  } finally {
    mb.coinSending = false;
    if (btn) { btn.disabled = false; btn.textContent = "投币"; }
  }
}
async function mbSendComment() {
  const s = mbCurrentBiliSong();
  if (!s || mb.sending) return;
  const tgt = mbCmtTarget();
  const inp = tgt.inp;
  if (!inp) return;
  let text = inp.value.trim();
  if (!text) return;
  const replyCtx = mb.replyTo ? Object.assign({}, mb.replyTo) : null;
  if (replyCtx && replyCtx.isSub && replyCtx.name && !text.startsWith("回复 @")) {
    text = "回复 @" + replyCtx.name + " :" + text;
  }
  mb.sending = true;
  if (tgt.send) tgt.send.disabled = true;
  try {
    const j = await api("/api/bili/cmt_post", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: s.id, extra: s.extra || {}, text,
        root: replyCtx ? replyCtx.root : 0,
        parent: replyCtx ? replyCtx.parent : 0,
      }),
    });
    if (j.ok) {
      inp.value = "";
      mb.replyTo = null;
      $("mb-reply-tip")?.classList.add("hidden");
      $("vd-reply-tip")?.classList.add("hidden");
      toast("发送成功");
      if (replyCtx && replyCtx.root) {
        const rootCmt = mb.items.find((x) => String(x.rpid) === String(replyCtx.root));
        const rootEl = tgt.list?.querySelector('.mb-cmt-item[data-rpid="' + replyCtx.root + '"]');
        if (rootCmt && rootEl) {
          rootCmt.reply = Number(rootCmt.reply || 0) + 1;
          rootCmt._subTotal = Math.max(Number(rootCmt._subTotal || 0) + 1, rootCmt.reply);
          mbLoadSubReplies(rootCmt, rootEl, true);
        } else mbLoadComments(false);
      } else {
        mbLoadComments(false);
      }
    } else toast(j.error || "发送失败");
  } catch (e) { toast("发送失败"); }
  mb.sending = false;
  if (tgt.send) tgt.send.disabled = false;
}
async function mbToggleLike() {
  const s = mbCurrentBiliSong();
  if (!s || mb.likeSending) return;
  const want = !(mb.stat && mb.stat.liked);
  mb.likeSending = true;
  try {
    const j = await api("/api/bili/like", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: s.id, extra: s.extra || {}, like: want ? 1 : 0 }),
    });
    if (mbCurrentBiliSong() !== s) return;
    if (j.ok) {
      if (!mb.stat) mb.stat = { like: 0, coin: 0, reply: 0, liked: false, coined: 0 };
      mb.stat.liked = want;
      mb.stat.like = Math.max(0, Number(mb.stat.like || 0) + (want ? 1 : -1));
      mbPaintStats(mb.stat);
      toast(j.message || (want ? "点赞成功" : "已取消点赞"));
    } else toast(j.error || (want ? "点赞失败" : "取消点赞失败"));
  } catch (e) { toast(want ? "点赞失败" : "取消点赞失败"); }
  finally { mb.likeSending = false; }
}
$("mb-like").addEventListener("click", mbToggleLike);
$("vd-like")?.addEventListener("click", mbToggleLike);
$("mb-coin").addEventListener("click", openMobileCoinPanel);
$("vd-coin")?.addEventListener("click", openMobileCoinPanel);
$("mb-coin-close").addEventListener("click", closeMobileCoinPanel);
$("mb-coin-mask").addEventListener("click", (e) => {
  if (e.target === e.currentTarget) closeMobileCoinPanel();
});
$("mb-coin-panel").addEventListener("click", (e) => {
  const card = e.target.closest(".mh-coin-card");
  if (card && !card.disabled) selectCoinCount(Number(card.dataset.coinN));
});
$("mb-coin-submit").addEventListener("click", () => {
  const s = mbCurrentBiliSong();
  if (!s) return;
  const selectLike = !!($("mb-coin-like") && $("mb-coin-like").checked);
  mbDoCoin(s, mb.coinSelected, selectLike);
});
$("mb-cmt").addEventListener("click", openMobileCmtPanel);
$("mb-rel").addEventListener("click", openMobileRelPanel);
$("mb-cmt-close").addEventListener("click", closeMobileCmtPanel);
$("mb-cmt-mask").addEventListener("click", (e) => {
  if (e.target === e.currentTarget) closeMobileCmtPanel();
});
$("mb-rel-close").addEventListener("click", closeMobileRelPanel);
$("mb-rel-mask").addEventListener("click", (e) => {
  if (e.target === e.currentTarget) closeMobileRelPanel();
});
function onMbSortClick(e) {
  const b = e.target.closest(".mb-sort-btn");
  if (!b) return;
  const v = parseInt(b.dataset.sort, 10);
  if (v === mb.sort) return;
  mb.sort = v;
  for (const id of ["mb-sort", "vd-sort"]) {
    $(id)?.querySelectorAll(".mb-sort-btn").forEach((x) => x.classList.toggle("active", Number(x.dataset.sort) === v));
  }
  const barTitle = document.querySelector(".vd-cmt-bar-title");
  if (barTitle) barTitle.textContent = v === 2 ? "热门评论" : "最新评论";
  mbLoadComments(false);
}
$("mb-sort").addEventListener("click", onMbSortClick);
$("vd-sort")?.addEventListener("click", onMbSortClick);
async function onMbCmtListClick(e) {
  const btn = e.target.closest("[data-act]");
  if (!btn) return;
  const rootEl = btn.closest(".mb-cmt-item");
  const s = mbCurrentBiliSong();
  if (!rootEl || !s) return;
  if (btn.dataset.act === "more-replies") {
    const rootCmt = mb.items.find((x) => String(x.rpid) === rootEl.dataset.rpid);
    if (rootCmt) mbLoadSubReplies(rootCmt, rootEl, false);
    return;
  }
  const subEl = btn.closest(".mb-cmt-sub-item");
  const found = mbFindCmt((subEl || rootEl).dataset.rpid);
  if (!found) return;
  const { item: c, root, isSub } = found;
  if (btn.dataset.act === "reply") {
    mb.replyTo = { root: root.rpid, parent: c.rpid, name: c.name, isSub };
    const tgt = mbCmtTarget();
    if (tgt.tip) {
      tgt.tip.innerHTML = '<span>回复 <b>@' + esc(c.name) + '</b></span><button class="mb-reply-x" type="button">✕</button>';
      tgt.tip.classList.remove("hidden");
    }
    tgt.inp?.focus();
    return;
  }
  if (btn.dataset.act === "del") {
    const ok = await window.MusicHubControls.confirm("确定删除这条评论？", {title: "删除评论", okText: "删除"});
    if (!ok) return;
    btn.disabled = true;
    try {
      const j = await api("/api/bili/cmt_del", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: s.id, extra: s.extra || {}, rpid: c.rpid }),
      });
      if (j.ok) {
        toast("已删除");
        if (isSub) {
          root.sub_replies = (root.sub_replies || []).filter((x) => String(x.rpid) !== String(c.rpid));
          root.reply = Math.max(0, Number(root.reply || 0) - 1);
          root._subTotal = Math.max(root.sub_replies.length, Number(root._subTotal || 0) - 1);
          mbPaintSubs(root, rootEl);
        } else {
          rootEl.remove();
          mb.items = mb.items.filter((x) => String(x.rpid) !== String(c.rpid));
        }
      } else { toast(j.error || "删除失败"); btn.disabled = false; }
    } catch (err) { toast("删除失败"); btn.disabled = false; }
    return;
  }
  const want = !c.liked;
  btn.disabled = true;
  try {
    const j = await api("/api/bili/cmt_like", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: s.id, extra: s.extra || {}, rpid: c.rpid, like: want ? 1 : 0 }),
    });
    if (j.ok) {
      c.liked = want;
      c.like = Math.max(0, Number(c.like || 0) + (want ? 1 : -1));
      btn.classList.toggle("on", c.liked);
      btn.querySelector("b").textContent = mbFmtCount(c.like) || "0";
    } else toast(j.error || "点赞失败");
  } catch (err) { toast("点赞失败"); }
  btn.disabled = false;
}
$("mb-cmt-list").addEventListener("click", onMbCmtListClick);
$("vd-cmt-list")?.addEventListener("click", onMbCmtListClick);
for (const tipId of ["mb-reply-tip", "vd-reply-tip"]) {
  $(tipId)?.addEventListener("click", (e) => {
    if (e.target.classList.contains("mb-reply-x") || e.target.id === "mb-reply-x") {
      mb.replyTo = null;
      e.currentTarget.classList.add("hidden");
    }
  });
}
$("mb-cmt-send").addEventListener("click", mbSendComment);
$("vd-cmt-send")?.addEventListener("click", mbSendComment);
for (const inpId of ["mb-cmt-text", "vd-cmt-text"]) {
  $(inpId)?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); mbSendComment(); }
  });
}
(function bindMbListMore() {
  function attach(el, isVisible) {
    if (!el) return;
    let cool = 0;
    const check = () => {
      if (!isVisible() || mb.loading || mb.end || Date.now() < cool) return;
      if (el.scrollTop + el.clientHeight >= el.scrollHeight - 120) {
        cool = Date.now() + 260;
        mbLoadComments(true);
      }
    };
    el.addEventListener("scroll", check, { passive: true });
    el.addEventListener("wheel", (e) => { if (e.deltaY > 0) check(); }, { passive: true });
    let t0 = null;
    el.addEventListener("touchstart", (e) => {
      if (e.touches.length !== 1) { t0 = null; return; }
      t0 = { y: e.touches[0].clientY, atBottom: el.scrollTop + el.clientHeight >= el.scrollHeight - 120 };
    }, { passive: true });
    el.addEventListener("touchend", (e) => {
      const s = t0; t0 = null;
      if (!s) return;
      if (e.changedTouches[0].clientY - s.y <= -35 && (s.atBottom || el.scrollTop + el.clientHeight >= el.scrollHeight - 120)) check();
    }, { passive: true });
  }
  attach($("mb-cmt-list"), () => !$("mb-cmt-mask").classList.contains("hidden"));
  attach($("vd-cmt-list"), () => videoLayoutMode === "detail" && vdActiveTab === "cmt" && !isVideoFullscreen());
})();

/* ---------------- 移动端: 关注 UP 主 / 查看 UP 主主页 ---------------- */
const upPageState = {
  open: false,
  mid: "",
  bvid: "",
  name: "",
  order: "pubdate",
  page: 0,
  total: 0,
  hasMore: false,
  loading: false,
  seq: 0,
  profile: null,
  songs: [],
  followBusy: false,
};
let curUpFollowBusy = false;

function paintUpHeroFollow(following, isSelf) {
  const btn = $("up-hero-follow");
  if (!btn) return;
  btn.classList.toggle("hidden", !!isSelf);
  btn.classList.toggle("following", !!following);
  btn.textContent = following ? "已关注" : "+ 关注";
}

function syncUpFollowAcrossViews(mid, following) {
  const m = String(mid || "").trim();
  const cur = state.queue[state.index];
  if (cur && cur.source === "bilibili") {
    const curMid = String(mb.stat?.up_mid || cur.extra?.mid || "").trim();
    if (!m || !curMid || curMid === m) {
      if (mb.stat) mb.stat.following = !!following;
      paintVideoUpFollow(!!following, !!mb.stat?.is_self, true);
    }
  }
  if (upPageState.profile && (!m || String(upPageState.profile.mid) === m)) {
    upPageState.profile.following = !!following;
    paintUpHeroFollow(!!following, !!upPageState.profile.is_self);
  }
}

async function toggleFollowUp({ mid, bvid, currentFollowing, onBusy }) {
  const want = !currentFollowing;
  if (onBusy) onBusy(true);
  try {
    const j = await api("/api/bili/follow", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mid: mid || "", bvid: bvid || "", follow: want ? 1 : 0 }),
    });
    if (j.ok) {
      syncUpFollowAcrossViews(j.mid || mid, !!j.following);
      toast(j.message || (j.following ? "已关注" : "已取消关注"));
      return true;
    }
    toast(j.error || (want ? "关注失败" : "取消关注失败"));
  } catch (e) {
    toast("网络错误");
  } finally {
    if (onBusy) onBusy(false);
  }
  return false;
}

async function toggleFollowCurrentUp() {
  const s = mbCurrentBiliSong();
  if (!s || curUpFollowBusy) return;
  const mid = mb.stat?.up_mid || s.extra?.mid || "";
  const curFollowing = !!(mb.stat && mb.stat.following);
  await toggleFollowUp({
    mid,
    bvid: s.id,
    currentFollowing: curFollowing,
    onBusy: (b) => { curUpFollowBusy = b; },
  });
}

function paintUpHero(p) {
  const name = (p && p.name) || upPageState.name || "UP主";
  if ($("up-space-title")) $("up-space-title").textContent = name;
  if ($("up-hero-name")) $("up-hero-name").textContent = name;
  setUpAvatarEl($("up-hero-avatar"), p && p.face, name);
  const lvEl = $("up-hero-lv");
  if (lvEl) {
    const lv = p && p.level ? Number(p.level) : 0;
    lvEl.textContent = lv > 0 ? ("LV" + lv) : "";
    lvEl.classList.toggle("hidden", lv <= 0);
  }
  const offEl = $("up-hero-official");
  if (offEl) {
    const off = (p && p.official) || "";
    offEl.textContent = off;
    offEl.classList.toggle("hidden", !off);
  }
  const signEl = $("up-hero-sign");
  if (signEl) {
    const sign = (p && p.sign) || "";
    signEl.textContent = sign;
    signEl.classList.toggle("hidden", !sign);
  }
  const statsEl = $("up-hero-stats");
  if (statsEl) {
    if (p && !p.error) {
      const items = [];
      items.push("<span><b>" + esc(mbFmtCount(p.fans || 0)) + "</b>粉丝</span>");
      items.push("<span><b>" + esc(mbFmtCount(p.attention || 0)) + "</b>关注</span>");
      if (p.like_num) items.push("<span><b>" + esc(mbFmtCount(p.like_num)) + "</b>获赞</span>");
      if (p.archive_count) items.push("<span><b>" + esc(mbFmtCount(p.archive_count)) + "</b>投稿</span>");
      statsEl.innerHTML = items.join("");
    } else {
      statsEl.innerHTML = "";
    }
  }
  paintUpHeroFollow(!!(p && p.following), !!(p && p.is_self));
  if (p && p.mid) {
    upPageState.mid = String(p.mid);
    syncUpFollowAcrossViews(p.mid, !!p.following);
  }
}

function playFromUpSpace(idx) {
  if (!upPageState.songs.length) return;
  const target = Math.max(0, Math.min(idx || 0, upPageState.songs.length - 1));
  if (!upSpaceSaved) {
    upSpaceSaved = {
      queue: state.queue.slice(),
      index: state.index,
      time: audio.currentTime || 0,
      paused: audio.paused,
      biliFeedCtx: mobBiliFeedCtx ? Object.assign({}, mobBiliFeedCtx) : null,
    };
  }
  upSpaceState = {
    mid: upPageState.mid || "",
    name: (upPageState.profile && upPageState.profile.name) || upPageState.name || "UP主",
    page: upPageState.page || 1,
    hasMore: !!upPageState.hasMore,
    loading: false,
    total: upPageState.total || upPageState.songs.length,
  };
  mobBiliFeedCtx = null;
  state.queue = upPageState.songs.slice();
  updateUpSpaceBanner();
  // 隐藏 UP 主主页但不清空其内容, 方便在视频页点返回时回到 UP 主主页
  const upEl = $("up-space-page");
  if (upEl) {
    upPageState.open = false;
    upEl.classList.add("hidden");
  }
  videoBackStack.push({ type: "up-space" });
  if (videoBackStack.length > 20) videoBackStack.shift();
  videoFromInternalNav = true;
  playAt(target, true);
}

function renderUpSpaceVideos(append, items) {
  const listEl = $("up-video-list");
  if (!listEl) return;
  if (!append) listEl.innerHTML = "";
  const startIdx = upPageState.songs.length - items.length;
  for (let i = 0; i < items.length; i++) {
    const r = items[i];
    const qIdx = startIdx + i;
    const row = document.createElement("div");
    row.className = "up-vid-item";
    const cover = r.cover ? coverUrl(r.cover) : "";
    const viewText = r.extra && r.extra.view != null ? ("播放 " + mbFmtCount(r.extra.view)) : "";
    row.innerHTML =
      '<div class="up-vid-cover-wrap">' +
      (cover ? '<img class="up-vid-cover" loading="lazy" src="' + esc(cover) + '" onerror="this.style.visibility=\'hidden\'">' : "") +
      (r.duration ? '<span class="up-vid-dur">' + esc(fmt(r.duration)) + "</span>" : "") +
      "</div>" +
      '<div class="up-vid-meta">' +
      '<div class="up-vid-title">' + esc(r.title || "") + "</div>" +
      '<div class="up-vid-sub">' + esc(viewText) + "</div>" +
      "</div>";
    row.addEventListener("click", () => playFromUpSpace(qIdx));
    listEl.appendChild(row);
  }
  $("up-space-playall")?.classList.toggle("hidden", !upPageState.songs.length);
}

async function loadUpSpaceVideos(append) {
  if (upPageState.loading) return;
  if (append && !upPageState.hasMore) return;
  const seq = upPageState.seq;
  const nextPage = append ? (upPageState.page + 1) : 1;
  upPageState.loading = true;
  const foot = $("up-video-foot");
  if (!append) {
    upPageState.songs = [];
    upPageState.page = 0;
    upPageState.hasMore = false;
    if ($("up-video-list")) $("up-video-list").innerHTML = "";
    if (foot) foot.textContent = "加载投稿中…";
  } else if (foot) {
    foot.textContent = "加载更多中…";
  }
  try {
    const q = new URLSearchParams({
      page: String(nextPage),
      size: "20",
      order: upPageState.order || "pubdate",
    });
    if (upPageState.mid) q.set("mid", upPageState.mid);
    else if (upPageState.bvid) q.set("bvid", upPageState.bvid);
    const j = await api("/api/bili/up_videos?" + q.toString());
    if (seq !== upPageState.seq) return;
    if (j.error && !(j.songs && j.songs.length)) {
      if (foot) foot.textContent = j.error;
      upPageState.hasMore = false;
      return;
    }
    if (j.mid && !upPageState.mid) upPageState.mid = String(j.mid);
    const seen = new Set(upPageState.songs.map((x) => x.id));
    const added = (j.songs || []).filter((x) => {
      if (!x || !x.id || seen.has(x.id)) return false;
      seen.add(x.id);
      return true;
    });
    upPageState.songs = upPageState.songs.concat(added);
    upPageState.page = nextPage;
    upPageState.total = Number(j.total || upPageState.songs.length);
    upPageState.hasMore = !!j.has_more && added.length > 0;
    if ($("up-video-total")) {
      $("up-video-total").textContent = upPageState.total ? ("(" + upPageState.total + ")") : "";
    }
    renderUpSpaceVideos(append, added);
    if (foot) {
      if (!upPageState.songs.length) foot.textContent = "暂无公开投稿";
      else foot.textContent = upPageState.hasMore ? "下滑加载更多" : "已加载全部投稿";
    }
  } catch (e) {
    if (seq === upPageState.seq && foot) foot.textContent = "加载失败，点击重试";
  } finally {
    if (seq === upPageState.seq) upPageState.loading = false;
  }
}

async function openUpSpacePage(opts) {
  const mid = String((opts && opts.mid) || "").trim();
  const bvid = String((opts && opts.bvid) || "").trim();
  const name = String((opts && opts.name) || "").trim();
  if (!mid && !bvid) {
    toast("无法识别 UP 主");
    return;
  }
  if (isVideoFullscreen()) exitVideoFullscreen();
  closeVideoSettings();
  closeMobileBiliPanel();
  const seq = ++upPageState.seq;
  upPageState.open = true;
  upPageState.mid = mid;
  upPageState.bvid = bvid;
  upPageState.name = name || "UP主";
  upPageState.order = "pubdate";
  upPageState.profile = null;
  upPageState.loading = false;
  upPageState.songs = [];
  upPageState.total = 0;
  upPageState.hasMore = false;
  $("up-video-sort")?.querySelectorAll(".mb-sort-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.order === "pubdate");
  });
  if ($("up-video-total")) $("up-video-total").textContent = "";
  $("up-space-playall")?.classList.add("hidden");
  paintUpHero({ name: upPageState.name, face: "" });
  $("up-space-page").classList.remove("hidden");
  if ($("up-space-scroll")) $("up-space-scroll").scrollTop = 0;
  notifyBack();
  const pq = new URLSearchParams();
  if (mid) pq.set("mid", mid);
  else pq.set("bvid", bvid);
  api("/api/bili/up_profile?" + pq.toString()).then((p) => {
    if (seq !== upPageState.seq) return;
    if (p && !p.error) {
      upPageState.profile = p;
      paintUpHero(p);
    } else if (p && p.error && !upPageState.profile) {
      toast(p.error);
    }
  }).catch(() => {});
  loadUpSpaceVideos(false);
}

function closeUpSpacePage() {
  const el = $("up-space-page");
  if (!el || el.classList.contains("hidden")) return;
  upPageState.open = false;
  upPageState.seq++;
  el.classList.add("hidden");
  notifyBack();
}

$("up-space-back")?.addEventListener("click", closeUpSpacePage);
// UP 主主页支持跟手右滑返回(与搜索页跟手滑动动画一致)
(function bindUpSpaceSwipeClose() {
  const el = $("up-space-page");
  if (!el) return;
  let sw = null;
  let closeTimer = null;
  const resetStyle = (animate) => {
    el.style.transition = animate ? "transform .16s ease, opacity .16s ease" : "";
    el.style.transform = "";
    el.style.opacity = "";
  };
  el.addEventListener("touchstart", (e) => {
    if (e.touches.length !== 1 || el.classList.contains("hidden")) { sw = null; return; }
    const t = e.touches[0];
    if (t.clientX <= 24) { sw = null; return; }
    if (closeTimer) { clearTimeout(closeTimer); closeTimer = null; }
    sw = { x: t.clientX, y: t.clientY, at: Date.now(), dragging: false };
  }, { passive: true });
  el.addEventListener("touchmove", (e) => {
    if (!sw) return;
    const t = e.touches[0];
    const dx = t.clientX - sw.x, dy = t.clientY - sw.y;
    if (!sw.dragging) {
      if (Math.abs(dy) > 14 && Math.abs(dy) >= Math.abs(dx)) { sw = null; return; }
      if (dx > 12 && Math.abs(dx) > Math.abs(dy) * 1.2) {
        sw.dragging = true;
      } else {
        return;
      }
    }
    const shift = Math.max(0, dx);
    el.style.transition = "none";
    el.style.transform = "translate3d(" + shift + "px, 0, 0)";
    el.style.opacity = String(Math.max(0.35, 1 - shift / (Math.max(window.innerWidth, 320) * 1.2)));
  }, { passive: true });
  el.addEventListener("touchend", (e) => {
    const s = sw;
    sw = null;
    if (!s) return;
    const t = e.changedTouches[0];
    const dx = t.clientX - s.x, dy = Math.abs(t.clientY - s.y);
    const dt = Date.now() - s.at;
    const shouldClose = (dx >= 55 && Math.abs(dx) > dy * 1.2 && dt < 1000) ||
      (s.dragging && dx >= window.innerWidth * 0.28);
    if (shouldClose) {
      el.style.transition = "transform .16s ease, opacity .16s ease";
      el.style.transform = "translate3d(100%, 0, 0)";
      el.style.opacity = "0";
      closeTimer = setTimeout(() => {
        closeTimer = null;
        resetStyle(false);
        closeUpSpacePage();
      }, 160);
    } else if (s.dragging) {
      resetStyle(true);
    }
  }, { passive: true });
  el.addEventListener("touchcancel", () => {
    const wasDrag = !!(sw && sw.dragging);
    sw = null;
    if (wasDrag) resetStyle(true);
  }, { passive: true });
})();
$("up-space-playall")?.addEventListener("click", () => playFromUpSpace(0));
$("up-hero-follow")?.addEventListener("click", async () => {
  if (upPageState.followBusy) return;
  const p = upPageState.profile;
  const curFollowing = !!(p && p.following);
  const btn = $("up-hero-follow");
  await toggleFollowUp({
    mid: (p && p.mid) || upPageState.mid,
    bvid: upPageState.bvid,
    currentFollowing: curFollowing,
    onBusy: (b) => {
      upPageState.followBusy = b;
      if (btn) btn.disabled = b;
    },
  });
});
$("up-video-sort")?.addEventListener("click", (e) => {
  const b = e.target.closest("[data-order]");
  if (!b) return;
  const ord = b.dataset.order || "pubdate";
  if (ord === upPageState.order) return;
  upPageState.order = ord;
  $("up-video-sort").querySelectorAll(".mb-sort-btn").forEach((x) => {
    x.classList.toggle("active", x.dataset.order === ord);
  });
  loadUpSpaceVideos(false);
});
$("up-video-foot")?.addEventListener("click", () => {
  if (!upPageState.loading && upPageState.hasMore) loadUpSpaceVideos(true);
});
$("up-space-scroll")?.addEventListener("scroll", () => {
  const sc = $("up-space-scroll");
  if (!sc || !upPageState.open || upPageState.loading || !upPageState.hasMore) return;
  if (sc.scrollTop + sc.clientHeight >= sc.scrollHeight - 160) loadUpSpaceVideos(true);
}, { passive: true });

// 移动端 B站观看进度上报(默认开启计入历史记录; 开启「允许匿名观看哔哩哔哩视频」后跳过)
const mobBiliHist = { key: "", at: 0, sec: -1, earlyDone: false, inflight: false };
function reportMobileBiliHistory(opts) {
  if (savedBiliAnonymous) return;
  const o = opts || {};
  const s = o.song || mbCurrentBiliSong();
  if (!s || s.source !== "bilibili") return;
  const key = songKey(s);
  const now = Date.now();
  const finished = !!o.finished;
  const started = !!o.started;
  const force = !!o.force;
  const rawPos = o.pos != null ? Number(o.pos) : (finished ? (audio.duration || audio.currentTime) : audio.currentTime);
  const sec = Math.max(0, Math.floor(rawPos || 0));
  if (!finished && !started && !force) {
    const needEarly = mobBiliHist.key === key && !mobBiliHist.earlyDone && sec >= 3;
    if (!needEarly && mobBiliHist.key === key && now - mobBiliHist.at < 15000) return;
    if (needEarly) mobBiliHist.earlyDone = true;
  } else if (!finished && !started) {
    if (mobBiliHist.key === key && mobBiliHist.sec === sec && now - mobBiliHist.at < 2500) return;
  }
  if (mobBiliHist.inflight && !finished && !o.song) return;
  if (mobBiliHist.key !== key) mobBiliHist.earlyDone = sec >= 3;
  mobBiliHist.key = key;
  mobBiliHist.at = now;
  mobBiliHist.sec = sec;
  mobBiliHist.inflight = true;
  api("/api/bili/history/report", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      id: s.id, extra: s.extra || {},
      progress: started ? Math.max(1, sec) : sec,
      finished, started,
    }),
    keepalive: !!(finished || o.song),
  }).catch(() => {}).finally(() => { mobBiliHist.inflight = false; });
}
audio.addEventListener("playing", () => {
  const s = mbCurrentBiliSong();
  if (!s) return;
  const key = songKey(s);
  reportMobileBiliHistory({ started: mobBiliHist.key !== key, force: mobBiliHist.key !== key });
});
audio.addEventListener("timeupdate", () => {
  if (!audio.paused) reportMobileBiliHistory({});
});
audio.addEventListener("pause", () => {
  if (audio.currentTime >= 1) reportMobileBiliHistory({ force: true });
});
audio.addEventListener("seeked", () => {
  reportMobileBiliHistory({ force: true });
});
audio.addEventListener("ended", () => {
  reportMobileBiliHistory({ finished: true, force: true });
});

/* ---------------- 卡拉OK(歌词 / 翻译 / 音译) ---------------- */
const karaoke = {
  song: null, lines: [], active: -1, seq: 0,
  showTrans: false, showRomaji: false, userScroll: 0, romajiFor: "",
};
function karaokeVisible() { return !$("karaokepage").classList.contains("hidden"); }

// LRC 解析: 一行可带多个时间戳
function parseLRC(text) {
  const out = [];
  for (const rawLine of String(text || "").split(/\r?\n/)) {
    const times = [];
    const re = /\[(\d{1,2}):(\d{1,2})(?:[.:](\d{1,3}))?\]/g;
    let m;
    while ((m = re.exec(rawLine))) {
      const ms = m[3] ? parseInt(m[3].padEnd(3, "0").slice(0, 3), 10) : 0;
      times.push(parseInt(m[1], 10) * 60 + parseInt(m[2], 10) + ms / 1000);
    }
    if (!times.length) continue;
    const rest = rawLine.replace(re, "").trim();
    if (!rest) continue;
    for (const t of times) out.push({ t: t, text: rest });
  }
  out.sort((a, b) => a.t - b.t);
  return out;
}

function romajiBridge() {
  const n = window.MHNative;
  return n && typeof n.transliterate === "function" ? n : null;
}

function openKaraoke(s) {
  if (!s) return;
  $("karaokepage").classList.remove("hidden");
  loadKaraoke(s);
  paintPlaybackTime();
  notifyBack();
}

function closeKaraoke() {
  karaoke.seq++;
  $("karaokepage").classList.add("hidden");
  notifyBack();
}

async function loadKaraoke(s) {
  const seq = ++karaoke.seq;
  karaoke.song = s;
  karaoke.lines = [];
  karaoke.active = -1;
  karaoke.romajiFor = "";
  karaoke.isForeign = false;
  karaoke.hasOfficialRoma = false;
  karaoke.userScroll = 0;
  $("karaoke-song").textContent = s.title || "未在播放";
  $("karaoke-artist").textContent =
    (s.artist || "未知") + " · " + (SRC_NAME[s.source] || s.source || "");
  const cov = coverUrl(s.cover);
  $("karaoke-cover").innerHTML = cov ? '<img src="' + esc(cov) + '" alt="">' : "♪";
  const box = $("karaoke-lyrics");
  box.scrollTop = 0;
  setKaraokeTools();
  box.innerHTML = '<div class="loading">歌词加载中…</div>';
  if (s.source === "local") {
    box.innerHTML = '<div class="loading">本地歌曲暂无歌词</div>';
    setKaraokeTools();
    return;
  }
  let j = null;
  if (window.WatchRoom?.isMember()) {
    try {
      j = await api(WatchRoom.metadata("lyrics", s));
      if (!j || j.error || !j.lyric) j = null;
    } catch (e) { j = null; }
  }
  if (!j) {
    try {
      j = await api("/api/lyrics?source=" + encodeURIComponent(s.source) +
        "&id=" + encodeURIComponent(s.id) +
        "&title=" + encodeURIComponent(s.title || "") +
        "&artist=" + encodeURIComponent(s.artist || "") +
        "&extra=" + encodeURIComponent(JSON.stringify(s.extra || {})));
    } catch (e) {
      j = { error: "歌词加载失败" };
    }
  }
  if (seq !== karaoke.seq) return;
  if (j.error) {
    box.innerHTML = '<div class="loading">' + esc(j.error) + "</div>";
    setKaraokeTools();
    return;
  }
  const lines = parseLRC(j.lyric || "");
  if (!lines.length) {
    box.innerHTML = '<div class="loading">暂无歌词</div>';
    setKaraokeTools();
    return;
  }
  // 翻译与官方音译按时间戳对齐到主歌词行(官方 romalrc 能准确还原日文汉字读音)
  const tr = {};
  parseLRC(j.tlyric || "").forEach((x) => { tr[Math.round(x.t * 10)] = x.text; });
  const romaLines = parseLRC(j.romalrc || "");
  const isForeign = lines.some((l) => /[\u3040-\u30ff\uac00-\ud7af\u1100-\u11ff]/.test(l.text || ""));
  const matchNear = (arr, t) => {
    if (!arr.length) return "";
    let best = null, bestDiff = 0.65;
    for (let k = 0; k < arr.length; k++) {
      const d = Math.abs(arr[k].t - t);
      if (d < bestDiff) { bestDiff = d; best = arr[k].text; }
    }
    return best || "";
  };
  karaoke.isForeign = isForeign;
  karaoke.hasOfficialRoma = isForeign && romaLines.length > 0;
  karaoke.lines = lines.map((l) => ({
    t: l.t,
    text: l.text,
    tr: tr[Math.round(l.t * 10)] || "",
    ro: isForeign && romaLines.length ? matchNear(romaLines, l.t) : "",
  }));
  box.innerHTML = karaoke.lines.map((l, i) =>
    '<div class="kl-line" data-i="' + i + '"><span class="kt">' + esc(l.text) + "</span>" +
    '<span class="kro">' + esc(l.ro) + '</span><span class="ktr">' + esc(l.tr) + "</span></div>").join("");
  syncKaraoke(true);
  const bridge = romajiBridge();
  if (karaoke.showRomaji && isForeign && bridge) ensureRomaji(bridge);
  setKaraokeTools();
}

function setKaraokeTools() {
  const hasTr = karaoke.lines.some((l) => !!l.tr);
  const hasRo = karaoke.lines.length > 0 && !!karaoke.isForeign &&
    (karaoke.hasOfficialRoma || !!romajiBridge());
  const box = $("karaoke-lyrics");
  box.classList.toggle("show-trans", karaoke.showTrans && hasTr);
  box.classList.toggle("show-romaji", karaoke.showRomaji && hasRo);
  $("karaoke-trans").classList.toggle("on", karaoke.showTrans && hasTr);
  $("karaoke-romaji").classList.toggle("on", karaoke.showRomaji && hasRo);
}

// 音译: 优先使用服务端官方 romalrc(日文汉字读音准确); 缺失行回退到原生假名/谚文转写, 不支持中文歌曲音译
function ensureRomaji(bridge) {
  const song = karaoke.song;
  if (!song || !karaoke.isForeign) return;
  const key = songKey(song);
  if (karaoke.romajiFor === key) return;
  const els = document.querySelectorAll("#karaoke-lyrics .kro");
  karaoke.lines.forEach((l, i) => {
    if (l.ro) {
      if (els[i]) els[i].textContent = l.ro;
      return;
    }
    let ro = "";
    if (bridge && /[\u3040-\u30ff\uac00-\ud7af\u1100-\u11ff]/.test(l.text)) {
      try { ro = String(bridge.transliterate(l.text) || "").trim(); } catch (e) { ro = ""; }
    }
    l.ro = ro;
    if (els[i]) els[i].textContent = ro;
  });
  karaoke.romajiFor = key;
}

function syncKaraoke(force) {
  if (!karaoke.lines.length || !karaokeVisible()) return;
  const room = window.WatchRoom;
  const clock = room?.active ? room.clock() : null;
  if (clock && (clock.buffered || clock.status === "reconnecting") && !force) return;
  const t = clock ? clock.pos : (audio.currentTime || 0);
  let idx = -1;
  for (let i = 0; i < karaoke.lines.length; i++) {
    if (karaoke.lines[i].t <= t + 0.2) idx = i; else break;
  }
  if (idx === karaoke.active && !force) return;
  karaoke.active = idx;
  const box = $("karaoke-lyrics");
  const rows = box.querySelectorAll(".kl-line");
  rows.forEach((el, i) => el.classList.toggle("on", i === idx));
  const cur = rows[idx];
  if (cur && Date.now() - karaoke.userScroll > 3000) {
    const y = Math.max(0, cur.offsetTop - box.clientHeight / 2 + cur.offsetHeight / 2);
    try { box.scrollTo({ top: y, behavior: "smooth" }); } catch (e) { box.scrollTop = y; }
  }
}

$("karaoke-back").addEventListener("click", closeKaraoke);
$("karaoke-lyrics").addEventListener("touchstart", () => {
  karaoke.userScroll = Date.now();
}, { passive: true });
$("karaoke-lyrics").addEventListener("click", (e) => {
  const el = e.target.closest(".kl-line");
  if (!el) return;
  const l = karaoke.lines[Number(el.dataset.i)];
  if (!l) return;
  if (window.WatchRoom?.active) window.mhSeekAt(l.t);
  else { try { audio.currentTime = l.t; } catch (err) {} }
});
$("karaoke-trans").addEventListener("click", () => {
  if (!karaoke.lines.length) return;
  if (!karaoke.showTrans && !karaoke.lines.some((l) => !!l.tr)) {
    toast("这首歌暂无翻译");
    return;
  }
  karaoke.showTrans = !karaoke.showTrans;
  setKaraokeTools();
});
$("karaoke-romaji").addEventListener("click", () => {
  if (!karaoke.lines.length) return;
  if (!karaoke.isForeign) {
    toast("仅支持日韩等外语歌曲音译");
    return;
  }
  const bridge = romajiBridge();
  if (!karaoke.hasOfficialRoma && !bridge) {
    toast("这首歌暂无音译");
    return;
  }
  if (!karaoke.showRomaji && bridge) ensureRomaji(bridge);
  karaoke.showRomaji = !karaoke.showRomaji;
  setKaraokeTools();
});

/* ---------------- 登录 ---------------- */
// 移动端不再提供扫码登录: 统一走网页登录(官方页面)+ 网易云手机号验证码
const LOGIN_SOURCES = [
  ["netease", "网易云"], ["bilibili", "哔哩哔哩"],
  ["qq", "QQ音乐"], ["douyin", "抖音"], ["douyu", "斗鱼"],
];


// 网页登录: 打开原生 WebView 里的官方登录页, 登录后由原生回收 Cookie
function openWebLogin(key) {
  const native = window.MHNative;
  if (native && native.openWebLogin) {
    try { native.openWebLogin(key); return; } catch (e) {}
  }
  toast("当前环境不支持网页登录");
}

/* ---------------- 登录状态 / 我的歌单 / 播放历史 ---------------- */
const STATUS_API = {
  netease: "/api/netease/status", qq: "/api/qq/status",
  bilibili: "/api/bili/status", douyin: "/api/douyin/status", douyu: "/api/douyu/status",
};
async function refreshLoginStatus() {
  const out = {};
  await Promise.all(Object.keys(STATUS_API).map(async (k) => {
    try { out[k] = (await api(STATUS_API[k])) || {}; } catch (e) { out[k] = {}; }
  }));
  state.login = out;
  return out;
}
function loggedIn(src) {
  const s = state.login[src];
  return !!(s && s.logged_in);
}
function loginWho(src) {
  const s = state.login[src] || {};
  return s.uname || s.uin || "";
}

async function loadMyListsView() {
  return loadMylistsOf(state.source, { type: "mylists", src: state.source });
}

async function loadMylistsOf(src, view) {
  state.view = view;
  notifyBack();
  if (!loggedIn(src)) {
    $("view").innerHTML = '<div class="loading">请先登录' + esc(SRC_NAME[src] || src) + "后查看歌单</div>";
    return;
  }
  $("view").innerHTML = '<div class="loading">加载中…</div>';
  const j = await api("/api/mylists?source=" + encodeURIComponent(src));
  if (state.view !== view) return;
  const rawPls = j.playlists || [];
  if (src === "netease" || src === "qq") {
    if (j.error && !rawPls.length) {
      $("view").innerHTML = '<div class="loading">' + esc(j.error) + "</div>";
      return;
    }
    state.cloudLists = rawPls;
    const rows = rawPls.map((p, i) => {
      const cov = coverUrl(p.cover || "");
      const sub = (p.count || 0) + " 首" + (p.subscribed ? " · 收藏" : "") + " · 长按管理";
      return '<div class="row" data-cloud-pl="' + i + '" data-cloud-src="' + esc(src) + '">' +
        '<div class="cov"' + (cov ? ' style="background-image:url(\'' + esc(cov) + '\')"' : "") + ">" +
        (cov ? "" : "♪") + "</div>" +
        '<div class="info"><div class="t">' + esc(p.name || p.title || "歌单") + "</div>" +
        '<div class="s">' + esc(sub) + "</div></div></div>";
    }).join("");
    $("view").innerHTML = '<section class="section">' +
      '<div class="sec-head"><h3>我的歌单 · ' + esc(SRC_NAME[src] || src) + "</h3>" +
      '<button type="button" class="watch-mini-btn primary" data-new-cloud-pl="' + esc(src) + '">＋ 新建歌单</button></div>' +
      (rawPls.length ? '<div class="list">' + rows + "</div>" : '<div class="loading">暂无云歌单，点右上角新建</div>') +
      "</section>";
    return;
  }
  const lists = rawPls.map((p) => ({
    title: p.name || p.title || "歌单",
    cover: p.cover || "",
    ref: p.id,
    src: src,
    action: "playlist",
  }));
  if (!lists.length) {
    $("view").innerHTML = '<div class="loading">' + esc(j.error || "没有歌单") + "</div>";
    return;
  }
  renderHome([["我的歌单 · " + (SRC_NAME[src] || src), lists]]);
}

/* ---------------- 我的 ---------------- */
function loadMineView() {
  return loadLocalListsView();
}

async function loadLocalListsView() {
  const view = state.view = { type: "mine", tab: "mine" };
  notifyBack();
  $("view").innerHTML = '<div class="loading">加载中…</div>';
  const j = await api("/api/locallists");
  if (state.view !== view) return;
  const lists = j.lists || [];
  state.mineLists = lists;
  const rows = lists.map((p, i) => {
    const cov = coverUrl(p.cover || p.icon || "");
    return '<div class="row" data-li="' + i + '">' +
      '<div class="cov"' + (cov ? ' style="background-image:url(\'' + esc(cov) + '\')"' : "") + ">" +
      (cov ? "" : "♪") + "</div>" +
      '<div class="info"><div class="t">' + esc(p.name || "歌单") + "</div>" +
      '<div class="s">' + (p.count || 0) + " 首 · 长按编辑</div></div></div>";
  }).join("");
  $("view").innerHTML = '<section class="section" data-mine="1">' +
    '<div class="sec-head"><h3>我的歌单</h3><span>' + lists.length + " 个</span></div>" +
    (lists.length
      ? '<div class="list">' + rows + '</div><div class="loading" style="padding:14px 0">长按空白处新建歌单</div>'
      : '<div class="loading">还没有歌单，长按空白处新建</div>') +
    "</section>";
}

async function openLocalList(i) {
  const p = (state.mineLists || [])[i];
  if (!p) return;
  const view = state.view = { type: "localpl", id: p.id };
  notifyBack();
  $("view").innerHTML = '<div class="loading">加载中…</div>';
  const j = await api("/api/localplaylist?pid=" + encodeURIComponent(p.id));
  if (state.view !== view) return;
  const songs = j.songs || [];
  if (!songs.length) {
    $("view").innerHTML = '<div class="loading">' + esc(j.error || "歌单为空") + "</div>";
    return;
  }
  renderList(songs, p.name || "我的歌单");
}

let mobBiliHistPaused = false;

async function deleteMobileBiliHistory(s) {
  if (!s) return;
  const ex = s.extra || {};
  try {
    const r = await fetch("/api/bili/history/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-MH-Token": TOKEN },
      body: JSON.stringify({
        kid: ex.hist_kid || "",
        aid: ex.aid || 0,
        bvid: s.id || "",
        business: ex.hist_business || "archive",
      }),
    });
    const j = await r.json();
    if (!j || !j.ok) { toast((j && j.error) || "删除失败"); return; }
    const k = songKey(s);
    const idx = state.viewSongs.findIndex((x) => songKey(x) === k);
    if (idx >= 0) {
      state.viewSongs.splice(idx, 1);
      const listEl = document.querySelector("#view .list");
      if (listEl && listEl.children[idx]) listEl.children[idx].remove();
      if (listEl) {
        Array.from(listEl.children).forEach((el, i) => {
          el.dataset.i = String(i);
          const idxEl = el.querySelector(".idx");
          if (idxEl) idxEl.textContent = String(i + 1);
          const db = el.querySelector("[data-bili-hist-del]");
          if (db) db.dataset.biliHistDel = String(i);
        });
      }
    }
    toast("已删除该条历史记录");
    if (!state.viewSongs.length) loadHistoryView();
  } catch (e) {
    toast("删除失败");
  }
}

async function clearMobileBiliHistory() {
  const ok = window.MusicHubControls?.confirm
    ? await window.MusicHubControls.confirm("确定要清空全部哔哩哔哩观看历史吗？该操作不可恢复。", {
      title: "清空历史记录", okText: "确认清空", cancelText: "取消", danger: true,
    })
    : window.confirm("确定要清空全部哔哩哔哩观看历史吗？");
  if (!ok) return;
  try {
    const r = await fetch("/api/bili/history/clear", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-MH-Token": TOKEN },
      body: "{}",
    });
    const j = await r.json();
    if (!j || !j.ok) { toast((j && j.error) || "清空失败"); return; }
    toast("已清空哔哩哔哩观看历史");
    loadHistoryView();
  } catch (e) {
    toast("清空失败");
  }
}

async function toggleMobileBiliHistPause(btn) {
  const next = !mobBiliHistPaused;
  if (btn) btn.disabled = true;
  try {
    const r = await fetch("/api/bili/history/shadow", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-MH-Token": TOKEN },
      body: JSON.stringify({ paused: next }),
    });
    const j = await r.json();
    if (!j || !j.ok) { toast((j && j.error) || "操作失败"); return; }
    mobBiliHistPaused = !!j.paused;
    if (btn) btn.textContent = mobBiliHistPaused ? "恢复记录" : "暂停记录";
    toast(mobBiliHistPaused ? "已暂停记录 B 站观看历史" : "已恢复记录 B 站观看历史");
  } catch (e) {
    toast("操作失败");
  } finally {
    if (btn) btn.disabled = false;
  }
}

function biliHistRowHtml(s, i) {
  const cov = coverUrl(s.cover);
  return '<div class="row" data-i="' + i + '">' +
    '<div class="idx">' + (i + 1) + "</div>" +
    '<div class="cov"' + (cov ? ' style="background-image:url(\'' + esc(cov) + '\')"' : "") + ">" +
    (cov ? "" : "♪") + "</div>" +
    '<div class="info"><div class="t">' + esc(s.title || "未命名") + vipTag(s) + "</div>" +
    '<div class="s">' + esc((s.artist || "未知") + (s.duration ? " · " + fmt(s.duration) : "")) + "</div></div>" +
    '<button class="bili-hist-del" type="button" data-bili-hist-del="' + i + '" aria-label="删除历史">✕</button></div>';
}

async function loadHistoryView() {
  const src = state.source;
  const view = state.view = {
    type: "history", src: src, cursor: { max: 0, view_at: 0, business: "" },
    loading: false, ended: src !== "bilibili",
  };
  notifyBack();
  if (!loggedIn(src)) {
    $("view").innerHTML = '<div class="loading">请先登录' + esc(SRC_NAME[src] || src) + "后查看播放历史</div>";
    return;
  }
  $("view").innerHTML = '<div class="loading">加载中…</div>';
  const path = src === "bilibili" ? "/api/bili/history" : "/api/douyin/history";
  const j = await api(path + "?limit=30");
  if (state.view !== view) return;
  const songs = uniqueSongs(j.songs || []);
  if (src === "bilibili") {
    if (j.cursor) view.cursor = j.cursor;
    view.ended = !j.has_more;
    state.viewSongs = songs;
    const foot = !view.ended && songs.length ? '<div class="loading list-foot" id="list-foot">上滑加载更多</div>' : "";
    $("view").innerHTML = '<section class="section">' +
      '<div class="sec-head"><h3>哔哩哔哩 · 历史</h3>' +
      '<div class="bili-hist-ops">' +
      '<button type="button" class="sec-refresh" id="mob-bh-pause">暂停记录</button>' +
      '<button type="button" class="sec-refresh danger" id="mob-bh-clear">清空</button>' +
      '<button type="button" class="sec-refresh" id="mob-bh-refresh">↻</button>' +
      "</div></div>" +
      (songs.length ? '<div class="list">' + songs.map(biliHistRowHtml).join("") + "</div>" + foot
        : '<div class="loading">' + esc(j.error || "暂无播放历史") + "</div>") +
      "</section>";
    const pb = $("mob-bh-pause");
    if (pb) pb.onclick = () => toggleMobileBiliHistPause(pb);
    const cb = $("mob-bh-clear");
    if (cb) cb.onclick = clearMobileBiliHistory;
    const rb = $("mob-bh-refresh");
    if (rb) rb.onclick = loadHistoryView;
    markRows();
    api("/api/bili/history/shadow").then((st) => {
      if (state.view !== view || !st || !st.ok) return;
      mobBiliHistPaused = !!st.paused;
      const b = $("mob-bh-pause");
      if (b) b.textContent = mobBiliHistPaused ? "恢复记录" : "暂停记录";
    }).catch(() => {});
    return;
  }
  if (!songs.length) {
    $("view").innerHTML = '<div class="loading">' + esc(j.error || "暂无播放历史") + "</div>";
    return;
  }
  renderList(songs, (SRC_NAME[src] || src) + " · 播放历史", {
    noCount: false,
    canLoadMore: false,
  });
}

function loginRowHtml(key, name) {
  const st = (state.login && state.login[key]) || {};
  const ok = loggedIn(key);
  const who = loginWho(key);
  let right = "未登录 ›";
  if (ok) {
    right = "已登录" + (key === "qq" && st.can_refresh ? " · 自动续期" : (who ? " · " + esc(who) : ""));
  } else if (key === "qq" && st.expired) {
    right = "已过期，请重登 ›";
  }
  return '<button class="login-row" data-src="' + key + '">' +
    '<span class="login-left">' + esc(name) + (ok ? '<i class="on-dot"></i>' : "") + "</span>" +
    '<span class="login-state' + (ok ? " on" : "") + '">' + right + "</span></button>";
}

// 系统播放通知状态(仅安卓有 MHNative)
function notifyStatusHtml() {
  const n = window.MHNative;
  if (!n || typeof n.notifyStatus !== "function") return "";
  let st;
  try { st = JSON.parse(n.notifyStatus()); } catch (e) {}
  const known = st && typeof st.granted === "boolean";
  const ok = known && st.granted && st.enabled;
  const text = !known ? "状态读取失败" : !st.granted ? "未授权" : !st.enabled ? "已关闭" : "已开启";
  const detail = [];
  if (known) {
    const media = st.mediaChannel === "blocked" ? "播放渠道已关闭" : st.mediaPosted ? "系统已登记"
      : st.mediaChannel === "missing" ? "渠道尚未创建" : "系统未登记";
    detail.push("媒体卡片：" + media);
    if (st.separateList) {
      const list = !ok ? text : st.mediaChannel === "blocked" ? "播放渠道已关闭"
        : st.listChannel === "blocked" ? "列表渠道已关闭" : st.listPosted ? "系统已登记"
        : st.listChannel === "missing" ? "渠道尚未创建" : "系统未登记";
      detail.push("通知列表播放器：" + list);
    }
    if (st.error) detail.push(esc(st.error));
  }
  return '<button class="login-row" id="notify-settings" type="button">' +
    '<span class="login-left">系统播放通知权限</span>' +
    '<span class="login-state' + (ok ? " on" : "") + '">' + text + " ›</span></button>" +
    (detail.length ? '<p class="login-note">' + detail.join("<br>") + "</p>" : "");
}

window.addEventListener("focus", () => {
  if ($("notify-settings") && !$("loginpage").classList.contains("hidden")) renderLoginList();
});

function renderLoginList() {
  const html = LOGIN_SOURCES.map(([k, n]) => loginRowHtml(k, n)).join("") +
    notifyStatusHtml() +
    '<p class="login-note">在官方页面登录，支持账号密码和短信验证码，登录成功后自动保存。</p>';
  $("login-body").innerHTML = html;
  const nb = $("notify-settings");
  if (nb) {
    nb.onclick = () => {
      try { window.MHNative.openNotificationSettings(); } catch (e) {}
    };
  }
}

function renderLoginSource(key) {
  const name = SRC_NAME[key] || key;
  const st = (state.login && state.login[key]) || {};
  const isLogged = loggedIn(key);
  const hasCookie = isLogged || !!st.has_cookie;
  const logoutMap = { netease: "/api/netease/logout", qq: "/api/qq/logout", bilibili: "/api/bili/logout", douyin: "/api/douyin/logout", douyu: "/api/douyu/logout" };
  let qqNote = "";
  if (key === "qq") {
    if (st.expired) qqNote = '<p class="login-note" style="color:var(--accent,#e25574)">当前 Cookie 已过期，请重新登录（重新登录后会自动保存续期凭证）。</p>';
    else if (isLogged && st.can_refresh) qqNote = '<p class="login-note">已开启自动续期，登录态临期时将自动刷新。</p>';
    else if (isLogged) qqNote = '<p class="login-note">当前 Cookie 缺少续期凭证，重新登录后可启用自动续期。</p>';
  }
  $("login-body").innerHTML =
    '<div class="login-panel"><div class="login-tip">' + esc(name) + " 登录方式</div>" +
    qqNote +
    '<button id="lg-web" type="button" class="login-big primary">网页登录（账号 / 密码）</button>' +
    (key === "netease" ? '<button id="lg-phone" type="button" class="login-big">手机号验证码登录（官方页面）</button>' : "") +
    (key === "qq" && st.has_cookie && st.can_refresh ? '<button id="lg-qq-refresh" type="button" class="login-big">立即续期 Cookie</button>' : "") +
    (hasCookie && logoutMap[key] ? '<button id="lg-logout" type="button" class="login-big">退出登录</button>' : "") +
    '<button id="lg-back" type="button" class="login-big">返回</button>' +
    '<p class="login-note">网页登录由官方页面处理账号密码和验证码，登录成功后自动保存。</p></div>';
  $("lg-web").onclick = () => openWebLogin(key);
  const lgPhone = $("lg-phone");
  // 与桌面端一致: 验证码登录走官方登录组件(应用内打开官方页面并自动停在手机号表单)
  if (lgPhone) lgPhone.onclick = () => openWebLogin("netease");
  const lgRef = $("lg-qq-refresh");
  if (lgRef) {
    lgRef.onclick = async () => {
      lgRef.disabled = true;
      lgRef.textContent = "续期中…";
      try {
        const r = await fetch("/api/qq/refresh", { method: "POST", headers: { "Content-Type": "application/json", "X-MH-Token": TOKEN }, body: "{}" });
        const j = await r.json();
        toast(j && j.ok ? "QQ 音乐 Cookie 续期成功" : ((j && j.error) || "续期失败，请重新登录"));
        await refreshLoginStatus();
        renderLoginSource(key);
      } catch (e) {
        toast("续期失败");
        lgRef.disabled = false;
        lgRef.textContent = "立即续期 Cookie";
      }
    };
  }
  const lgOut = $("lg-logout");
  if (lgOut && logoutMap[key]) {
    lgOut.onclick = async () => {
      try {
        await fetch(logoutMap[key], { method: "POST", headers: { "Content-Type": "application/json", "X-MH-Token": TOKEN }, body: "{}" });
        toast("已退出 " + name + " 登录");
        await refreshLoginStatus();
        renderLoginList();
      } catch (e) { toast("退出失败"); }
    };
  }
  $("lg-back").onclick = renderLoginList;
}

function closeLogin() {
  $("loginpage").classList.add("hidden");
  notifyBack();
}
$("login-open").addEventListener("click", async () => {
  $("loginpage").classList.remove("hidden");
  notifyBack();
  $("login-body").innerHTML = '<div class="loading">读取登录状态…</div>';
  await refreshLoginStatus();
  renderLoginList();
});
$("login-close").addEventListener("click", closeLogin);
$("login-body").addEventListener("click", (e) => {
  const row = e.target.closest(".login-row");
  if (!row) return;
  if (row.dataset.src) renderLoginSource(row.dataset.src);
});
$("video-back").addEventListener("click", handleVideoBack);
// 点击封面或歌曲信息进入歌词页 / 视频画面
function openNowPlaying() {
  if (window.BiliLive?.isActive?.()) {
    window.BiliLive.expand();
    return;
  }
  const s = state.queue[state.index];
  if (!s) return;
  // B站/抖音保持视频画面; 其他音源进入卡拉OK歌词页
  if (isVideoSong(s)) openVideo(s);
  else openKaraoke(s);
}
// 点击播放器空白处、封面、歌曲信息都进入歌词页 / 视频画面(按钮与进度条除外)
$("player").addEventListener("click", (e) => {
  if (e.target.closest("button") || e.target.closest("#pbar")) return;
  openNowPlaying();
});

/* ---------------- 启动 ---------------- */
// 页面滚动位置: 禁用横向滚动后滚动容器可能是 body, 不能只看 documentElement
function pageScrollTop() {
  return Math.max(window.scrollY || 0, document.documentElement.scrollTop || 0,
    document.body ? document.body.scrollTop || 0 : 0);
}
// 播放器常驻底部: 把实测高度写入 --player-h, 由 #view 底部内边距腾出空间
function syncPlayerSpace() {
  const p = $("player");
  if (!p) return;
  // 胶囊悬浮在底部, 需要占用的高度 = 屏幕底部到播放器顶部的距离
  const h = Math.ceil(window.innerHeight - p.getBoundingClientRect().top);
  if (h > 0) document.documentElement.style.setProperty("--player-h", h + "px");
}
window.addEventListener("resize", syncPlayerSpace);
window.addEventListener("orientationchange", () => setTimeout(syncPlayerSpace, 120));
window.addEventListener("load", syncPlayerSpace);
syncPlayerSpace();
(function showVersion() {
  const v = new URLSearchParams(location.search).get("v");
  if (v) $("ver").textContent = "v" + v;
})();
// 原生网页登录成功后回调
window.mhLoginDone = function () {
  delete mobBiliCache.feed;
  delete mobBiliCache.short;
  closeLogin();
  toast("登录成功");
  refreshLoginStatus();
  loadHome();
};
// 移动端主动内存回收: 清理过期推荐/热搜缓存与超长队列, 配合原生 onTrimMemory 降低双端内存占用
function trimMobileMemory(aggressive) {
  const now = Date.now();
  const curMode = state.view && state.view.type === "recommend" && state.view.src === "bilibili"
    ? state.view.mode : "";
  for (const mode of Object.keys(mobBiliCache)) {
    const c = mobBiliCache[mode];
    if (!c || (now - (c.at || 0)) >= BILI_FEED_CACHE_TTL || (aggressive && mode !== curMode)) {
      delete mobBiliCache[mode];
    }
  }
  for (const src of Object.keys(mobileHotCache)) {
    const c = mobileHotCache[src];
    if (!c || (now - (c.at || 0)) >= 5 * 60 * 1000 || aggressive) {
      delete mobileHotCache[src];
    }
  }
  if (aggressive) {
    trimMobileBiliQueue(BILI_LIST_MAX);
  }
}
window.mhTrimMemory = trimMobileMemory;
setInterval(() => trimMobileMemory(false), 90 * 1000);
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "hidden") trimMobileMemory(true);
});

renderSources();
restorePlayerState();
readMobileAppearance();
syncHistory();
refreshLoginStatus();
loadHome();
