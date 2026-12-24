/* MusicHub 前端逻辑: 触控优先(Pointer Events), 多源统一播放列表 */
"use strict";

// ---------------- 全局状态 ----------------
const state = {
  source: "netease",
  view: { type: "home" },          // home | search | playlist | mylists
  queue: [],                        // 播放列表(统一 song 结构)
  index: -1,                        // 当前播放下标
  mode: "loop",                     // loop 列表循环 | order 顺序 | single 单曲 | shuffle 随机
  playing: false,
  loggedIn: false,
  feedMode: false,                  // B站推荐/相关流: 使用独立的当前视频列表, 不占用播放列表
  feedQueue: [],                    // 当前视频列表: 仅推荐视频播放上下文, 不持久化, 退出即清空
  liveQueue: [],                    // 独立直播列表: 不覆盖日常播放列表和当前视频列表
  liveIndex: -1,                    // 当前直播在直播列表中的下标
  plView: "feed",                   // 右栏查看的列表: live=直播列表, feed=当前视频列表, main=默认播放列表
  mainIndex: -1,                    // 进入推荐流前播放列表的当前下标(供持久化用)
  feedLocked: false,                // 当前视频列表来自收藏等固定集合: 播到末尾不自动续拉推荐
};

const $ = (id) => document.getElementById(id);
// 本地 API 访问令牌: 服务端注入到 index.html 的 <meta name="mh-token">
const MH_TOKEN = (document.querySelector('meta[name="mh-token"]') || {}).content || "";
// fetch 请求统一带令牌头(仅同源相对路径)
const _rawFetch = window.fetch.bind(window);
window.fetch = (input, init) => {
  if (typeof input === "string" && input.startsWith("/")) {
    init = Object.assign({}, init);
    init.headers = Object.assign({}, init.headers, { "X-MH-Token": MH_TOKEN });
  }
  return _rawFetch(input, init);
};
// <img>/<audio>/<video> 无法带请求头, 令牌放在查询参数 t
function withTok(url) {
  return url + (url.indexOf("?") === -1 ? "?" : "&") + "t=" + encodeURIComponent(MH_TOKEN);
}
const audio = $("audio");
// Windows 系统媒体提示(SMTC): 网页 Media Session + 原生窗口媒体控件双通道
const mediaSession = navigator.mediaSession;
const mediaInfo = { title: "未在播放", artist: "—", album: "MusicHub" };
let mediaState = "none";
const MediaPosition = { duration: 0, position: 0, rate: 1 };
function mediaBridge() {
  return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
}
function mediaPush(force) {
  const api = mediaBridge();
  if (!api || !api.update_media) return;
  const sig = JSON.stringify([mediaInfo, mediaState, Math.round(MediaPosition.position || 0),
                              Math.round(MediaPosition.duration || 0), MediaPosition.rate]);
  if (!force && sig === mediaPush.sig) return;
  if (mediaPush.inFlight) {
    mediaPush.pending = true;
    mediaPush.pendingForce = !!(mediaPush.pendingForce || force);
    return;
  }
  mediaPush.sig = sig;
  mediaPush.inFlight = true;
  try {
    Promise.resolve(api.update_media(
      Object.assign({}, mediaInfo), mediaState,
      { duration: MediaPosition.duration, position: MediaPosition.position,
        playbackRate: MediaPosition.rate })).catch(() => {}).finally(() => {
      mediaPush.inFlight = false;
      if (mediaPush.pending) {
        const pf = mediaPush.pendingForce;
        mediaPush.pending = false;
        mediaPush.pendingForce = false;
        mediaPush(pf);
      }
    });
  } catch (e) {
    mediaPush.inFlight = false;
  }
}
// ---------------- 一起听: 统一会话时间轴 ----------------
// Listen.* 由 web/listen.js 注入; app.js 保持无房间时行为不变。
const ROOM_STATUS_TEXT = {
  idle: "未加载", preparing: "准备中", paused: "已暂停", playing: "播放中",
  buffering: "缓冲中", seeking: "跳转中", reconnecting: "重连中", ended: "已结束", error: "错误",
};
const perfNow = () => (window.performance && typeof window.performance.now === "function")
  ? window.performance.now() : Date.now();
function roomDefaultTimeline() {
  const wall = Date.now(), mono = perfNow();
  return {
    song_key: "", song_rev: 0, state_seq: 0, status: "idle",
    status_text: ROOM_STATUS_TEXT.idle, reason: "",
    basePos: 0, baseTs: wall, baseMono: mono,
    anchorWallMs: wall, anchorHostMonoMs: mono, serverTimeMs: 0, clockOffsetMs: 0,
    rate: 1, playing: false, duration: 0, qn: 16,
    driftMs: 0, correction: "none", buffered: false,
  };
}
let roomRateTimer = null;
const Listen = {
  active: false, role: "", applying: null, suppressPersist: false,
  timeline: roomDefaultTimeline(), loadedMediaKey: "", loadedVideoKey: "",
};
window.Listen = Listen;
function roomActive() { return !!((window.Listen && window.Listen.active) || (window.WatchRoom && WatchRoom.active)); }
function roomApplying() {
  return !!((window.Listen && window.Listen.applying) || (window.WatchRoom && WatchRoom.applying));
}
function roomStateFlat(st) {
  if (!st || typeof st !== "object") return {};
  return st.timeline && typeof st.timeline === "object"
    ? Object.assign({}, st.timeline, st) : Object.assign({}, st);
}
function roomClock() {
  if (window.WatchRoom && WatchRoom.active) return WatchRoom.clock();
  if (!roomActive()) return null;
  const t = window.Listen.timeline || roomDefaultTimeline();
  const mono = perfNow();
  const baseMono = Number(t.baseMono);
  const elapsed = Number.isFinite(baseMono) ? Math.max(0, mono - baseMono)
    : Math.max(0, Date.now() - (Number(t.baseTs) || Date.now()));
  const status = t.status || (t.playing ? "playing" : "paused");
  const playing = status === "playing";
  const rate = Number(t.rate) || 1;
  const duration = Math.max(0, Number(t.duration) || 0);
  let pos = Math.max(0, Number(t.basePos) || 0);
  if (playing) pos += elapsed / 1000 * rate;
  if (duration) pos = Math.min(pos, duration);
  return {
    pos: pos, rate: rate, playing: playing, duration: duration,
    status: status, status_text: ROOM_STATUS_TEXT[status] || "同步中",
    song_key: t.song_key || "", song_rev: Number(t.song_rev) || 0,
    state_seq: Number(t.state_seq) || 0,
    anchor_wall_ms: Number(t.anchorWallMs) || Number(t.baseTs) || Date.now(),
    anchor_host_mono_ms: Number(t.anchorHostMonoMs) || baseMono,
    server_time_ms: Number(t.serverTimeMs) || 0,
    clock_offset_ms: Number(t.clockOffsetMs) || 0,
    reason: t.reason || "", drift_ms: Number(t.driftMs) || 0,
    correction: t.correction || "none", buffered: !!t.buffered,
    qn: Number(t.qn) || 16,
  };
}
function roomCanApply(st) {
  const raw = roomStateFlat(st);
  const cur = window.Listen.timeline || roomDefaultTimeline();
  let rev = Number(raw.song_rev), seq = Number(raw.state_seq);
  const curRev = Number(cur.song_rev) || 0, curSeq = Number(cur.state_seq) || 0;
  if (!Number.isFinite(rev)) rev = curRev;
  if (!Number.isFinite(seq)) seq = curSeq;
  if (rev < curRev) return false;
  if (rev === curRev && seq < curSeq) return false;
  const wall = Number(raw.anchor_wall_ms || 0), curWall = Number(cur.anchorWallMs || 0);
  if (rev === curRev && seq === curSeq && wall && curWall && wall < curWall) return false;
  return true;
}
function roomSetTimeline(st, opts) {
  if (!roomActive()) return false;
  const raw = roomStateFlat(st || {});
  const old = window.Listen.timeline || roomDefaultTimeline();
  const before = roomClock() || { pos: 0, duration: 0, rate: 1, state_seq: 0, song_rev: 0, qn: 16, status: "idle" };
  if (opts && opts.guard && !roomCanApply(raw)) return false;
  const song = curSong();
  const key = String(raw.song_key || (song ? songKey(song) : old.song_key) || "");
  const status = String(raw.status || (raw.playing ? "playing" : "paused"));
  const playing = status === "playing";
  const duration = Math.max(0, Number(raw.duration != null ? raw.duration : before.duration) || 0);
  let pos = Number(raw.time != null ? raw.time : (raw.anchor_pos_s != null ? raw.anchor_pos_s : before.pos)) || 0;
  pos = Math.max(0, duration ? Math.min(pos, duration) : pos);
  const nowWall = Date.now();
  const anchorWall = Number(raw.anchor_wall_ms || raw.wall_ms || 0) || nowWall;
  const serverMs = Number(raw.server_time_ms || 0) || 0;
  let latency = nowWall - anchorWall;
  if (!Number.isFinite(latency) || latency < 0 || latency > 2000) latency = 0;
  const mono = perfNow();
  const songRev = Number.isFinite(Number(raw.song_rev)) ? Number(raw.song_rev) : (Number(old.song_rev) || 0);
  const stateSeq = Number.isFinite(Number(raw.state_seq)) ? Number(raw.state_seq) : (Number(old.state_seq) || 0) + 1;
  const qn = Number(raw.qn || before.qn || 16) || 16;
  const rate = Number(raw.rate || before.rate || 1) || 1;
  window.Listen.timeline = {
    song_key: key, song_rev: songRev, state_seq: stateSeq,
    status: status, status_text: ROOM_STATUS_TEXT[status] || "同步中", reason: raw.reason || "",
    basePos: pos, baseTs: anchorWall, baseMono: mono - latency,
    anchorWallMs: anchorWall, anchorHostMonoMs: mono,
    serverTimeMs: serverMs, clockOffsetMs: nowWall - anchorWall,
    rate: rate, playing: playing, duration: duration, qn: qn,
    driftMs: Number(raw.drift_ms || 0) || 0,
    correction: raw.correction || "none",
    buffered: status === "buffering" || status === "reconnecting" || status === "preparing",
  };
  if (!opts || opts.render !== false) roomTick();
  return true;
}
function roomSetStatus(status, reason, propagate) {
  if (!roomActive()) return;
  const c = roomClock();
  if (!c || !ROOM_STATUS_TEXT[status]) return;
  if (c.status === status && c.reason === reason) return;
  roomSetTimeline(Object.assign({}, c, {
    time: c.pos, status: status, reason: reason || "",
    state_seq: c.state_seq + 1, anchor_wall_ms: Date.now(),
  }));
  if (propagate && !roomApplying()) {
    roomPropose("room_status", { status: status, reason: reason || "",
      time: c.pos, song_key: c.song_key, song_rev: c.song_rev });
  }
  if (window.ListenUI && window.ListenUI.renderSync) window.ListenUI.renderSync(roomClock());
}
function roomCorrectDrift(c) {
  if (roomApplying() || window.Listen.role !== "host" || !audio.src ||
      !Number.isFinite(audio.duration) || c.status !== "playing") return;
  const actual = audio.currentTime || 0;
  const driftMs = (actual - c.pos) * 1000;
  const abs = Math.abs(driftMs);
  let correction = abs <= 200 ? "none" : abs <= 500 ? "rate" : abs <= 1000 ? "reanchor" : "seek";
  if (correction === "seek") {
    try { audio.currentTime = c.pos; } catch (e) {}
  } else if (correction === "reanchor") {
    roomSetTimeline(Object.assign({}, c, {
      time: actual, state_seq: c.state_seq + 1, reason: "drift_reanchor",
      correction: correction, anchor_wall_ms: Date.now(),
    }), { render: false });
  } else if (correction === "rate") {
    if (roomRateTimer) clearTimeout(roomRateTimer);
    audio.playbackRate = settings.rate * (driftMs < 0 ? 1.03 : 0.97);
    roomRateTimer = setTimeout(() => { audio.playbackRate = settings.rate; roomRateTimer = null; }, 1000);
  } else if (roomRateTimer) {
    clearTimeout(roomRateTimer); roomRateTimer = null; audio.playbackRate = settings.rate;
  }
  window.Listen.timeline.driftMs = driftMs;
  window.Listen.timeline.correction = correction;
}
function roomTick() {
  if (!roomActive()) return;
  if (window.BiliLive && window.BiliLive.isActive && window.BiliLive.isActive()) return;
  const c = roomClock();
  if (!c) return;
  const d = c.duration || (Number.isFinite(audio.duration) ? audio.duration : 0);
  const t = Math.min(c.pos, d || c.pos);
  if (!seekDrag.on) {
    $("t-cur").textContent = fmt(t);
    $("t-dur").textContent = fmt(d);
    $("seek-fill").style.width = (d ? (t / d * 100) : 0) + "%";
  }
  setPlayIcon((c.status === "playing") || (!!c.playing && !c.buffered) || !audio.paused);
  syncLyric();
  syncLoSeek();
  desktopPush(false);
  roomCorrectDrift(c);
  if (Listen.active && window.ListenUI && window.ListenUI.renderSync) window.ListenUI.renderSync(c);
}
function roomResetTimeline() {
  if (roomRateTimer) { clearTimeout(roomRateTimer); roomRateTimer = null; }
  window.Listen.active = false;
  window.Listen.timeline = roomDefaultTimeline();
  window.Listen.loadedMediaKey = "";
  window.Listen.loadedVideoKey = "";
  window.Listen.suppressPersist = false;
  window.Listen.applying = null;
  if (window.ListenUI && window.ListenUI.renderSync) window.ListenUI.renderSync(null);
}
function withApply(origin, fn) {
  const ctx = window.Listen;
  const old = ctx && ctx.applying;
  if (ctx) ctx.applying = origin || "remote";
  try { return fn(); } finally { if (ctx) ctx.applying = old || null; }
}
function roomPropose(type, payload) {
  const L = window.Listen;
  if (!L || !L.active || roomApplying()) return false;
  if (typeof L.propose === "function") { L.propose(type, payload || {}); return true; }
  return false;
}
function roomIntent(type, payload, localFn) {
  if (window.WatchRoom && WatchRoom.active && WatchRoom.intent(type, payload, localFn)) return true;
  if (roomPropose(type, payload)) return true;
  if (typeof localFn === "function") localFn();
  return false;
}
function roomApplyIntent(p) {
  if (!p || typeof p !== "object") return;
  const t = p.type, pl = p.payload || {};
  if (t === "chat" || t === "state" || t === "transport" || t === "hello") return;
  const before = roomSnapshot();
  withApply("remote", () => {
    Listen.suppressPersist = true;
    if (t === "play") audio.play().catch(() => {});
    else if (t === "pause") audio.pause();
    else if (t === "seek") { if (audio.src && audio.duration) audio.currentTime = Math.max(0, Number(pl.time) || 0); }
    else if (t === "set_rate") {
      settings.rate = Number(pl.rate) || 1;
      audio.playbackRate = settings.rate;
      $("lo-video-el").playbackRate = settings.rate;
    }
    else if (t === "set_mode") { state.mode = pl.mode || state.mode; $("btn-mode").innerHTML = MODES[state.mode].icon; }
    else if (t === "prev") prev();
    else if (t === "next" || t === "advance") next();
    else if (t === "play_song" && pl.song) playNow(pl.song, pl.fromList || null);
    else if (t === "queue_add" && pl.song) addToQueue(pl.song);
    else if (t === "feed_enter" && pl.song) playFeed(pl.song, pl.list || [], !!pl.lock);
    else if (t === "feed_exit") exitFeed();
    else if (t === "feed_part") {
      const i = Number(pl.index), s = aq()[i];
      if (s) { aq()[i] = Object.assign({}, s, { extra: pl.extra || {} }); playAt(i); renderQueue(); }
    }
    else if (t === "play_index") playIndexLocal(Number(pl.index), !!pl.main);
    else if (t === "queue_remove") removeAt(Number(pl.index), !!pl.main);
    else if (t === "queue_clear") clearRoomQueueLocal(!!pl.main);
    else if (t === "queue_reorder") applyQueueReorder(Number(pl.from), Number(pl.target), !!pl.main);
    else if (t === "media_reload") {
      biliQn = Number(pl.qn) || null;
      settings.qn = biliQn;
      saveSettings();
      const s = curSong();
      if (s && s.source === "bilibili" && lyricOpen) setVideoSrc(s, biliQn);
    }
    Listen.suppressPersist = false;
    const after = roomSnapshot();
    const songChanged = before.song_key !== after.song_key;
    const reload = t === "media_reload" || t === "feed_part";
    const statusOverride = (t === "room_status" || t === "buffer" || t === "reconnect" || t === "error" || t === "ended")
      ? (ROOM_STATUS_TEXT[pl.status] ? pl.status : before.status) : "";
    let status = before.status;
    if (t === "play") status = "playing";
    else if (t === "pause") status = "paused";
    else if (t === "seek") status = (before.buffered || before.status === "buffering") ? "buffering" :
      (before.status === "paused" ? "paused" : "seeking");
    else if (statusOverride) status = statusOverride;
    else if (t === "media_reload") status = "preparing";
    else if (songChanged || reload) status = "playing";
    let time = before.time;
    if (songChanged || t === "feed_part") time = 0;
    else if (t === "seek") time = Math.max(0, Number(pl.time) || 0);
    else if (statusOverride && pl.time != null) time = Math.max(0, Number(pl.time) || 0);
    else if (t === "play" || t === "pause" || reload) time = before.time;
    let duration = before.duration;
    const nowSong = curSong();
    if (Number.isFinite(audio.duration) && audio.duration > 0) duration = audio.duration;
    else if (songChanged && nowSong) duration = Number(nowSong.duration) || 0;
    const revBump = (songChanged || reload || t === "media_reload") ? 1 : 0;
    roomSetTimeline(Object.assign({}, after, {
      song_key: after.song_key, song_rev: after.song_rev + revBump,
      state_seq: after.state_seq + 1, status: status, time: time, duration: duration,
      rate: t === "set_rate" ? (Number(pl.rate) || 1) : before.rate,
      qn: t === "media_reload" ? (Number(pl.qn) || 16) : after.qn,
      anchor_wall_ms: Date.now(), server_time_ms: 0, reason: pl.reason || t,
      drift_ms: 0, correction: "none",
    }));
    renderQueue(); markPlayingRows();
    if (window.Listen && window.Listen.saveRoomQueue) window.Listen.saveRoomQueue();
  });
}
function roomSnapshot() {
  const s = curSong();
  const c = roomClock();
  const status = c ? c.status : (audio.src ? (audio.paused ? "paused" : "playing") : "idle");
  const tl = Object.assign({}, Listen.timeline);
  const timeline = Object.assign({}, tl, {
    song_key: s ? songKey(s) : (c ? c.song_key : ""),
    song_rev: c ? c.song_rev : (Number(tl.song_rev) || 0),
    state_seq: c ? c.state_seq : (Number(tl.state_seq) || 0),
    status: status, status_text: ROOM_STATUS_TEXT[status] || "同步中",
    time: c ? c.pos : (audio.currentTime || 0),
    duration: c ? c.duration : (Number.isFinite(audio.duration) ? audio.duration : ((s && s.duration) || 0)),
    rate: c ? c.rate : (audio.playbackRate || settings.rate || 1),
    playing: c ? c.playing : (!audio.paused && !!audio.src),
    qn: c ? c.qn : (biliQn || 16),
    anchor_wall_ms: c ? c.anchor_wall_ms : Date.now(),
    anchor_host_mono_ms: c ? c.anchor_host_mono_ms : perfNow(),
    server_time_ms: c ? c.server_time_ms : 0,
    clock_offset_ms: c ? c.clock_offset_ms : 0,
    reason: c ? c.reason : "", drift_ms: c ? c.drift_ms : 0,
    correction: c ? c.correction : "none", buffered: c ? c.buffered : false,
  });
  return {
    song: s ? JSON.parse(JSON.stringify(s)) : null,
    song_key: timeline.song_key,
    queue: JSON.parse(JSON.stringify(state.queue || [])),
    feedQueue: JSON.parse(JSON.stringify(state.feedQueue || [])),
    index: state.index, feedMode: !!state.feedMode,
    feedLocked: !!state.feedLocked,
    mainIndex: state.mainIndex, plView: state.plView, mode: state.mode,
    playing: timeline.playing, time: timeline.time, duration: timeline.duration,
    rate: timeline.rate, qn: timeline.qn, generation: timeline.song_rev,
    song_rev: timeline.song_rev, state_seq: timeline.state_seq,
    status: timeline.status, status_text: timeline.status_text,
    anchor_wall_ms: timeline.anchor_wall_ms,
    anchor_host_mono_ms: timeline.anchor_host_mono_ms,
    server_time_ms: timeline.server_time_ms,
    clock_offset_ms: timeline.clock_offset_ms,
    reason: timeline.reason, drift_ms: timeline.drift_ms,
    correction: timeline.correction, buffered: timeline.buffered,
    timeline: timeline,
  };
}
function roomApplyState(st) {
  if (!st || typeof st !== "object") return;
  const raw = roomStateFlat(st);
  if (!roomCanApply(raw)) return;
  withApply("snapshot", () => {
    Listen.suppressPersist = true;
    if (Array.isArray(st.queue)) state.queue = JSON.parse(JSON.stringify(st.queue));
    if (Array.isArray(st.feedQueue)) state.feedQueue = JSON.parse(JSON.stringify(st.feedQueue));
    state.feedMode = !!st.feedMode;
    state.feedLocked = !!st.feedLocked;
    state.mainIndex = Number.isFinite(st.mainIndex) ? st.mainIndex : -1;
    state.plView = st.plView || "feed";
    state.mode = st.mode || "loop";
    if (Number.isFinite(st.index)) state.index = st.index;
    const qn = Number(raw.qn || 16) || 16;
    settings.rate = Number(raw.rate || 1) || 1;
    audio.playbackRate = settings.rate;
    $("lo-video-el").playbackRate = settings.rate;
    const loSpeed = $("lo-speed");
    if (loSpeed) loSpeed.value = String(settings.rate);
    refreshSelects();
    const s = curSong();
    if (s) {
      $("playerbar")?.classList.remove("live-mode", "live-paused");
      const key = songKey(s);
      const mediaKey = key + "|" + (Number(raw.song_rev) || 0) + "|" + qn;
      $("pb-title").textContent = s.title || "";
      $("pb-artist").textContent = (s.artist || "—") + " · " + (SRC_NAME[s.source] || s.source);
      const pcs = coverSrc(s);
      $("pb-cover").innerHTML = pcs ? '<img src="' + esc(pcs) + '">' : "♪";
      audio.dataset.key = key;
      audio.dataset.resume = "";
      if (Listen.role === "host" || (window.WatchRoom && WatchRoom.active)) {
        biliQn = qn;
        if (Listen.loadedMediaKey !== mediaKey) {
          if (!raw.playing && !audio.paused) audio.pause();
          audio.src = proxyUrl(s);
          Listen.loadedMediaKey = mediaKey;
        }
        if (s.source === "bilibili" && lyricOpen && Listen.loadedVideoKey !== mediaKey) {
          setupVideo(s);
          Listen.loadedVideoKey = mediaKey;
        }
        if (raw.playing) audio.play().catch(() => {}); else audio.pause();
        state.playing = !audio.paused;
        setPlayIcon(!audio.paused, true);
      } else {
        if (audio.hasAttribute("src")) { audio.pause(); audio.removeAttribute("src"); audio.load(); }
        const vel = $("lo-video-el");
        if (vel && vel.getAttribute("src")) { vel.pause(); vel.removeAttribute("src"); vel.load(); }
      }
      if (desktopLyrics.enabled) desktopBeginSong(s);
      if (lyricOpen && s.source !== "bilibili") setupVideo(s);
      loadLyrics(s);
    } else {
      state.playing = false;
      setPlayIcon(false, true);
      desktopReset();
      mediaReset();
    }
    roomSetTimeline(raw, { origin: "apply", render: false });
    if (s) {
      mediaUpdateMetadata(s);
      mediaUpdateState();
      mediaUpdatePosition();
    }
    renderQueue(); markPlayingRows();
    const modeBtn = $("btn-mode");
    if (modeBtn) { modeBtn.innerHTML = MODES[state.mode].icon; modeBtn.title = MODES[state.mode].name; }
    Listen.suppressPersist = false;
    roomTick();
    // 房间内列表变化也要落到房间自己的存储里
    if (window.Listen && window.Listen.active && window.Listen.saveRoomQueue) {
      window.Listen.saveRoomQueue();
    }
  });
}
window.MusicHubPlayer = {
  snapshot: roomSnapshot,
  apply: roomApplyState,
  applyIntent: roomApplyIntent,
  setTimeline: roomSetTimeline,
  setStatus: roomSetStatus,
  canApply: roomCanApply,
  tick: roomTick,
  reset: roomResetTimeline,
  clock: roomClock,
  withApply: withApply,
  propose: roomPropose,
  songKey: songKey,
  song: curSong(),
  state: state,
  audio: audio,
  renderLists: () => { renderQueue(); markPlayingRows(); },
  // 离开一起听后把日常列表立刻落盘(此时已不在房间, saveQueue 会写日常队列)
  saveQueueNow: () => saveQueue(),
  async recordDouyuHistory({room_id, title, uname, cover, area_name}) {
    try {
      const result = await postJSON("/api/douyu/live/history", {room_id, title, uname, cover, area_name});
      if (!result.ok) throw new Error();
      if (state.view?.type === "douyu_history") showDouyuHistory();
    } catch {
      toast("无法保存斗鱼观看历史");
    }
  },
  // 直播流使用独立"直播列表"(不覆盖日常音乐播放列表, 也不覆盖当前视频列表)
  enterLiveFeed: (liveSong, liveList) => {
    if (!liveSong) return;
    const list = Array.isArray(liveList) && liveList.length ? liveList.slice() : [liveSong];
    let idx = list.findIndex((q) => sameSong(q, liveSong));
    if (idx < 0) {
      list.unshift(liveSong);
      idx = 0;
    }
    state.liveQueue = list;
    state.liveIndex = idx;
    state.plView = "live";
    renderQueue();
  },
  updateLiveFeedItem: (liveSong) => {
    if (!liveSong || !state.liveQueue.length) return;
    const idx = state.liveQueue.findIndex((q) => sameSong(q, liveSong));
    if (idx >= 0) {
      state.liveQueue[idx] = Object.assign({}, state.liveQueue[idx], liveSong);
      renderQueue();
    }
  },
  exitLiveFeed: () => {
    state.liveIndex = -1;
    if (state.plView === "live") {
      state.plView = state.feedMode ? "feed" : "main";
    }
    renderQueue();
  },
  clearPlayerBar: (titleText = "未在播放") => {
    playVersion++;
    clearTimeout(skipTimer);
    skipTimer = null;
    state.playing = false;
    try { audio.pause(); audio.removeAttribute("src"); audio.load(); } catch (e) {}
    audio.dataset.key = "";
    audio.dataset.resume = "";
    $("playerbar")?.classList.remove("live-mode", "live-paused");
    $("pb-title").textContent = titleText || "未在播放";
    $("pb-artist").textContent = "— · —";
    $("pb-cover").innerHTML = "<span>♪</span>";
    $("seek-fill").style.width = "0";
    $("t-cur").textContent = "0:00";
    $("t-dur").textContent = "0:00";
    setPlayIcon(false, true);
    desktopReset();
    mediaReset();
  },
  // 离开一起听后把播放栏挂回日常列表当前那首(暂停态), 不动 settings.pos
  restorePlayerBar: (savedMeta) => {
    const s = curSong();
    const audio = window.MusicHubPlayer.audio;
    try { audio.pause(); } catch (e) {}
    state.playing = false;
    $("playerbar")?.classList.remove("live-mode", "live-paused");
    if (!s) {
      state.index = -1;
      try { audio.removeAttribute("src"); audio.load(); } catch (e) {}
      audio.dataset.key = "";
      audio.dataset.resume = "";
      $("pb-title").textContent = "未在播放";
      $("pb-artist").textContent = "— · —";
      $("pb-cover").innerHTML = "<span>♪</span>";
      $("seek-fill").style.width = "0";
      $("t-cur").textContent = "0:00";
      $("t-dur").textContent = "0:00";
      setPlayIcon(false, true);
      desktopReset();
      mediaReset();
      return;
    }
    const key = songKey(s);
    let t = 0;
    if (savedMeta && Number.isFinite(savedMeta.time) && savedMeta.time > 0) {
      t = savedMeta.time;
    } else if (settings.pos && settings.pos.key === key && settings.pos.time > 0) {
      t = settings.pos.time;
    }
    const dur = (savedMeta && Number.isFinite(savedMeta.duration) && savedMeta.duration > 0)
      ? savedMeta.duration
      : (Number(s.duration) || 0);
    $("pb-title").textContent = s.title || "未在播放";
    $("pb-artist").textContent = (s.artist || "—") + " · " + (SRC_NAME[s.source] || s.source);
    const pcs = coverSrc(s);
    $("pb-cover").innerHTML = pcs ? '<img src="' + esc(pcs) + '">' : "♪";
    audio.dataset.key = key;
    audio.dataset.resume = t > 0.5 ? String(t) : "";
    audio.src = proxyUrl(s);
    $("seek-fill").style.width = (dur ? Math.min(1, t / dur) * 100 : 0) + "%";
    $("t-cur").textContent = fmt(t);
    $("t-dur").textContent = dur ? fmt(dur) : "0:00";
    setPlayIcon(false, true);
    if (desktopLyrics.enabled) {
      desktopBeginSong(s);
      loadLyrics(s);
      desktopPush(true);
    } else {
      desktopReset();
    }
    mediaUpdateMetadata(s);
    mediaUpdateState();
    mediaUpdatePosition();
  },
};
window.toast = toast;
window.esc = esc;
// Windows 媒体风格播放模式图标
const _st = 'fill="none" stroke="currentColor" stroke-width="3.4" stroke-linecap="round" stroke-linejoin="round"';
const MODES = {
  loop:    { icon: '<svg viewBox="0 0 48 48"><g ' + _st + '><path d="M12 20v-2a6 6 0 0 1 6-6h18"/><path d="M30 6l6 6-6 6"/><path d="M36 28v2a6 6 0 0 1-6 6H12"/><path d="M18 42l-6-6 6-6"/></g></svg>', name: "列表循环" },
  single:  { icon: '<svg viewBox="0 0 48 48"><g ' + _st + '><path d="M12 20v-2a6 6 0 0 1 6-6h18"/><path d="M30 6l6 6-6 6"/><path d="M36 28v2a6 6 0 0 1-6 6H12"/><path d="M18 42l-6-6 6-6"/></g><text x="24" y="30" font-size="16" font-weight="600" text-anchor="middle" fill="currentColor">1</text></svg>', name: "单曲循环" },
  order:   { icon: '<svg viewBox="0 0 48 48"><g ' + _st + '><path d="M8 17h24"/><path d="M25 9l9 8-9 8"/><path d="M8 33h24"/><path d="M25 25l9 8-9 8"/></g></svg>', name: "顺序播放" },
  shuffle: { icon: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M10.59 9.17 5.41 4 4 5.41l5.17 5.17 1.42-1.41zM14.5 4l2.04 2.04L4 18.59 5.41 20 17.96 8.04 20 10V4h-5.5zm.33 9.41-1.41 1.41 3.13 3.13L14.5 20H20v-5.5l-2.04 2.04-3.13-3.13z"/></svg>', name: "随机播放" },
};

// ---------------- 工具 ----------------
function fmt(sec) {
  sec = Math.max(0, Math.floor(sec || 0));
  const m = Math.floor(sec / 60), s = sec % 60;
  return m + ":" + String(s).padStart(2, "0");
}
function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
const AUDIO_QUALITY_OPTIONS = [
  { key: "standard", short: "标准", label: "标准音质（128k）" },
  { key: "higher", short: "较高", label: "较高音质（192k）" },
  { key: "exhigh", short: "极高", label: "极高音质（320k）" },
  { key: "lossless", short: "无损", label: "无损音质（FLAC）" },
  { key: "hires", short: "Hi-Res", label: "Hi-Res 高解析度" },
];
function audioQualityMeta(v) {
  const k = normalizeAudioQuality(v);
  return AUDIO_QUALITY_OPTIONS.find((x) => x.key === k) || AUDIO_QUALITY_OPTIONS[2];
}
function syncAudioQualityButton() {
  const btn = $("btn-audio-quality");
  if (!btn) return;
  const meta = audioQualityMeta(settings.audioQuality);
  btn.textContent = meta.short;
  btn.title = "音乐音质：" + meta.label + "（点击切换）";
}
function applyAudioQualityChoice(newQuality, reloadCurrent) {
  const q = normalizeAudioQuality(newQuality);
  const changed = settings.audioQuality !== q;
  settings.audioQuality = q;
  if ($("set-audio-quality")) $("set-audio-quality").value = q;
  syncAudioQualityButton();
  window.MusicHubControls?.refreshSelects?.();
  if (!changed) return;
  saveSettings();
  const meta = audioQualityMeta(q);
  toast("音质已切换为：" + meta.label);
  if (!reloadCurrent) return;
  const cur = curSong();
  if (!cur || !["netease", "qq", "migu"].includes(cur.source)) return;
  if (window.WatchRoom && WatchRoom.isMember && WatchRoom.isMember()) return;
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
function openAudioQualityMenu(anchorBtn) {
  const menu = ensureCtxMount();
  menu.innerHTML = "";
  const curQ = normalizeAudioQuality(settings.audioQuality);
  AUDIO_QUALITY_OPTIONS.forEach((opt) => {
    const d = document.createElement("div");
    d.className = "ctx-item";
    d.textContent = (opt.key === curQ ? "✓ " : "　 ") + opt.label;
    if (opt.key === curQ) d.style.color = "var(--accent)";
    d.addEventListener("click", () => {
      hideCtx();
      applyAudioQualityChoice(opt.key, true);
    });
    menu.appendChild(d);
  });
  menu.classList.remove("hidden");
  const rect = anchorBtn.getBoundingClientRect();
  const mw = menu.offsetWidth || 190;
  const mh = menu.offsetHeight || 200;
  menu.style.left = Math.max(8, Math.min(rect.right - mw, innerWidth - mw - 8)) + "px";
  menu.style.top = Math.max(8, rect.top - mh - 8) + "px";
}
function normalizeAudioQuality(v) {
  const s = String(v || "").trim().toLowerCase();
  return ["standard", "higher", "exhigh", "lossless", "hires"].includes(s) ? s : "exhigh";
}
function isLocalVideo(s) {
  return !!(s && s.source === "local" && s.extra && s.extra.kind === "video" && s.extra.open_token);
}
function proxyUrl(s) {
  if (window.WatchRoom && WatchRoom.mediaUrl && WatchRoom.active) {
    const watchedUrl = WatchRoom.mediaUrl(s, "audio");
    if (watchedUrl) return watchedUrl;
  }
  if (s.source === "local") {
    if (s.extra && s.extra.open_token)
      return withTok("/openfile?k=" + encodeURIComponent(s.extra.open_token));
    return withTok("/file?name=" + encodeURIComponent(s.file || s.id || ""));
  }
  const qParam = ["netease", "qq", "migu"].includes(s.source)
    ? ("&quality=" + encodeURIComponent(normalizeAudioQuality(settings.audioQuality)))
    : "";
  return withTok("/proxy?source=" + encodeURIComponent(s.source) +
         "&id=" + encodeURIComponent(s.id) +
         "&extra=" + encodeURIComponent(JSON.stringify(s.extra || {})) + qParam);
}
let toastTimer = null;
function toast(msg, ms) {
  let t = $("toast");
  if (!t) {
    t = document.createElement("div");
    t.id = "toast";
    t.style.cssText = "position:fixed;bottom:110px;left:50%;transform:translateX(-50%);" +
      "background:rgba(0,0,0,.85);color:#fff;padding:10px 22px;border-radius:20px;" +
      "font-size:14px;z-index:1200;pointer-events:none;transition:opacity .3s;max-width:70vw;";
    document.body.appendChild(t);
  }
  t.textContent = msg;
  // 全屏时 toast 需挂在全屏元素内才可见
  const fsEl = document.fullscreenElement;
  if (fsEl && t.parentElement !== fsEl) fsEl.appendChild(t);
  else if (!fsEl && t.parentElement !== document.body) document.body.appendChild(t);
  t.style.opacity = "1";
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.style.opacity = "0"; }, ms || 2200);
}
// 应用内确认弹窗(替代原生 confirm, 深色主题, 支持全屏)
function showConfirm(msg, okText) {
  return new Promise((resolve) => {
    const old = document.getElementById("cfm-modal");
    if (old) old.remove();
    const m = document.createElement("div");
    m.id = "cfm-modal";
    m.className = "cfm-mask";
    m.innerHTML =
      '<div class="cfm-box"><div class="cfm-msg">' + esc(msg) + '</div>' +
      '<div class="cfm-actions"><button class="cfm-btn ghost" id="cfm-no">取消</button>' +
      '<button class="cfm-btn danger" id="cfm-yes">' + esc(okText || "确定") + '</button></div></div>';
    const host = document.fullscreenElement || document.body;
    host.appendChild(m);
    const done = (v) => { m.remove(); resolve(v); };
    m.addEventListener("click", (e) => {
      if (e.target === m) done(false);
      else if (e.target.id === "cfm-yes" || e.target.closest("#cfm-yes")) done(true);
      else if (e.target.id === "cfm-no" || e.target.closest("#cfm-no")) done(false);
    });
  });
}
async function api(path) {
  const r = await fetch(path);
  return r.json();
}
const SRC_NAME = { netease: "网易", qq: "QQ", migu: "咪咕", bilibili: "B站", douyin: "抖音", douyu: "斗鱼", local: "已下载" };
// 各音源品牌 logo(官方图标 / 内联 SVG, 无外网依赖)
const DOUYIN_LOGO = '<img src="/web/img/douyin.png" alt="抖音">';
const SRC_LOGO = {
  netease: '<img src="/web/img/netease.png" alt="网易云音乐">',
  qq: '<img src="/web/img/qq.png" alt="QQ音乐">',
  migu: '<img src="/web/img/migu.png" alt="咪咕音乐">',
  bilibili: '<img src="/web/img/bilibili.png" alt="哔哩哔哩">',
  douyin: DOUYIN_LOGO,
  douyu: '<img src="/web/img/douyu.png" alt="斗鱼直播">',
};

// 队列持久化(防抖)
// 启动恢复保护: 用户修改过队列/设置后, 迟到的 /api/queue、/api/settings 响应不得覆盖
let userTouchedQueue = false;
let userTouchedSettings = false;
let bootSettings = null;
let saveTimer = null;
let setTimer = null;
// 待保存状态跟踪: 保存最近一次尚未发出的 body; flush 后清空避免重复发送, 新修改重新置位
let pendingQueueBody = null;
let pendingSettingsBody = null;
// 队列请求体(契约 B): {songs, index}; feedMode 下 index 取 state.mainIndex, 空队列取 -1
function queueBody() {
  return JSON.stringify({ songs: state.queue, index: state.feedMode ? state.mainIndex : state.index });
}
// 统一发送: 非 2xx 或 reject 都经 toast 可见提示(含状态码/错误类型), 不抛异常/不重排定时器(无重试风暴)
// keepalive=true 用于退出/切后台 flush; 每源约 64KB 预算: 超阈值改用普通 fetch 并可见提示, 不静默截断
function doSave(path, bodyStr, label, keepalive) {
  const init = {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: bodyStr,
  };
  if (keepalive) {
    let bytes = bodyStr.length;
    try { bytes = new TextEncoder().encode(bodyStr).length; } catch (e) {}
    if (bytes > 60000) toast(label + "较大, 改用后台保存", 2600);
    else init.keepalive = true;
  }
  fetch(path, init)
    .then((r) => { if (!r.ok) toast(label + "保存失败(" + r.status + ")", 2600); })
    .catch(() => { toast(label + "保存失败(网络错误)", 2600); });
}
// 退出/切后台前统一 flush: 绕过防抖等待, 立即发出尚未发送的队列/设置保存, 然后清待保存标志
function flushPendingSaves() {
  if (saveTimer) { clearTimeout(saveTimer); saveTimer = null; }
  if (setTimer) { clearTimeout(setTimer); setTimer = null; }
  if (pendingQueueBody !== null) {
    const b = pendingQueueBody; pendingQueueBody = null;
    doSave("/api/queue", b, "队列", true);
  }
  if (pendingSettingsBody !== null) {
    const b = pendingSettingsBody; pendingSettingsBody = null;
    doSave("/api/settings", b, "设置", true);
  }
}
function saveQueue() {
  if (window.Listen && window.Listen.suppressPersist) return;
  // 房间内有独立播放列表, 不写入日常队列, 改存房间自己的列表
  if (roomActive()) {
    if (window.Listen && window.Listen.saveRoomQueue) window.Listen.saveRoomQueue();
    return;
  }
  userTouchedQueue = true;
  pendingQueueBody = queueBody();
  clearTimeout(saveTimer);
  saveTimer = setTimeout(() => {
    saveTimer = null;
    if (pendingQueueBody === null) return;
    const b = pendingQueueBody; pendingQueueBody = null;
    doSave("/api/queue", b, "队列", false);
  }, 400);
}

// 设置持久化(音量 + 播放进度 + 代理 + 字体 + 程序皮肤), 保存到本地 data/settings.json
const DEFAULT_PROXY = { mode: "system", http: "", https: "" };
const DEFAULT_GITHUB_ACCEL = { mode: "auto", mirror: "" };
const DEFAULT_FONT = {
  ui_family: "Microsoft YaHei", ui_scale: 1,
  lyrics_family: "Microsoft YaHei UI", lyrics_size: 28,
};
const DEFAULT_SKIN = { enabled: false, type: "", url: "", data: "", fit: "cover", name: "", size: 0 };
const WINDOW_SIZE_PRESETS = {
  compact: [1280, 720],
  standard: [1600, 900],
  wide: [1920, 1080],
  large: [2560, 1440],
  xlarge: [3200, 1800],
};
const DEFAULT_WINDOW_SIZE = { preset: "default", width: 1280, height: 820 };
let lastWinSizeInfo = null;
let settings = {
  volume: 0.8, pos: null, rate: 1,
  appearance: "classic",
  audioQuality: "exhigh",
  biliAnonymous: false,
  windowSize: Object.assign({}, DEFAULT_WINDOW_SIZE),
  proxy: Object.assign({}, DEFAULT_PROXY),
  githubAccel: Object.assign({}, DEFAULT_GITHUB_ACCEL),
  font: Object.assign({}, DEFAULT_FONT),
  skin: Object.assign({}, DEFAULT_SKIN),
};  // pos: {key, time}
function normalizeWindowSize(value) {
  const s = value && typeof value === "object" ? value : {};
  const rawP = typeof s.preset === "string" ? s.preset.trim().toLowerCase() : "default";
  const preset = ["default", "compact", "standard", "wide", "large", "xlarge", "custom"].includes(rawP) ? rawP : "default";
  const rawW = Number(s.width);
  const rawH = Number(s.height);
  const width = Number.isFinite(rawW) && rawW > 0 ? Math.max(800, Math.min(3840, Math.round(rawW))) : DEFAULT_WINDOW_SIZE.width;
  const height = Number.isFinite(rawH) && rawH > 0 ? Math.max(500, Math.min(2160, Math.round(rawH))) : DEFAULT_WINDOW_SIZE.height;
  return { preset, width, height };
}
function saveSettings() {
  if (window.Listen && window.Listen.suppressPersist) return;
  userTouchedSettings = true;
  pendingSettingsBody = JSON.stringify(settingSnapshot());
  clearTimeout(setTimer);
  setTimer = setTimeout(() => {
    setTimer = null;
    if (pendingSettingsBody === null) return;
    const b = pendingSettingsBody; pendingSettingsBody = null;
    doSave("/api/settings", b, "设置", false);
  }, 600);
}
let lastPosSave = 0;
function settingSnapshot() {
  const out = Object.assign({}, bootSettings || {}, settings);
  out.skin = skinForSave(settings.skin);
  return out;
}
function savePos() {
  if (window.Listen && (window.Listen.active || window.Listen.suppressPersist)) return;
  if (audio.duration && audio.currentTime > 3 && audio.dataset.key) {
    settings.pos = { key: audio.dataset.key, time: audio.currentTime };
  } else {
    settings.pos = null;
  }
  saveSettings();
}

function cssFontFamily(name) {
  // 字体名含空格时加引号; 服务端已禁止引号/分号等危险字符
  return /^[A-Za-z0-9_-]+$/.test(name) ? name : '"' + name + '"';
}
function applyFontSettings() {
  const f = settings.font || DEFAULT_FONT;
  document.documentElement.style.setProperty("--font-family", cssFontFamily(f.ui_family));
  document.documentElement.style.setProperty("--font-scale", String(f.ui_scale));
}
function normalizeSkin(value) {
  const s = value && typeof value === "object" ? value : {};
  const url = typeof s.url === "string" ? s.url : (typeof s.path === "string" ? s.path : "");
  const data = typeof s.data === "string" ? s.data : "";
  const m = data.match(/^data:(image|video)\/[a-z0-9.+-]+(?:;[^,]*)?,/i);
  const type = s.type === "image" || s.type === "video" ? s.type : (m ? m[1].toLowerCase() : "");
  const fit = ["fill", "contain", "cover"].includes(s.fit) ? s.fit : DEFAULT_SKIN.fit;
  // 仅允许本地皮肤端点；媒体文件会在渲染时由 skinMediaSrc 追加本次启动令牌。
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
  const validData = data && m && m[1].toLowerCase() === type;
  // 兼容旧版本 data URL，同时接受上传接口返回的相对/绝对 URL。
  if ((!validUrl && !validData) || !type) return Object.assign({}, DEFAULT_SKIN, { fit });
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
  // 旧图片 data URL 可继续兼容；视频 data URL 不再写入设置请求体。
  if (!s.url && s.data && s.type === "image") out.data = s.data;
  if (!s.url && s.type === "video") out.enabled = false;
  return out;
}
function skinObjectFit(fit) {
  return ["fill", "contain", "cover"].includes(fit) ? fit : DEFAULT_SKIN.fit;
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
    const p = video.play();
    if (p && typeof p.catch === "function") p.catch(() => {});
  } else {
    img.style.display = "block";
    img.src = source;
  }
}
let skinDraft = Object.assign({}, DEFAULT_SKIN);
let skinUploadPending = false;
let skinUploadSeq = 0;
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
    media.addEventListener("canplay", () => { const p = media.play(); if (p) p.catch(() => {}); }, { once: true });
  }
  box.appendChild(media);
  name.textContent = s.name ? (s.name + (s.size ? " · " + (s.size / 1048576).toFixed(1) + " MB" : "")) : "已选择皮肤";
}
function skinFileError(message) {
  $("set-msg").textContent = message;
  $("set-skin-file").value = "";
  setSkinUploadPending(false);
}
function loadSkinFile(file) {
  if (!file) return;
  const isImage = file.type && file.type.startsWith("image/");
  const isVideo = file.type && file.type.startsWith("video/");
  if (!isImage && !isVideo) {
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
  $("set-msg").textContent = "正在上传皮肤…";
  const queryName = encodeURIComponent(file.name || "skin");
  fetch("/api/skin?name=" + queryName, {
    method: "POST",
    headers: { "Content-Type": file.type || (isVideo ? "video/mp4" : "image/png") },
    body: file,
  }).then(async (r) => {
    const raw = await r.text();
    let j = {};
    try { j = raw ? JSON.parse(raw) : {}; } catch (_) { j = { url: raw.trim() }; }
    if (!r.ok) throw new Error(j.error || "HTTP " + r.status);
    if (requestSeq !== skinUploadSeq) return;
    const item = (j && typeof j.skin === "object") ? j.skin : j;
    const uploadedName = item && (item.name || item.file);
    const url = item && (item.url || item.path || item.src ||
      (uploadedName ? "/skin?name=" + encodeURIComponent(uploadedName) : ""));
    if (!url || typeof url !== "string") throw new Error("服务器未返回皮肤地址");
    skinDraft = normalizeSkin({
      enabled: true,
      type: isVideo ? "video" : "image",
      url,
      fit: $("set-skin-fit").value,
      name: (file.name || item.name || "").slice(0, 160),
      size: Number(item.size) || file.size,
    });
    renderSkinPreview(skinDraft);
    $("set-msg").textContent = "皮肤已上传，点击保存后生效";
    setSkinUploadPending(false);
  }).catch((e) => {
    if (requestSeq === skinUploadSeq) skinFileError("皮肤上传失败：" + (e.message || e));
    else setSkinUploadPending(false);
  });
}
const FONT_FAMILIES = [
  "Microsoft YaHei", "Microsoft YaHei UI", "SimHei", "SimSun", "KaiTi",
  "DengXian", "PingFang SC", "Segoe UI", "Arial", "Consolas",
];
const {refreshSelects, closeSelect, applyAppearance, normalizeAppearance} = window.MusicHubControls;

let desktopAppearance = "classic";
let nativeAppearanceTask = Promise.resolve();

function applyDesktopAppearance(value) {
  const appearance = normalizeAppearance(value);
  const glass = appearance === "capsule-light";
  const dark = !appearance.endsWith("-light");
  desktopAppearance = appearance;
  applyAppearance(appearance);
  if (!glass) delete document.documentElement.dataset.windowGlass;
  const native = desktopApi();
  if (!native || typeof native.set_window_glass !== "function") return;
  nativeAppearanceTask = nativeAppearanceTask.then(async () => {
    if (desktopAppearance !== appearance) return;
    try {
      const out = await native.set_window_glass(glass, dark);
      if (desktopAppearance === appearance && out?.active === true) {
        document.documentElement.dataset.windowGlass = "true";
      } else if (desktopAppearance === appearance) {
        delete document.documentElement.dataset.windowGlass;
      }
    } catch (error) {
      if (desktopAppearance === appearance) delete document.documentElement.dataset.windowGlass;
    }
  });
}
function fontOptions(families, select, current) {
  const names = Array.isArray(families) && families.length ? families.slice() : FONT_FAMILIES.slice();
  if (current && !names.includes(current)) names.push(current);
  select.innerHTML = names.map((n) => '<option value="' + esc(n) + '">' + esc(n) + "</option>").join("");
  select.value = current;
  refreshSelects();
}
function collectSettingsForm() {
  const winPresetEl = $("set-win-preset");
  const winPreset = winPresetEl ? winPresetEl.value : (settings.windowSize?.preset || DEFAULT_WINDOW_SIZE.preset);
  let winWidth = DEFAULT_WINDOW_SIZE.width;
  let winHeight = DEFAULT_WINDOW_SIZE.height;
  if (winPreset === "custom") {
    winWidth = Math.round(Number($("set-win-width")?.value));
    winHeight = Math.round(Number($("set-win-height")?.value));
  } else if (WINDOW_SIZE_PRESETS[winPreset]) {
    [winWidth, winHeight] = WINDOW_SIZE_PRESETS[winPreset];
  }
  return {
    appearance: normalizeAppearance($("set-appearance").value),
    windowSize: { preset: winPreset, width: winWidth, height: winHeight },
    audioQuality: normalizeAudioQuality($("set-audio-quality") ? $("set-audio-quality").value : settings.audioQuality),
    biliAnonymous: !!$("set-bili-anon").checked,
    proxy: {
      mode: $("set-proxy-mode").value,
      http: $("set-proxy-http").value.trim(),
      https: $("set-proxy-https").value.trim(),
    },
    githubAccel: {
      mode: $("set-gh-accel-mode") ? $("set-gh-accel-mode").value : DEFAULT_GITHUB_ACCEL.mode,
      mirror: $("set-gh-accel-mirror") ? $("set-gh-accel-mirror").value.trim() : "",
    },
    font: {
      ui_family: $("set-ui-family").value,
      ui_scale: Number($("set-ui-scale").value),
      lyrics_family: $("set-lyrics-family").value,
      lyrics_size: Number($("set-lyrics-size").value),
    },
    skin: skinForSave(Object.assign({}, normalizeSkin(skinDraft), { fit: skinObjectFit($("set-skin-fit").value) })),
  };
}
function syncWindowSizeInputs() {
  const presetEl = $("set-win-preset");
  const rowEl = $("row-win-custom");
  const wEl = $("set-win-width");
  const hEl = $("set-win-height");
  if (!presetEl || !rowEl || !wEl || !hEl) return;
  const preset = presetEl.value || "default";
  const isCustom = preset === "custom";
  if (!isCustom && WINDOW_SIZE_PRESETS[preset]) {
    wEl.value = String(WINDOW_SIZE_PRESETS[preset][0]);
    hEl.value = String(WINDOW_SIZE_PRESETS[preset][1]);
  } else if (preset === "default" && (!wEl.value || !hEl.value)) {
    wEl.value = String(DEFAULT_WINDOW_SIZE.width);
    hEl.value = String(DEFAULT_WINDOW_SIZE.height);
  }
  rowEl.classList.toggle("hidden", !isCustom);
  wEl.disabled = !isCustom;
  hEl.disabled = !isCustom;
  if (lastWinSizeInfo) syncWindowSizeMeta(lastWinSizeInfo);
}
function syncWindowSizeMeta(info) {
  const winHint = $("set-win-hint");
  const presetEl = $("set-win-preset");
  const wEl = $("set-win-width");
  const hEl = $("set-win-height");
  if (!info || !info.ok) {
    if (winHint) winHint.textContent = "按屏幕物理像素设置窗口尺寸（超出可用区或低于最小视口时自动适配）。";
    return;
  }
  const minW = Number(info.min_width) || 800;
  const minH = Number(info.min_height) || 500;
  const workW = Number(info.work_width) || 3840;
  const workH = Number(info.work_height) || 2160;
  const pct = Math.round((Number(info.scale) || 1) * 100);
  if (presetEl) {
    const curVal = presetEl.value || "default";
    Array.from(presetEl.options).forEach((opt) => {
      const dims = WINDOW_SIZE_PRESETS[opt.value];
      if (!dims) { opt.hidden = false; return; }
      const outOfRange = dims[0] < minW || dims[1] < minH || dims[0] > workW || dims[1] > workH;
      opt.hidden = outOfRange && opt.value !== curVal;
    });
  }
  if (wEl) {
    wEl.min = String(minW);
    wEl.max = String(workW);
    wEl.placeholder = `宽 (${minW}-${workW})`;
  }
  if (hEl) {
    hEl.min = String(minH);
    hEl.max = String(workH);
    hEl.placeholder = `高 (${minH}-${workH})`;
  }
  if (winHint) {
    winHint.textContent = `当前物理尺寸 ${info.width}×${info.height}（桌面缩放 ${pct}%，可用范围 ${minW}–${workW} × ${minH}–${workH}）。`;
  }
  refreshSelects();
}
function renderSettingsForm(override) {
  const o = override || {};
  const p = Object.assign({}, DEFAULT_PROXY, settings.proxy || {}, o.proxy || {});
  const ga = Object.assign({}, DEFAULT_GITHUB_ACCEL, settings.githubAccel || {}, o.githubAccel || {});
  const f = Object.assign({}, DEFAULT_FONT, settings.font || {}, o.font || {});
  const ws = normalizeWindowSize(o.windowSize || settings.windowSize);
  $("set-appearance").value = settings.appearance;
  if ($("set-win-preset")) $("set-win-preset").value = ws.preset;
  if ($("set-win-width")) $("set-win-width").value = String(ws.width);
  if ($("set-win-height")) $("set-win-height").value = String(ws.height);
  if ($("set-audio-quality")) $("set-audio-quality").value = normalizeAudioQuality(o.audioQuality || settings.audioQuality);
  $("set-bili-anon").checked = !!settings.biliAnonymous;
  $("set-proxy-mode").value = p.mode;
  $("set-proxy-http").value = p.http || "";
  $("set-proxy-https").value = p.https || "";
  if ($("set-gh-accel-mode")) $("set-gh-accel-mode").value = ga.mode || "auto";
  if ($("set-gh-accel-mirror")) $("set-gh-accel-mirror").value = ga.mirror || "";
  $("set-ui-family").value = f.ui_family;
  $("set-ui-scale").value = String(f.ui_scale);
  $("set-ui-scale-val").textContent = Math.round(f.ui_scale * 100) + "%";
  $("set-lyrics-family").value = f.lyrics_family;
  $("set-lyrics-size").value = String(f.lyrics_size);
  $("set-lyrics-size-val").textContent = String(f.lyrics_size);
  $("set-preview").style.fontFamily = cssFontFamily(f.ui_family);
  skinDraft = normalizeSkin(o.skin || settings.skin);
  $("set-skin-fit").value = skinObjectFit(skinDraft.fit);
  renderSkinPreview(skinDraft);
  $("set-msg").textContent = "";
  syncWindowSizeInputs();
  syncProxyInputs();
  syncGithubAccelInputs();
  refreshSelects();
}
function syncProxyInputs() {
  const on = $("set-proxy-mode").value === "custom";
  $("set-proxy-http").disabled = !on;
  $("set-proxy-https").disabled = !on;
}
function syncGithubAccelInputs() {
  const modeEl = $("set-gh-accel-mode");
  const rowEl = $("row-gh-accel-mirror");
  const inpEl = $("set-gh-accel-mirror");
  const on = !!(modeEl && modeEl.value === "custom");
  if (rowEl) rowEl.classList.toggle("hidden", !on);
  if (inpEl) inpEl.disabled = !on;
}
function renderSettingsFormDefault() {
  skinUploadSeq++;
  setSkinUploadPending(false);
  $("set-appearance").value = "classic";
  if ($("set-win-preset")) $("set-win-preset").value = DEFAULT_WINDOW_SIZE.preset;
  if ($("set-win-width")) $("set-win-width").value = String(DEFAULT_WINDOW_SIZE.width);
  if ($("set-win-height")) $("set-win-height").value = String(DEFAULT_WINDOW_SIZE.height);
  if ($("set-audio-quality")) $("set-audio-quality").value = "exhigh";
  $("set-bili-anon").checked = false;
  applyDesktopAppearance("classic");
  $("set-proxy-mode").value = DEFAULT_PROXY.mode;
  $("set-proxy-http").value = DEFAULT_PROXY.http;
  $("set-proxy-https").value = DEFAULT_PROXY.https;
  if ($("set-gh-accel-mode")) $("set-gh-accel-mode").value = DEFAULT_GITHUB_ACCEL.mode;
  if ($("set-gh-accel-mirror")) $("set-gh-accel-mirror").value = DEFAULT_GITHUB_ACCEL.mirror;
  $("set-ui-family").value = DEFAULT_FONT.ui_family;
  $("set-ui-scale").value = String(DEFAULT_FONT.ui_scale);
  $("set-lyrics-family").value = DEFAULT_FONT.lyrics_family;
  $("set-lyrics-size").value = String(DEFAULT_FONT.lyrics_size);
  $("set-ui-scale-val").textContent = "100%";
  $("set-lyrics-size-val").textContent = String(DEFAULT_FONT.lyrics_size);
  $("set-preview").style.fontFamily = cssFontFamily(DEFAULT_FONT.ui_family);
  skinDraft = Object.assign({}, DEFAULT_SKIN);
  $("set-skin-fit").value = DEFAULT_SKIN.fit;
  renderSkinPreview(skinDraft);
  document.documentElement.style.setProperty("--font-scale", "1");
  $("set-msg").textContent = "已恢复默认，点保存后生效";
  syncWindowSizeInputs();
  syncProxyInputs();
  syncGithubAccelInputs();
  refreshSelects();
}
async function openSettings() {
  loadVersion();
  const nativeFont = {};
  const apiObj = desktopApi();
  const winGroup = $("set-group-window");
  const hasWinApi = !!(apiObj && typeof apiObj.apply_window_size === "function");
  if (winGroup) winGroup.classList.toggle("hidden", !hasWinApi);
  const winHint = $("set-win-hint");
  if (winHint) winHint.textContent = "按屏幕物理像素设置窗口尺寸（超出可用区或低于最小视口时自动适配）。";
  if (hasWinApi && typeof apiObj.window_size_info === "function") {
    try {
      const info = await apiObj.window_size_info();
      if (info && info.ok) {
        lastWinSizeInfo = info;
        syncWindowSizeMeta(info);
      }
    } catch (e) {}
  }
  refreshFileAssocUI();
  if (apiObj && typeof apiObj.desktop_lyrics_state === "function") {
    try {
      const st = await apiObj.desktop_lyrics_state();
      if (st && st.available !== false) {
        if (st.font_family) nativeFont.lyrics_family = st.font_family;
        if (typeof st.font_size === "number") nativeFont.lyrics_size = st.font_size;
        fontOptions(FONT_FAMILIES, $("set-lyrics-family"),
                    nativeFont.lyrics_family || settings.font.lyrics_family);
      }
    } catch (e) {}
  }
  try {
    const r = await api("/api/fonts");
    fontOptions(r.families, $("set-ui-family"), (settings.font || DEFAULT_FONT).ui_family);
    if (!nativeFont.lyrics_family) {
      fontOptions(r.families, $("set-lyrics-family"), (settings.font || DEFAULT_FONT).lyrics_family);
    }
  } catch (e) {
    fontOptions([], $("set-ui-family"), (settings.font || DEFAULT_FONT).ui_family);
    if (!nativeFont.lyrics_family) {
      fontOptions([], $("set-lyrics-family"), (settings.font || DEFAULT_FONT).lyrics_family);
    }
  }
  renderSettingsForm({ font: nativeFont });
  $("settings-modal").classList.remove("hidden");
  refreshSelects();
  refreshMemStats();
  if (memStatsTimer) clearInterval(memStatsTimer);
  memStatsTimer = setInterval(refreshMemStats, 3000);
}
let memStatsTimer = null;
let appVersion = "";
async function loadVersion() {
  const el = $("set-version");
  if (!el) return;
  if (appVersion) { el.textContent = appVersion; return; }
  try {
    const j = await api("/api/version");
    appVersion = j.version || "—";
  } catch (e) {
    appVersion = "—";
  }
  el.textContent = appVersion;
}
async function refreshMemStats() {
  if (document.visibilityState === "hidden") return;
  const apiObj = desktopApi();
  if (!apiObj || typeof apiObj.memory_stats !== "function") {
    $("set-mem-total").textContent = "—";
    $("set-mem-procs").textContent = "—";
    $("set-mem-reclaims").textContent = "—";
    return;
  }
  try {
    const st = await apiObj.memory_stats();
    $("set-mem-total").textContent = Math.round(st.tree_private_ws_mb || 0) + " MB";
    $("set-mem-procs").textContent = (st.process_count || 1) + " 个";
    $("set-mem-reclaims").textContent = (st.reclaims || 0) + " 次";
  } catch (e) {}
}
function closeSettings() {
  applyFontSettings();  // 撤销未保存的实时字号预览
  applyDesktopAppearance(settings.appearance);
  closeSelect();
  if (memStatsTimer) { clearInterval(memStatsTimer); memStatsTimer = null; }
  $("settings-modal").classList.add("hidden");
}
async function saveSettingsForm() {
  if (skinUploadPending) {
    $("set-msg").textContent = "皮肤仍在上传，请稍候";
    return;
  }
  const draft = collectSettingsForm();
  const ws = draft.windowSize || {};
  if (ws.preset === "custom") {
    if (!Number.isInteger(ws.width) || ws.width < 800 || ws.width > 3840 ||
        !Number.isInteger(ws.height) || ws.height < 500 || ws.height > 2160) {
      $("set-msg").textContent = "自定义窗口宽高需为 800–3840 × 500–2160 之间的整数";
      return;
    }
  }
  draft.windowSize = normalizeWindowSize(ws);
  const body = JSON.stringify(Object.assign({}, settingSnapshot(), draft));
  if (setTimer) { clearTimeout(setTimer); setTimer = null; }
  pendingSettingsBody = null;
  try {
    const r = await fetch("/api/settings", {
      method: "POST", headers: { "Content-Type": "application/json" }, body,
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || "HTTP " + r.status);
    userTouchedSettings = true;
    settings.proxy = draft.proxy;
    settings.githubAccel = draft.githubAccel;
    settings.font = draft.font;
    settings.appearance = draft.appearance;
    settings.windowSize = draft.windowSize;
    settings.audioQuality = normalizeAudioQuality(draft.audioQuality);
    syncAudioQualityButton();
    settings.biliAnonymous = !!draft.biliAnonymous;
    settings.skin = normalizeSkin(draft.skin);
    bootSettings = JSON.parse(body);
    applyFontSettings();
    applyDesktopAppearance(settings.appearance);
    applySkinSettings(settings.skin);
    const apiObj = desktopApi();
    if (apiObj && typeof apiObj.apply_window_size === "function") {
      try {
        const wr = await apiObj.apply_window_size(settings.windowSize);
        if (wr && typeof wr.maximized === "boolean" && window._mhSetWindowMaximized) {
          window._mhSetWindowMaximized(wr.maximized);
        }
        if (wr && wr.ok) {
          lastWinSizeInfo = wr;
          syncWindowSizeMeta(wr);
        }
      } catch (e) {}
    }
    if (apiObj && typeof apiObj.desktop_lyrics_font === "function") {
      try {
        await apiObj.desktop_lyrics_font(draft.font.lyrics_family, draft.font.lyrics_size);
      } catch (e) {}
    }
    $("set-msg").textContent = "设置已保存";
    setTimeout(() => { if ($("set-msg").textContent === "设置已保存") $("set-msg").textContent = ""; }, 2200);
  } catch (e) {
    $("set-msg").textContent = "保存失败：" + (e.message || e);
  }
}
let lastFileAssocRegistered = false;
function renderFileAssocStatus(st) {
  const group = $("set-group-default-app");
  const statusEl = $("set-assoc-status");
  const toggleBtn = $("btn-toggle-file-assoc");
  if (!group) return;
  if (!st || st.supported === false) {
    group.classList.add("hidden");
    return;
  }
  group.classList.remove("hidden");
  lastFileAssocRegistered = !!st.registered;
  if (statusEl) {
    if (!st.registered) {
      statusEl.textContent = "未注册";
    } else if (!st.command_match) {
      statusEl.textContent = "需更新路径";
    } else {
      const a = Number(st.audio_default) || 0;
      const at = Number(st.audio_total) || 0;
      const v = Number(st.video_default) || 0;
      const vt = Number(st.video_total) || 0;
      statusEl.textContent = `已注册 · 音频 ${a}/${at} · 视频 ${v}/${vt}`;
    }
  }
  if (toggleBtn) {
    toggleBtn.textContent = st.registered ? "移除系统关联" : "加入“打开方式”菜单";
  }
}
async function refreshFileAssocUI() {
  const group = $("set-group-default-app");
  const apiObj = desktopApi();
  if (!group || !apiObj || typeof apiObj.file_assoc_status !== "function") {
    if (group) group.classList.add("hidden");
    return;
  }
  try {
    renderFileAssocStatus(await apiObj.file_assoc_status());
  } catch (e) {}
}
function setupSettingsUI() {
  $("btn-settings").addEventListener("click", openSettings);
  $("btn-set-default-app")?.addEventListener("click", async (ev) => {
    const apiObj = desktopApi();
    if (!apiObj || typeof apiObj.set_default_media_app !== "function") return;
    const btn = ev.currentTarget;
    if (btn) btn.disabled = true;
    try {
      const r = await apiObj.set_default_media_app();
      if (r && r.status) renderFileAssocStatus(r.status);
      if (r && r.ok) {
        if (r.all_bound) {
          toast("已通过管理员权限自动将 Galaxveil 设为默认音视频应用", 3600);
        } else if (r.opened_settings) {
          const st = r.status || {};
          const bound = (Number(st.audio_default) || 0) + (Number(st.video_default) || 0);
          const total = (Number(st.audio_total) || 0) + (Number(st.video_total) || 0);
          const locked = Number(st.locked_count) || 0;
          toast(`已完成管理员注册（已自动关联 ${bound}/${total} 个格式），剩余 ${locked} 个受 Windows 保护的格式请在系统设置页确认`, 4500);
        } else {
          toast("已打开 Windows 默认应用设置，请选择 Galaxveil", 3200);
        }
      } else if (r && r.cancelled) {
        toast("已取消管理员授权", 2600);
      } else {
        toast("操作失败：" + ((r && r.error) || "未知错误"), 3000);
      }
    } catch (e) {
      toast("操作失败：" + (e.message || e), 3000);
    } finally {
      if (btn) btn.disabled = false;
    }
  });
  $("btn-toggle-file-assoc")?.addEventListener("click", async () => {
    const apiObj = desktopApi();
    if (!apiObj) return;
    try {
      const r = lastFileAssocRegistered
        ? await apiObj.unregister_file_assoc()
        : await apiObj.register_file_assoc();
      if (r && typeof r.supported === "boolean") renderFileAssocStatus(r);
      if (r && r.ok) {
        toast(r.registered ? "已加入 Windows “打开方式”菜单" : "已移除系统文件关联", 2600);
      } else if (r && r.cancelled) {
        toast("已取消管理员授权", 2600);
      } else {
        toast("操作失败：" + ((r && r.error) || "未知错误"), 3000);
      }
    } catch (e) {
      toast("操作失败：" + (e.message || e), 3000);
    }
  });
  window.addEventListener("focus", () => {
    const modal = $("settings-modal");
    if (modal && !modal.classList.contains("hidden")) refreshFileAssocUI();
  });
  $("settings-close").addEventListener("click", closeSettings);
  $("settings-modal").addEventListener("click", (e) => {
    if (!e.target.closest(".set-select")) closeSelect();
    if (e.target.id === "settings-modal") closeSettings();
  });
  $("set-proxy-mode").addEventListener("change", syncProxyInputs);
  $("set-win-preset")?.addEventListener("change", syncWindowSizeInputs);
  $("set-gh-accel-mode")?.addEventListener("change", syncGithubAccelInputs);
  $("set-appearance").addEventListener("change", (event) => applyDesktopAppearance(event.target.value));
  $("set-ui-family").addEventListener("change", () => {
    $("set-preview").style.fontFamily = cssFontFamily($("set-ui-family").value);
  });
  $("set-ui-scale").addEventListener("input", (e) => {
    $("set-ui-scale-val").textContent = Math.round(Number(e.target.value) * 100) + "%";
    document.documentElement.style.setProperty("--font-scale", e.target.value);
  });
  $("set-lyrics-size").addEventListener("input", (e) => {
    $("set-lyrics-size-val").textContent = e.target.value;
  });
  $("set-skin-fit").addEventListener("change", (e) => {
    skinDraft = Object.assign({}, normalizeSkin(skinDraft), { fit: skinObjectFit(e.target.value) });
    renderSkinPreview(skinDraft);
  });
  $("set-skin-file").addEventListener("change", (e) => loadSkinFile(e.target.files && e.target.files[0]));
  $("set-skin-clear").addEventListener("click", () => {
    skinUploadSeq++;
    setSkinUploadPending(false);
    skinDraft = Object.assign({}, DEFAULT_SKIN);
    $("set-skin-fit").value = DEFAULT_SKIN.fit;
    $("set-skin-file").value = "";
    renderSkinPreview(skinDraft);
    $("set-msg").textContent = "已清除皮肤，点击保存后生效";
  });
  $("settings-reset").addEventListener("click", () => {
    renderSettingsFormDefault();
  });
  $("settings-save").addEventListener("click", saveSettingsForm);
}
setupSettingsUI();

// ---------------- 中栏渲染 ----------------
const DEFAULT_EMPTY = '<div class="empty-ic">🎵</div><p>选择音源，搜索你喜欢的音乐</p>';
function showEmpty(html) {
  $("list").innerHTML = "";
  const e = $("empty");
  e.classList.remove("hidden");
  e.innerHTML = html || DEFAULT_EMPTY;
}

// 列表去重: 上游接口同一页可能返回同一条(推荐/歌单/新歌合并), 按 songKey 保序去重,
// 避免界面上出现两条一模一样的歌曲, 也避免它们被当作两首写进播放列表。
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

function renderSongs(songs, opts) {
  opts = opts || {};
  songs = uniqueSongs(songs);
  if (opts.songs) opts.songs = uniqueSongs(opts.songs);
  const e = $("empty");
  e.classList.add("hidden");
  e.innerHTML = "";
  const list = $("list");
  list.innerHTML = "";
  songs.forEach((s, i) => list.appendChild(songRow(s, i, opts)));
}

function songRow(s, i, opts) {
  const row = document.createElement("div");
  row.className = "song-row";
  row.dataset.source = s.source || "";
  row.dataset.songId = String(s.id == null ? "" : s.id);
  row.dataset.songKey = songKey(s);   // 完整身份: 音源+ID+extra(含B站分P cid)
  const cur = curSong();
  const playing = cur === s ||
    (state.index >= 0 && cur && songKey(cur) === row.dataset.songKey);
  if (playing) row.classList.add("playing");
  const vip = s.extra && s.extra.vip ? '<span class="s-vip">VIP</span>' : "";
  row.innerHTML =
    '<div class="s-idx">' + (i + 1) + "</div>" +
    coverHtml(s) +
    '<div class="s-meta"><div class="s-title">' + esc(s.title) + "</div>" +
    '<div class="s-artist">' + esc(s.artist) + (s.album ? " · " + esc(s.album) : "") + "</div></div>" +
    vip +
    '<span class="src-tag">' + (SRC_NAME[s.source] || s.source) + "</span>" +
    '<span class="s-dur">' + (s.duration ? fmt(s.duration) : "") + "</span>" +
    '<button class="s-add" title="加入播放列表">＋</button>';
  row.querySelector(".s-add").addEventListener("click", (e) => {
    e.stopPropagation();
    addToQueue(s);
  });
  row.addEventListener("click", () => {
    if (s.source === "douyin" && !window.WatchRoom?.active) {
      // 点击抖音视频: 用该视频所在的列表刷新视频播放列表(固定集合, 不自动追加推荐)
      playFeed(s, (opts.songs && opts.songs.length) ? opts.songs : [s], true);
      dyPlOpen(s);
      return;
    }
    playNow(s, opts.songs);
  });
  bindLongPress(row, () => openCtxMenu(s, opts));
  return row;
}

const IMG_PROXY_HOSTS = [
  "hdslb.com", "biliimg.com", "bilibili.com",
  "music.126.net", "gtimg.cn", "qpic.cn", "y.qq.com",
  "migu.cn", "miguvideo.com",
  "bytecdn.cn", "byteimg.com", "douyincdn.com", "douyinpic.com",
  "douyinstatic.com", "ixigua.com",
  "pstatp.com", "snssdk.com", "iesdouyin.com",
  "douyucdn.cn", "douyu.com",
];
function proxyImgUrl(url) {
  let u = String(url || "").trim();
  if (!u) return "";
  if (u.startsWith("//")) u = "https:" + u;
  if (!/^https?:\/\//i.test(u)) return u;
  try {
    const host = new URL(u).hostname.toLowerCase();
    if (IMG_PROXY_HOSTS.some((h) => host === h || host.endsWith("." + h))) {
      return withTok("/imgproxy?url=" + encodeURIComponent(u));
    }
  } catch (e) {}
  return u;
}
function coverSrc(s) {
  // 白名单平台封面统一经后端图片代理(防盗链 + 遵循应用内代理设置)
  return proxyImgUrl((s && s.cover) || "");
}
function coverHtml(s) {
  const c = coverSrc(s);
  if (c) {
    return '<img class="s-cover" loading="lazy" src="' + esc(c) +
      '" onerror="this.outerHTML=\'<div class=&quot;s-cover-ph&quot;>♪</div>\'">';
  }
  return '<div class="s-cover-ph">♪</div>';
}

function setCrumb(html) {
  const c = $("crumb");
  if (!html) { c.classList.add("hidden"); return; }
  if (typeof syncBiliSubmenu === "function") syncBiliSubmenu(false);
  c.classList.remove("hidden");
  c.innerHTML = html;
}

function setSearchEnabled(on) {
  const input = $("search-input"), btn = $("btn-search");
  if (!input || !btn) return;
  const box = input.closest(".searchbox");
  if (box) box.classList.toggle("hidden", !on);
  btn.classList.toggle("hidden", !on);
  input.disabled = !on;
  btn.disabled = !on;
  if (!on) input.value = "";
}
// ---------------- 搜索与搜索页(搜索记录 + 热点推荐) ----------------
const SEARCH_LIMIT = 30;
const DESKTOP_SEARCH_HIST_KEY = "mh.desktop.search.history";
const hotSearchCache = {};
let searchHistMem = null;
let searchHistSynced = false;
let searchHistDirty = false;

function readLocalSearchHistory() {
  try {
    const arr = JSON.parse(localStorage.getItem(DESKTOP_SEARCH_HIST_KEY) || "[]");
    return Array.isArray(arr) ? arr.filter((x) => x && x.kw) : [];
  } catch (e) {
    return [];
  }
}
function loadSearchHistory() {
  if (Array.isArray(searchHistMem)) return searchHistMem.slice();
  searchHistMem = readLocalSearchHistory();
  return searchHistMem.slice();
}
function persistSearchHistoryDisk(list) {
  fetch("/api/search/history", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ items: list }),
  }).catch(() => {});
}
function saveSearchHistory(list) {
  const clean = (list || []).slice(0, 30);
  searchHistMem = clean.slice();
  searchHistDirty = true;
  try { localStorage.setItem(DESKTOP_SEARCH_HIST_KEY, JSON.stringify(clean)); } catch (e) {}
  persistSearchHistoryDisk(clean);
}
async function syncSearchHistory(onUpdate) {
  if (searchHistSynced) return;
  try {
    const j = await api("/api/search/history");
    searchHistSynced = true;
    const remote = Array.isArray(j.items) ? j.items.filter((x) => x && x.kw) : [];
    if (searchHistDirty) return;
    if (remote.length) {
      searchHistMem = remote.slice(0, 30);
      try { localStorage.setItem(DESKTOP_SEARCH_HIST_KEY, JSON.stringify(searchHistMem)); } catch (e) {}
      if (onUpdate) onUpdate();
    } else {
      const local = readLocalSearchHistory();
      if (local.length) persistSearchHistoryDisk(local.slice(0, 30));
    }
  } catch (e) {}
}
function addSearchHistory(kw, src) {
  kw = (kw || "").trim();
  if (!kw) return;
  const list = loadSearchHistory().filter((x) => !(x.kw === kw && x.source === src));
  list.unshift({ kw: kw, source: src || state.source, ts: Date.now() });
  saveSearchHistory(list);
}
function removeSearchHistory(kw, src) {
  const list = loadSearchHistory().filter((x) => !(x.kw === kw && x.source === src));
  saveSearchHistory(list);
}
function returnFromSearch() {
  $("search-input").value = "";
  if (state.source === "bilibili" && $("btn-bili-history").classList.contains("active")) return showBiliHistory();
  if (state.source === "douyu" && $("btn-douyu-history").classList.contains("active")) return showDouyuHistory();
  setCrumb("");
  if (state.source === "bilibili") showBiliRecommend(biliRecMode);
  else if (state.source === "douyu") showDouyuLive();
  else if (state.source === "douyin") showDouyinFeed();
  else if (state.source === "netease" || state.source === "qq" || state.source === "migu") showMusicHome(state.source);
  else showEmpty(srcEmptyHtml());
}

async function showSearchHome(forceHot) {
  if (state.source === "douyin") return;
  const src = state.source;
  const showHot = src !== "migu";
  const showDiscover = src === "bilibili";
  const view = state.view = { type: "search_home", src: src };
  setCrumb('<a id="sh-back">← 返回</a> <span>搜索 · ' + esc(SRC_NAME[src] || src) + "</span>");
  const backLink = $("sh-back");
  if (backLink) backLink.addEventListener("click", returnFromSearch);
  $("empty").classList.add("hidden");
  const list = $("list");
  const wrap = document.createElement("div");
  wrap.className = "search-home";

  // 1) 搜索记录
  const histSec = document.createElement("section");
  histSec.className = "sh-sec";
  const renderHist = () => {
    const all = loadSearchHistory();
    const items = all.filter((x) => !x.source || x.source === src).concat(
      all.filter((x) => x.source && x.source !== src)).slice(0, 18);
    histSec.innerHTML = "";
    const head = document.createElement("div");
    head.className = "sh-head";
    const title = document.createElement("span");
    title.textContent = "搜索记录";
    head.append(title);
    if (items.length) {
      const clr = document.createElement("button");
      clr.type = "button";
      clr.className = "sh-clear";
      clr.textContent = "清空记录";
      clr.onclick = () => { saveSearchHistory([]); renderHist(); };
      head.append(clr);
    }
    histSec.append(head);
    if (!items.length) {
      const emp = document.createElement("div");
      emp.className = "sh-empty";
      emp.textContent = "暂无搜索记录";
      histSec.append(emp);
      return;
    }
    const chips = document.createElement("div");
    chips.className = "sh-chips";
    items.forEach((it) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "sh-chip";
      const txt = document.createElement("span");
      txt.className = "sh-chip-txt";
      txt.textContent = it.kw;
      const del = document.createElement("span");
      del.className = "sh-chip-del";
      del.title = "删除";
      del.textContent = "×";
      del.onclick = (e) => {
        e.stopPropagation();
        removeSearchHistory(it.kw, it.source);
        renderHist();
      };
      chip.onclick = () => {
        $("search-input").value = it.kw;
        doSearch(1);
      };
      chip.append(txt, del);
      chips.append(chip);
    });
    histSec.append(chips);
  };
  renderHist();
  syncSearchHistory(() => { if (state.view === view) renderHist(); });
  wrap.append(histSec);

  // 2) B站「搜索发现」(猜你想搜)
  let discBody = null;
  if (showDiscover) {
    const discSec = document.createElement("section");
    discSec.className = "sh-sec";
    const discHead = document.createElement("div");
    discHead.className = "sh-head";
    const discTitle = document.createElement("span");
    discTitle.textContent = "搜索发现";
    const discRef = document.createElement("button");
    discRef.type = "button";
    discRef.className = "sh-clear";
    discRef.textContent = "↻ 换一批";
    discRef.onclick = () => { delete hotSearchCache[src]; showSearchHome(true); };
    discHead.append(discTitle, discRef);
    discBody = document.createElement("div");
    discBody.innerHTML = '<div class="sh-empty">搜索发现加载中…</div>';
    discSec.append(discHead, discBody);
    wrap.append(discSec);
  }

  // 3) 热点推荐(咪咕音乐不展示)
  let hotBody = null;
  if (showHot) {
    const hotSec = document.createElement("section");
    hotSec.className = "sh-sec";
    const hotHead = document.createElement("div");
    hotHead.className = "sh-head";
    const hotTitle = document.createElement("span");
    hotTitle.textContent = "热点推荐";
    const hotRef = document.createElement("button");
    hotRef.type = "button";
    hotRef.className = "sh-clear";
    hotRef.textContent = "↻ 刷新";
    hotRef.onclick = () => { delete hotSearchCache[src]; showSearchHome(true); };
    hotHead.append(hotTitle, hotRef);
    hotBody = document.createElement("div");
    hotBody.innerHTML = '<div class="sh-empty">热点加载中…</div>';
    hotSec.append(hotHead, hotBody);
    wrap.append(hotSec);
  }

  list.replaceChildren(wrap);
  $("content").scrollTop = 0;

  if (!showHot && !showDiscover) return;

  const paintDiscover = (items) => {
    if (!discBody || state.view !== view) return;
    if (!items || !items.length) {
      discBody.innerHTML = '<div class="sh-empty">暂无搜索发现</div>';
      return;
    }
    const chips = document.createElement("div");
    chips.className = "sh-chips";
    items.slice(0, 12).forEach((it) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "sh-chip";
      const txt = document.createElement("span");
      txt.className = "sh-chip-txt";
      txt.textContent = it.show_name || it.keyword;
      chip.onclick = () => {
        $("search-input").value = it.keyword;
        doSearch(1);
      };
      chip.append(txt);
      chips.append(chip);
    });
    discBody.replaceChildren(chips);
  };

  const paintHot = (items) => {
    if (!hotBody || state.view !== view) return;
    if (!items || !items.length) {
      hotBody.innerHTML = '<div class="sh-empty">暂无热点推荐</div>';
      return;
    }
    const grid = document.createElement("div");
    grid.className = "sh-hot-grid";
    items.slice(0, 20).forEach((it, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "sh-hot-item";
      const rank = document.createElement("span");
      rank.className = "sh-rank" + (idx < 3 ? " top" : "");
      rank.textContent = String(idx + 1);
      const text = document.createElement("span");
      text.className = "sh-hot-txt";
      text.textContent = it.show_name || it.keyword;
      btn.append(rank, text);
      if (it.tag) {
        const tag = document.createElement("span");
        tag.className = "sh-tag" + (it.tag === "新" ? " new" : "");
        tag.textContent = it.tag;
        btn.append(tag);
      }
      btn.onclick = () => {
        $("search-input").value = it.keyword;
        doSearch(1);
      };
      grid.append(btn);
    });
    hotBody.replaceChildren(grid);
  };

  const ttl = showDiscover ? 180000 : 300000;
  const cached = !forceHot && hotSearchCache[src];
  if (cached && Date.now() - cached.at < ttl) {
    if (showDiscover) paintDiscover(cached.discover || []);
    if (showHot) paintHot(cached.items || []);
    return;
  }
  try {
    const q = "/api/search/hot?source=" + encodeURIComponent(src) + (forceHot ? "&force=1" : "");
    const j = await api(q);
    const items = j.items || [];
    const discover = j.discover || [];
    if (items.length || discover.length) hotSearchCache[src] = { at: Date.now(), items, discover };
    if (showDiscover) paintDiscover(discover);
    if (showHot) paintHot(items);
  } catch (e) {
    if (showDiscover) paintDiscover([]);
    if (showHot) paintHot([]);
  }
}

function openBangumiSearch(keyword) {
  keyword = (keyword || "").trim();
  if (!keyword) return;
  const view = state.view = { type: "bangumi", kw: keyword };
  setCrumb('<a id="bg-search-back">← 返回搜索</a> <span>「' + esc(keyword) + "」的全部番剧</span>");
  const bk = $("bg-search-back");
  if (bk) bk.addEventListener("click", () => { $("search-input").value = keyword; doSearch(1); });
  renderSongs([]);
  window.MusicHubBangumi.open({
    target: $("list"), keyword, request: api,
    isCurrent: () => state.view === view,
    coverUrl: (cover) => coverSrc({ source: "bilibili", cover }),
    onPlay(episodes, index) {
      const episode = episodes[index];
      if (window.WatchRoom?.beforePlay(episode, episodes, true)) return;
      playFeed(episode, episodes, true);
      if (!lyricOpen) openLyric();
    },
  });
}

async function doSearch(page) {
  if (state.source === "douyin") { toast("抖音推荐流不支持搜索"); return; }
  page = Math.max(1, parseInt(page, 10) || 1);
  const kw = $("search-input").value.trim();
  if (!kw) { showSearchHome(); return; }
  if (page === 1) addSearchHistory(kw, state.source);
  const view = state.view = { type: "search", kw: kw, page: page };
  setCrumb('<a id="search-res-back">← 搜索页</a> <span>「' + esc(kw) + "」的搜索结果 · " + esc(SRC_NAME[state.source] || "") + "</span>");
  const srb = $("search-res-back");
  if (srb) srb.addEventListener("click", () => { $("search-input").value = ""; showSearchHome(); });
  showEmpty('<div class="loading">搜索中…</div>');
  try {
    let j = null;
    const bridge = window.pywebview && window.pywebview.api;
    if (state.source === "douyin" && page === 1 && bridge && bridge.douyin_search) {
      // 抖音搜索必须由页面脚本生成 a_bogus 签名；纯接口会返回 verify_check。
      try { j = await bridge.douyin_search(kw, SEARCH_LIMIT, 1); } catch (e) { j = null; }
      if (state.view !== view) return;
      if (!j || !(j.songs || []).length) j = null;
    }
    if (!j) {
      j = await api("/api/search?source=" + state.source +
        "&keyword=" + encodeURIComponent(kw) + "&limit=" + SEARCH_LIMIT + "&page=" + page);
      if (state.view !== view) return;  // 期间已发起新搜索或切换页面, 丢弃旧结果
    }
    if (j.error && !(j.songs || []).length && !(j.seasons || []).length && !(j.live_rooms || []).length) { showEmpty('<div class="loading">' + esc(j.error) + "</div>"); return; }
    const songs = j.songs || [];
    const seasons = (state.source === "bilibili" && page === 1) ? (j.seasons || []) : [];
    const liveRooms = ((state.source === "bilibili" && page === 1) || state.source === "douyu") ? (j.live_rooms || []) : [];
    if (!songs.length && !seasons.length && !liveRooms.length && page === 1) {
      showEmpty('<div class="empty-ic">🔍</div><p>没有找到相关结果</p>');
      return;
    }
    if (state.source === "douyu") {
      $("empty").classList.add("hidden");
      $("list").innerHTML = "";
      if (liveRooms.length && window.BiliLive) {
        const liveSec = window.BiliLive.createSearchSection(liveRooms, {
          platform: "douyu", mobile: false, max: 40, title: "斗鱼直播间",
        });
        if (liveSec) $("list").appendChild(liveSec);
      }
    } else {
      renderSongs(songs, { songs: songs });
      if (seasons.length) {
        renderSearchBangumiBlock(seasons, kw, Number(j.bangumi_pages) || 1, () => doSearch(1));
      }
      if (liveRooms.length && window.BiliLive) {
        const liveSec = window.BiliLive.createSearchSection(liveRooms, { platform: "bilibili", mobile: false });
        if (liveSec) $("list").insertBefore(liveSec, $("list").firstChild);
      }
      if (songs.length) renderSearchPager(view, j, songs.length);
    }
    $("content").scrollTop = 0;
  } catch (e) {
    if (state.view !== view) return;
    showEmpty('<div class="loading">网络错误: ' + esc(e) + "</div>");
  }
}

function renderSearchBangumiBlock(seasons, keyword, totalPages, onBack) {
  const list = $("list");
  const wrap = document.createElement("div");
  wrap.className = "search-bangumi-sec";
  const head = document.createElement("div");
  head.className = "search-sec-head";
  const label = document.createElement("span");
  label.textContent = "相关番剧";
  head.append(label);
  if (seasons.length > 6 || totalPages > 1) {
    const more = document.createElement("button");
    more.type = "button";
    more.className = "crumb-refresh";
    more.textContent = "查看全部番剧 ›";
    more.onclick = () => {
      $("search-input").value = keyword;
      openBangumiSearch(keyword);
    };
    head.append(more);
  }
  const grid = document.createElement("div");
  grid.className = "bangumi-grid";
  seasons.slice(0, 6).forEach((season) => {
    const card = biliBangumiCardEl(season, state.view, {
      backLabel: "← 返回搜索结果",
      onBack: onBack,
    });
    grid.append(card);
  });
  wrap.append(head, grid);
  if (list.children.length) {
    const vidHead = document.createElement("div");
    vidHead.className = "search-sec-head";
    vidHead.innerHTML = "<span>相关视频</span>";
    list.prepend(vidHead);
  }
  list.prepend(wrap);
}

function renderSearchPager(view, j, got) {
  const list = $("list");
  const bar = document.createElement("div");
  bar.className = "pager-bar";
  const page = j.page || view.page || 1;
  // 末页判定: has_more 由后端按 total/整页计算; 有 total 时再叠加页码上限(用实际页大小)
  const ps = j.page_size || SEARCH_LIMIT;
  const pages = j.total ? Math.max(1, Math.ceil(j.total / ps)) : null;
  const noMore = j.has_more === false || (pages && page >= pages);
  bar.innerHTML =
    '<button class="go-btn ghost" id="pg-prev"' + (page <= 1 ? " disabled" : "") + ">‹ 上一页</button>" +
    '<span class="pg-info">第 <input type="number" id="pg-input" class="pg-num" min="1"' +
    (pages ? ' max="' + pages + '"' : "") + ' value="' + page + '"> 页' +
    (pages ? " / 共 " + pages + " 页" : "") + "</span>" +
    '<button class="go-btn ghost" id="pg-next"' + (noMore ? " disabled" : "") + ">下一页 ›</button>";
  list.appendChild(bar);
  const prev = $("pg-prev"), next = $("pg-next");
  if (page > 1) prev.addEventListener("click", () => {
    if (state.view === view) doSearch(page - 1);
  });
  if (!noMore) next.addEventListener("click", () => {
    if (state.view === view) doSearch(page + 1);
  });
  // 直接在「第 X 页」处输入页号翻页: 回车或失焦生效, 钳制到 [1, 末页]
  const input = $("pg-input");
  const jump = () => {
    if (state.view !== view) return;
    let t = parseInt(input.value, 10);
    if (!t || t < 1) t = 1;
    if (pages && t > pages) t = pages;
    input.value = t;
    if (t !== page) doSearch(t);
  };
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); input.blur(); }
  });
  input.addEventListener("blur", jump);
}

// ---------------- 音源首页 ----------------
function homeImg(url) {
  if (!url) return "";
  if (url.indexOf("hdslb.com") !== -1 || url.indexOf("gtimg.cn") !== -1 ||
      url.indexOf("qpic.cn") !== -1 || url.indexOf("y.qq.com") !== -1 ||
      url.indexOf("music.126.net") !== -1 || url.indexOf("p1.music") !== -1 ||
      url.indexOf("p2.music") !== -1 || url.indexOf("byte") !== -1 ||
      url.indexOf("douyin") !== -1 || url.indexOf("ixigua") !== -1 ||
      url.indexOf("pstatp.com") !== -1 || url.indexOf("snssdk.com") !== -1) {
    return withTok("/imgproxy?url=" + encodeURIComponent(url));
  }
  return esc(url);
}
function homeSection(title, cards, kind) {
  if (!cards || !cards.length) return "";
  return '<section class="home-section"><div class="home-head"><h3>' + esc(title) +
    '</h3><button class="home-refresh" data-home-refresh="' + esc(kind) + '">↻</button></div>' +
    '<div class="home-grid">' + cards.map((c, i) =>
      '<div class="home-card" data-home-kind="' + esc(kind) + '" data-home-idx="' + i + '">' +
      '<div class="home-cover"' + (c.cover ? ' style="background-image:url(\'' + esc(homeImg(c.cover)) + '\')"' : "") + '>' +
      '<span class="home-tag">' + esc(c.tag || "") + '</span></div>' +
      '<div class="home-card-title">' + esc(c.title || "") + '</div>' +
      '<div class="home-card-sub">' + esc(c.sub || "") + '</div></div>').join("") +
    '</div></section>';
}
function renderHome(data, source) {
  const e = $("empty");
  e.classList.add("hidden");
  e.innerHTML = "";
  const host = $("list");
  host.innerHTML = "";
  const quick = data.quick || [];
  host.insertAdjacentHTML("beforeend",
    '<div class="home-quick">' + quick.map((c, i) =>
      '<div class="quick-card" data-home-kind="quick" data-home-idx="' + i + '">' +
      (c.cover ? '<div class="quick-bg" style="background-image:url(\'' + esc(homeImg(c.cover)) + '\')"></div>' : "") +
      '<div class="quick-mask"></div><div class="quick-meta">' +
      '<div class="quick-title">' + esc(c.title || "") + '</div>' +
      '<div class="quick-sub">' + esc(c.sub || "") + '</div></div></div>').join("") + '</div>');
  host.insertAdjacentHTML("beforeend", homeSection("推荐歌单", data.playlists, "playlists"));
  host.insertAdjacentHTML("beforeend", homeSection("排行榜", data.charts, "charts"));
  host.insertAdjacentHTML("beforeend", homeSection("精选活动", data.activities, "activities"));
  if (!quick.length && !(data.playlists || []).length)
    host.insertAdjacentHTML("beforeend", '<div class="empty"><p>暂无首页内容</p></div>');
  host.scrollTop = 0;
  $("home-data").dataset.source = source;
  $("home-data").value = JSON.stringify(data);
}
// ---------------- 抖音推荐流(独立播放列表 + 无限下拉) ----------------
const dyFeed = { songs: [], nextIndex: 1, loading: false, hasMore: true };
// 推荐流是"无限下拉", 长期使用会无限累积数据与 DOM 卡片; 设上限并裁掉最旧的部分。
const DY_FEED_MAX = 360;

function trimDyFeed() {
  const grid = $("dy-feed");
  if (dyFeed.songs.length > DY_FEED_MAX) {
    const drop = dyFeed.songs.length - DY_FEED_MAX;
    dyFeed.songs.splice(0, drop);
    if (grid) {
      for (let i = 0; i < drop && grid.firstChild; i++) grid.removeChild(grid.firstChild);
    }
  }
  trimFeedQueue(DY_FEED_MAX);
}

const BILI_LIST_MAX = 200;  // B站个性推荐/热门/短视频列表与播放列表最多保留 200 条

function trimFeedQueue(max) {
  const limit = max || BILI_LIST_MAX;
  while (state.feedQueue.length > limit) {
    const rmIdx = (state.feedMode && state.index === 0 && state.feedQueue.length > 1) ? 1 : 0;
    state.feedQueue.splice(rmIdx, 1);
    if (state.feedMode && state.index > rmIdx) state.index--;
  }
}

function trimBiliRecView(grid, max) {
  const limit = max || BILI_LIST_MAX;
  if (recSongs.length <= limit) return;
  const cur = curSong();
  const playingKey = cur ? songKey(cur) : "";
  while (recSongs.length > limit) {
    const rmIdx = (playingKey && songKey(recSongs[0]) === playingKey && recSongs.length > 1) ? 1 : 0;
    recSongs.splice(rmIdx, 1);
    if (grid && grid.children[rmIdx]) grid.removeChild(grid.children[rmIdx]);
  }
}

async function fetchDouyinFeed(reset) {
  if (dyFeed.loading) return [];
  if (!reset && !dyFeed.hasMore) return [];
  dyFeed.loading = true;
  try {
    const idx = reset ? 1 : dyFeed.nextIndex;
    const j = await api("/api/douyin/feed?limit=20&index=" + idx);
    if (reset) { dyFeed.songs = []; dyFeed.nextIndex = 1; dyFeed.hasMore = true; }
    const songs = j.songs || [];
    songs.forEach((s) => {
      const k = songKey(s);
      if (!dyFeed.songs.some((x) => songKey(x) === k)) dyFeed.songs.push(s);
    });
    dyFeed.nextIndex = j.next_index || (idx + 1);
    dyFeed.hasMore = songs.length > 0;
    trimDyFeed();
    return songs;
  } catch (e) {
    return [];
  } finally {
    dyFeed.loading = false;
  }
}
function dySongCard(s) {
  const card = document.createElement("div");
  card.className = "vg-card";
  const cover = coverSrc(s);
  card.innerHTML =
    '<div class="vg-cover">' +
    (cover ? '<img loading="lazy" src="' + esc(cover) + '" onerror="this.parentNode.innerHTML=\'♪\'">' : "♪") +
    (s.duration ? '<span class="vg-dur">' + fmt(s.duration) + "</span>" : "") +
    "</div>" +
    '<div class="vg-title">' + esc(s.title) + "</div>" +
    '<div class="vg-sub">' + esc(s.artist ? "@" + s.artist : "抖音") + "</div>";
  card.addEventListener("click", () => {
    if (window.WatchRoom?.beforePlay(s, dyFeed.songs, true)) return;
    playFeed(s, dyFeed.songs);
    dyPlOpen(s);
  });
  bindLongPress(card, () => openCtxMenu(s, {
    songs: dyFeed.songs,
    // 抖音走独立播放列表: 菜单里的"立即播放"不能落到主播放列表
    onPlay: (x) => {
      if (window.WatchRoom?.beforePlay(x, dyFeed.songs, true)) return;
      playFeed(x, dyFeed.songs);
      dyPlOpen(x);
    },
  }));
  return card;
}
function appendDyCards(songs) {
  const wrap = $("dy-feed");
  if (!wrap) return;
  songs.forEach((s) => wrap.appendChild(dySongCard(s)));
  // 与 B 站推荐一致: 页面最多保留 100 张卡片, 超出时移除最早的
  while (wrap.childElementCount > 100) wrap.removeChild(wrap.firstElementChild);
}
async function loadMoreDouyin(view) {
  if (dyFeed.loading || !dyFeed.hasMore) return;
  const before = dyFeed.songs.length;
  const songs = await fetchDouyinFeed(false);
  if (state.view !== view || !songs.length) return;
  appendDyCards(dyFeed.songs.slice(before));
  // 当前播放的是抖音视频时, 新拉到的推荐内容追加到视频播放列表末尾
  if (state.feedMode && !state.feedLocked) {
    const cur = curSong();
    if (cur && cur.source === "douyin") {
      dyFeed.songs.slice(before).forEach((s) => {
        if (!state.feedQueue.some((x) => songKey(x) === songKey(s))) state.feedQueue.push(s);
      });
      renderQueue();
    }
  }
  fillDouyinViewport(view);
}
async function fillDouyinViewport(view) {
  const content = $("content");
  for (let i = 0; i < 3; i++) {
    if (state.view !== view || dyFeed.loading || !dyFeed.hasMore) return;
    if (content.scrollHeight > content.clientHeight + 80) return;
    await loadMoreDouyin(view);
  }
}
async function showDouyinFeed() {
  const view = state.view = { type: "douyinfeed", source: "douyin" };
  setCrumb("抖音 · 推荐");
  showEmpty('<div class="loading">抖音推荐加载中…</div>');
  dyFeed.songs = []; dyFeed.nextIndex = 1; dyFeed.hasMore = true; dyFeed.loading = false;
  await fetchDouyinFeed(true);
  if (state.view !== view) return;
  if (!dyFeed.songs.length) { showEmpty(srcEmptyHtml()); return; }
  $("empty").classList.add("hidden");
  const list = $("list");
  list.innerHTML = "";
  const grid = document.createElement("div");
  grid.className = "video-grid";
  grid.id = "dy-feed";
  list.appendChild(grid);
  appendDyCards(dyFeed.songs);
  $("content").scrollTop = 0;
  fillDouyinViewport(view);
}
// 当前播放的抖音视频所属推荐列表有新内容时, 追加到视频播放列表末尾
async function extendDouyinForPlayback() {
  if (state.feedMode && state.feedLocked) return;
  if (state.source !== "douyin" || dyFeed.loading || !dyFeed.hasMore) return;
  const cur = curSong();
  if (!cur || cur.source !== "douyin") return;
  const view = state.view;
  const before = dyFeed.songs.length;
  const songs = await fetchDouyinFeed(false);
  if (!songs.length) return;
  if (view && view.type === "douyinfeed") appendDyCards(dyFeed.songs.slice(before));
  if (!state.feedMode) return;
  dyFeed.songs.slice(before).forEach((s) => {
    if (!state.feedQueue.some((x) => songKey(x) === songKey(s))) state.feedQueue.push(s);
  });
  trimFeedQueue(DY_FEED_MAX * 2);  // 视频播放列表同样限制上限
  renderQueue();
}

// ---------------- 抖音专用视频播放器 ----------------
// 画面用静音 <video> 跟随音频时间轴: 声音仍由主播放器输出, 播放/暂停/切歌/歌词与全局状态保持一致。
const dyPl = { open: false, song: null, timer: null, seek: { on: false } };
// 点赞/收藏只记在本机, 点击立即生效, 不做任何远端同步
const dyActs = { liked: {}, collected: {} };
try {
  const saved = JSON.parse(localStorage.getItem("mh_dy_acts") || "{}");
  if (saved && typeof saved === "object") {
    dyActs.liked = saved.liked || {};
    dyActs.collected = saved.collected || {};
  }
} catch (e) {}
function dyActsSave() {
  try { localStorage.setItem("mh_dy_acts", JSON.stringify(dyActs)); } catch (e) {}
}
// 评论点赞: 官方接口需要签名, 这里做本地点赞状态(只影响本机显示)
const dyCmtLikes = {};
try {
  const savedLikes = JSON.parse(localStorage.getItem("mh_dy_cmt_likes") || "{}");
  if (savedLikes && typeof savedLikes === "object") Object.assign(dyCmtLikes, savedLikes);
} catch (e) {}
function dyCmtLikesSave() {
  try { localStorage.setItem("mh_dy_cmt_likes", JSON.stringify(dyCmtLikes)); } catch (e) {}
}
let dySwipeMoved = false;
const dyCmt = { song: "", cursor: 0, hasMore: false, total: 0, loading: false, ids: {} };
const dyDrag = { id: null, x0: 0, y0: 0, mode: null, start: 0, dur: 0, ratio: 0 };
function dySuppressClick() {
  dySwipeMoved = true;
  setTimeout(() => { dySwipeMoved = false; }, 350);
}
function dyVideoUrl(s) {
  const sharedUrl = window.WatchRoom && WatchRoom.mediaUrl(s, "video");
  if (sharedUrl) return sharedUrl;
  return withTok("/proxy?source=douyin&id=" + encodeURIComponent(s.id) +
    "&kind=video&extra=" + encodeURIComponent(JSON.stringify(s.extra || {})));
}
function dyPlLoad(s) {
  if (!s || s.source !== "douyin") return;
  const prev = dyPl.song;
  const changed = !prev || songKey(prev) !== songKey(s);
  dyPl.song = s;
  const v = $("dy-video");
  const key = songKey(s);
  const nextUrl = dyVideoUrl(s);
  if (v.dataset.key !== key || v.getAttribute("src") !== nextUrl) {
    // 先释放旧视频并前置回收, 再赋新 src, 避免新视频刚起播就被清空预缓冲
    try { v.pause(); } catch (e) {}
    reclaimOnMedia();
    v.dataset.key = key;
    v.src = nextUrl;
    if (window.WatchRoom && WatchRoom.active && WatchRoom.updateVideoVisibility) {
      WatchRoom.updateVideoVisibility(v, true);
    }
  }
  if (!window.WatchRoom || !WatchRoom.active) v.play().catch(() => {});
  const st = s.stats || {};
  const created = st.create_time ? new Date(st.create_time * 1000) : null;
  $("dy-author").textContent = (s.artist ? "@" + s.artist : "@抖音用户") +
    (created ? " · " + (created.getMonth() + 1) + "月" + created.getDate() + "日" : "");
  $("dy-desc").textContent = s.title || "";
  const av = st.author_avatar || "";
  $("dy-avatar").classList.toggle("hidden", !av);
  if (av) $("dy-avatar-img").src = withTok("/imgproxy?url=" + encodeURIComponent(av));
  $("dy-like").classList.toggle("on", !!dyActs.liked[String(s.id)]);
  $("dy-collect").classList.toggle("on", !!dyActs.collected[String(s.id)]);
  if (dyActs.collected[String(s.id)]) dySaveLocalFavorite(s, true);
  $("dy-like-n").textContent = fmtCount((st.digg || 0) + (dyActs.liked[String(s.id)] ? 1 : 0));
  $("dy-cmt-n").textContent = fmtCount(st.comment || 0);
  $("dy-collect-n").textContent = fmtCount((st.collect || 0) + (dyActs.collected[String(s.id)] ? 1 : 0));
  $("dy-share-n").textContent = fmtCount(st.share || 0);
  if (changed) dyCmtReset();
  dyPlPaint();
}
function dyCelebrate(kind, on, btn) {
  const pop = $("dy-pop");
  if (pop) {
    const phrases = kind === "like"
      ? (on ? ["喜欢！已为你点亮", "这份快乐收藏啦", "心动 +1"] : ["已收回喜欢"])
      : (on ? ["收藏成功，慢慢回味", "好内容，替你留住啦", "已加入你的宝藏"] : ["已移出收藏"]);
    pop.textContent = phrases[Math.floor(Math.random() * phrases.length)];
    pop.classList.remove("hidden");
    pop.style.animation = "none";
    void pop.offsetWidth;
    pop.style.animation = "";
  }
  if (btn && on) {
    btn.classList.remove("pop");
    void btn.offsetWidth;
    btn.classList.add("pop");
    const r = btn.getBoundingClientRect();
    const host = $("dy-player");
    const hr = host.getBoundingClientRect();
    for (let i = 0; i < 8; i++) {
      const sp = document.createElement("span");
      sp.className = "dy-spark";
      const a = Math.PI * 2 * i / 8;
      sp.style.setProperty("--dx", Math.cos(a) * 50 + "px");
      sp.style.setProperty("--dy", Math.sin(a) * 50 + "px");
      sp.style.left = (r.left - hr.left + r.width / 2) + "px";
      sp.style.top = (r.top - hr.top + r.height / 2) + "px";
      host.appendChild(sp);
      setTimeout(() => sp.remove(), 760);
    }
  }
}
function dyPlPaint() {
  const v = $("dy-video");
  const c = roomClock();
  const d = (c && c.duration) || v.duration || audio.duration || (dyPl.song && dyPl.song.duration) || 0;
  const t = c ? Math.min(c.pos, d || c.pos) : (v.currentTime || 0);
  $("dy-fill").style.width = (d ? t / d * 100 : 0) + "%";
  $("dy-time").textContent = fmt(t) + " / " + fmt(d);
  const playing = c ? (c.playing && !c.buffered) : !audio.paused;
  $("dy-player").classList.toggle("paused", !playing);
}
function dyPlTick() {
  if (!dyPl.open) return;
  if (window.WatchRoom && WatchRoom.active) {
    if (!dyPl.seek.on) dyPlPaint();
    return;
  }
  const v = $("dy-video");
  const c = roomClock();
  const playing = c ? (c.playing && !c.buffered) : !audio.paused;
  if (playing) { if (v.paused) v.play().catch(() => {}); }
  else if (!v.paused) v.pause();
  const target = c ? c.pos : audio.currentTime;
  if (v.duration && target > 0 && Math.abs(v.currentTime - target) > 0.8) {
    try { v.currentTime = Math.min(target, Math.max(v.duration - 0.1, 0)); } catch (e) {}
  }
  if (!dyPl.seek.on) dyPlPaint();
}
function dyPlOpen(s) {
  if (!s || s.source !== "douyin") return;
  if (!dyPl.open) reclaimOnMedia();
  if (lyricOpen) closeLyric();
  dyPl.open = true;
  syncNativeVideoActive();
  $("dy-player").classList.remove("hidden");
  dyPlLoad(s);
  if (dyPl.timer) clearInterval(dyPl.timer);
  dyPl.timer = setInterval(dyPlTick, 400);
  dyPlTick();
}
function dyPlClose() {
  if (!dyPl.open) return;
  dyPl.open = false;
  syncNativeVideoActive();
  if (dyPl.timer) { clearInterval(dyPl.timer); dyPl.timer = null; }
  $("dy-player").classList.add("hidden");
  const v = $("dy-video");
  if (window.WatchRoom && WatchRoom.active && WatchRoom.updateVideoVisibility) {
    WatchRoom.updateVideoVisibility(v, false);
  }
  try { v.pause(); v.removeAttribute("src"); v.load(); } catch (e) {}
  v.dataset.key = "";
  dyPl.song = null;
  dyCmtReset();
}
function dyPlToggle() {
  if (window.WatchRoom && WatchRoom.active) { WatchRoom.toggle(); return; }
  if (roomActive()) return;
  if (audio.paused) audio.play().catch(() => {}); else audio.pause();
  dyPlPaint();
}
// ---- 点赞 / 收藏 / 分享 ----
function dyBaseCount(kind) {
  const st = (dyPl.song && dyPl.song.stats) || {};
  return Number(kind === "like" ? (st.digg || 0) : (st.collect || 0)) || 0;
}
function dySaveLocalFavorite(s, on) {
  localPl(on ? "add" : "remove", { id: "dy_favorites", song: s }).catch(() => {});
}
function dyActDo(kind) {
  const s = dyPl.song;
  if (!s) return;
  const map = kind === "like" ? dyActs.liked : dyActs.collected;
  const btn = kind === "like" ? $("dy-like") : $("dy-collect");
  const num = kind === "like" ? $("dy-like-n") : $("dy-collect-n");
  const key = String(s.id);
  const on = !map[key];
  const base = dyBaseCount(kind);
  if (on) map[key] = true; else delete map[key];
  dyActsSave();
  btn.classList.toggle("on", on);
  num.textContent = fmtCount(Math.max(0, base + (on ? 1 : 0)));
  dyCelebrate(kind, on, btn);
  if (kind === "collect") dySaveLocalFavorite(s, on);
}
function dyShareCopy(url) {
  const done = () => toast("分享链接已复制");
  const legacy = () => {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(url).then(done).catch(legacyExec);
      return;
    }
    legacyExec();
  };
  const legacyExec = () => {
    const ta = document.createElement("textarea");
    ta.value = url;
    ta.style.cssText = "position:fixed;left:-9999px;top:0;opacity:0";
    document.body.appendChild(ta);
    ta.select();
    try { if (document.execCommand("copy")) done(); else toast(url); }
    catch (e) { toast(url); }
    ta.remove();
  };
  // 桌面端优先走 Win32 剪贴板, WebView2 里 navigator.clipboard 经常不可用
  const bridge = window.pywebview && window.pywebview.api;
  if (bridge && bridge.copy_text) {
    bridge.copy_text(url).then((j) => { if (j && j.ok) done(); else legacy(); })
      .catch(legacy);
    return;
  }
  legacy();
}
function dyShareDirect() {
  const s = dyPl.song;
  if (!s) return;
  dyShareCopy((s.extra && s.extra.share_url) || ("https://www.douyin.com/video/" + s.id));
}
// ---- 评论区(触底分页) ----
function dyCmtReset() {
  dyCmt.song = "";
  dyCmt.cursor = 0;
  dyCmt.hasMore = false;
  dyCmt.total = 0;
  dyCmt.loading = false;
  dyCmt.ids = {};
  $("dy-cmt-panel").classList.add("hidden");
  $("dy-player").classList.remove("cmt-open");
  $("dy-cmt-list").innerHTML = "";
  $("dy-cmt-title").textContent = "评论";
  const st = (dyPl.song && dyPl.song.stats) || {};
  $("dy-cmt-n").textContent = fmtCount(st.comment || 0);
}
function dyCmtClose() {
  $("dy-cmt-panel").classList.add("hidden");
  $("dy-player").classList.remove("cmt-open");
}
function dyCmtToggle() {
  const panel = $("dy-cmt-panel");
  if (!panel.classList.contains("hidden")) { dyCmtClose(); return; }
  const s = dyPl.song;
  if (!s) return;
  panel.classList.remove("hidden");
  $("dy-player").classList.add("cmt-open");
  if (dyCmt.song === String(s.id)) return;
  dyCmtLoad(s, false);
}
function dyCmtFoot(text) {
  const list = $("dy-cmt-list");
  let foot = list.querySelector(".dy-cmt-foot");
  if (!foot) {
    foot = document.createElement("div");
    foot.className = "dy-cmt-foot";
  }
  foot.textContent = text;
  list.appendChild(foot);
}
function dyCmtItemHtml(c) {
  const cid = String(c.cid || "");
  const liked = !!dyCmtLikes[cid];
  const base = Number(c.like) || 0;
  const meta = [cmtTime(c.time), c.ip || "", c.reply ? "回复 " + fmtCount(c.reply) : ""]
    .filter(Boolean).join(" · ");
  return '<div class="dy-cmt-item">' +
    (c.avatar
      ? '<img class="dy-cmt-face" loading="lazy" src="' +
        esc(withTok("/imgproxy?url=" + encodeURIComponent(c.avatar))) +
        '" onerror="this.className=\'dy-cmt-face ph\'">'
      : '<div class="dy-cmt-face ph">♪</div>') +
    '<div class="dy-cmt-main">' +
      '<div class="dy-cmt-name">' + esc(c.user || "抖音用户") + "</div>" +
      '<div class="dy-cmt-text">' + esc(c.text || "") + "</div>" +
      '<div class="dy-cmt-meta"><span class="dy-cmt-sub">' + esc(meta) + "</span>" +
        '<button class="dy-cmt-like' + (liked ? " on" : "") + '" data-cid="' + esc(cid) +
          '" data-n="' + base + '">' +
          '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M12 21s-7.5-4.7-9.7-9A5.6 5.6 0 0 1 12 5.6 5.6 5.6 0 0 1 21.7 12C19.5 16.3 12 21 12 21z"/></svg>' +
          "<b>" + fmtCount(base + (liked ? 1 : 0)) + "</b>" +
        "</button>" +
      "</div>" +
    "</div></div>";
}
async function dyCmtLoad(s, more) {
  if (dyCmt.loading) return;
  if (more && (!dyCmt.hasMore || dyCmt.song !== String(s.id))) return;
  dyCmt.loading = true;
  const listEl = $("dy-cmt-list");
  if (!more) {
    dyCmt.song = String(s.id);
    dyCmt.cursor = 0;
    dyCmt.hasMore = false;
    dyCmt.total = 0;
    dyCmt.ids = {};
    listEl.innerHTML = '<div class="dy-cmt-loading">加载中…</div>';
  } else {
    dyCmtFoot("加载中…");
  }
  try {
    const j = await api(window.WatchRoom && WatchRoom.isMember() ? WatchRoom.metadata("comments", s) + "&cursor=" + dyCmt.cursor + "&count=20" : "/api/douyin/comments?id=" + encodeURIComponent(s.id) +
      "&cursor=" + dyCmt.cursor + "&count=20");
    if (dyPl.song !== s || dyCmt.song !== String(s.id)) return;
    const list = (j && j.comments) || [];
    dyCmt.total = Number(j && j.total) || dyCmt.total;
    dyCmt.cursor = Number(j && j.cursor) || (dyCmt.cursor + list.length);
    dyCmt.hasMore = !!(j && j.has_more);
    if (!more) listEl.innerHTML = "";
    const add = [];
    list.forEach((c) => {
      const cid = String(c.cid || "");
      if (!cid || dyCmt.ids[cid]) return;
      dyCmt.ids[cid] = true;
      add.push(c);
    });
    if (add.length) listEl.insertAdjacentHTML("beforeend", add.map(dyCmtItemHtml).join(""));
    if (!more && !add.length) {
      dyCmtFoot((j && j.error) || "暂无评论");
      return;
    }
    const st = s.stats || {};
    $("dy-cmt-title").textContent = "评论 " + fmtCount(dyCmt.total || st.comment || 0);
    $("dy-cmt-n").textContent = fmtCount(st.comment || dyCmt.total || 0);
    dyCmtFoot(dyCmt.hasMore ? "上滑加载更多" : "没有更多评论了");
  } catch (e) {
    if (dyPl.song !== s) return;
    if (more) dyCmtFoot("加载失败，上滑重试");
    else listEl.innerHTML = '<div class="dy-cmt-loading">' +
      esc(String((e && e.message) || e || "评论加载失败")) + "</div>";
  } finally {
    dyCmt.loading = false;
  }
}
// 评论列表触底继续加载(无滚动条或在底部继续滚轮/上滑同样触发)
bindBottomLoadMore($("dy-cmt-list"), () => {
  if (!dyPl.open || dyCmt.loading || !dyCmt.hasMore) return;
  const s = dyPl.song;
  if (s) dyCmtLoad(s, true);
}, { threshold: 120 });
// 评论点赞(本地状态)
$("dy-cmt-list").addEventListener("click", (e) => {
  const btn = e.target.closest(".dy-cmt-like");
  if (!btn) return;
  const cid = btn.dataset.cid || "";
  if (!cid) return;
  const on = !dyCmtLikes[cid];
  if (on) dyCmtLikes[cid] = true; else delete dyCmtLikes[cid];
  dyCmtLikesSave();
  btn.classList.toggle("on", on);
  const base = Number(btn.dataset.n || 0);
  const num = btn.querySelector("b");
  if (num) num.textContent = fmtCount(base + (on ? 1 : 0));
});
$("dy-like").addEventListener("click", () => dyActDo("like"));
$("dy-collect").addEventListener("click", () => dyActDo("collect"));
$("dy-share").addEventListener("click", dyShareDirect);
$("dy-cmt").addEventListener("click", dyCmtToggle);
$("dy-cmt-close").addEventListener("click", dyCmtClose);
$("dy-close").addEventListener("click", dyPlClose);
$("dy-video").addEventListener("click", () => {
  if (dySwipeMoved) { dySwipeMoved = false; return; }
  dyPlToggle();
});
$("dy-bigplay").addEventListener("click", () => { audio.play().catch(() => {}); dyPlPaint(); });
// 进度条: 拖动时只画 UI, 松手后统一 seek 音频与视频
function dyBarRatio(e) {
  const r = $("dy-bar").getBoundingClientRect();
  return Math.min(Math.max((e.clientX - r.left) / (r.width || 1), 0), 1);
}
$("dy-bar").addEventListener("pointerdown", (e) => {
  dyPl.seek.on = true;
  $("dy-bar").setPointerCapture(e.pointerId);
  $("dy-fill").style.width = dyBarRatio(e) * 100 + "%";
});
$("dy-bar").addEventListener("pointermove", (e) => {
  if (!dyPl.seek.on) return;
  $("dy-fill").style.width = dyBarRatio(e) * 100 + "%";
});
function dySeekEnd(e) {
  if (!dyPl.seek.on) return;
  dyPl.seek.on = false;
  const v = $("dy-video");
  const c = roomClock();
  const d = (c && c.duration) || v.duration || audio.duration || (dyPl.song && dyPl.song.duration) || 0;
  if (!d) return;
  const t = Math.min(Math.max(dyBarRatio(e) * d, 1), Math.max(d - 1, 0));
  roomIntent("seek", { time: t }, () => { audio.currentTime = t; });
  if (v.duration && !(window.WatchRoom && WatchRoom.active)) {
    try { v.currentTime = Math.min(t, Math.max(v.duration - 0.1, 0)); } catch (err) {}
  }
  dyPlPaint();
}
$("dy-bar").addEventListener("pointerup", dySeekEnd);
$("dy-bar").addEventListener("pointercancel", dySeekEnd);
// 画面手势: 左右拖动快进快退, 上下滑动切换视频, 长按 3.0× 快进
function stopDyHold3x() {
  if (dyDrag.holdTimer) { clearTimeout(dyDrag.holdTimer); dyDrag.holdTimer = null; }
  if (dyDrag.hold3x) {
    const { prev, roomManaged } = dyDrag.hold3x;
    dyDrag.hold3x = null;
    if (roomManaged && window.WatchRoom?.active) {
      window.WatchRoom.holdSpeed(false);
    } else {
      const rate = prev || settings.rate || 1;
      audio.playbackRate = rate;
      const v = $("dy-video");
      if (v) v.playbackRate = rate;
    }
  }
}
$("dy-video").addEventListener("pointerdown", (e) => {
  if (e.pointerType === "mouse" && e.button !== 0) return;
  const v = $("dy-video");
  const c = roomClock();
  stopDyHold3x();
  dyDrag.id = e.pointerId;
  dyDrag.x0 = e.clientX;
  dyDrag.y0 = e.clientY;
  dyDrag.mode = null;
  dyDrag.ratio = 0;
  dyDrag.start = c ? c.pos : (v.currentTime || 0);
  dyDrag.dur = (c && c.duration) || v.duration || audio.duration || 0;
  try { v.setPointerCapture(e.pointerId); } catch (err) {}
  const pid = e.pointerId;
  dyDrag.holdTimer = setTimeout(() => {
    dyDrag.holdTimer = null;
    if (dyDrag.id !== pid || dyDrag.mode) return;
    const clockRate = window.WatchRoom?.active ? window.WatchRoom.clock()?.rate : 0;
    const prev = clockRate || settings.rate || audio.playbackRate || 1;
    if (window.WatchRoom?.active) {
      if (!window.WatchRoom.holdSpeed(true, prev)) return;
      dyDrag.mode = "hold3x";
      dyDrag.hold3x = { prev, roomManaged: true };
      toast("3.0× 倍速快进中");
      return;
    }
    dyDrag.mode = "hold3x";
    dyDrag.hold3x = { prev, roomManaged: false };
    audio.playbackRate = 3;
    v.playbackRate = 3;
    if (audio.paused) { audio.play().catch(() => {}); v.play().catch(() => {}); }
    toast("3.0× 倍速快进中");
  }, 350);
});
$("dy-video").addEventListener("pointermove", (e) => {
  if (dyDrag.id !== e.pointerId) return;
  if (dyDrag.mode === "hold3x") return;
  const dx = e.clientX - dyDrag.x0, dy = e.clientY - dyDrag.y0;
  if (!dyDrag.mode) {
    if (Math.abs(dx) < 12 && Math.abs(dy) < 12) return;
    if (dyDrag.holdTimer) { clearTimeout(dyDrag.holdTimer); dyDrag.holdTimer = null; }
    dyDrag.mode = Math.abs(dx) > Math.abs(dy) ? "seek" : "switch";
  }
  if (dyDrag.mode === "seek" && dyDrag.dur) {
    const w = $("dy-video").clientWidth || innerWidth;
    dyDrag.ratio = Math.min(Math.max(dyDrag.start / dyDrag.dur + dx * 0.7 / w, 0), 1);
    const t = dyDrag.ratio * dyDrag.dur;
    $("dy-fill").style.width = dyDrag.ratio * 100 + "%";
    $("dy-time").textContent = fmt(t) + " / " + fmt(dyDrag.dur);
  }
});
function dyDragEnd(e) {
  if (dyDrag.id !== e.pointerId) return;
  const mode = dyDrag.mode, ratio = dyDrag.ratio, dur = dyDrag.dur;
  const dy = e.clientY - dyDrag.y0;
  dyDrag.id = null;
  dyDrag.mode = null;
  stopDyHold3x();
  if (mode === "hold3x") { dySuppressClick(); return; }
  if (e.type === "pointercancel") return;
  if (mode === "seek" && dur) {
    dySuppressClick();
    const t = Math.min(Math.max(ratio * dur, 1), Math.max(dur - 1, 0));
    roomIntent("seek", { time: t }, () => { audio.currentTime = t; });
    const v = $("dy-video");
    if (v.duration && !(window.WatchRoom && WatchRoom.active)) {
      try { v.currentTime = Math.min(t, Math.max(v.duration - 0.1, 0)); } catch (err) {}
    }
    dyPlPaint();
  } else if (mode === "switch") {
    dySuppressClick();
    if (Math.abs(dy) > 60) { if (dy > 0) prev(); else next(); }
  }
}
$("dy-video").addEventListener("pointerup", dyDragEnd);
$("dy-video").addEventListener("pointercancel", dyDragEnd);
$("dy-video").addEventListener("lostpointercapture", dyDragEnd);
document.addEventListener("keydown", (e) => {
  if (!dyPl.open) return;
  if (e.target && e.target.closest && e.target.closest("input,textarea,select")) return;
  if (e.key === "Escape") { dyPlClose(); return; }
  if (e.key === "ArrowUp") { e.preventDefault(); prev(); }
  else if (e.key === "ArrowDown") { e.preventDefault(); next(); }
  else if (e.key === " ") { e.preventDefault(); dyPlToggle(); }
});

async function showMusicHome(source, nocache) {
  const view = state.view = { type: "home", source: source };
  setCrumb((SRC_NAME[source] || source) + " · 推荐");
  showEmpty('<div class="loading">首页加载中…</div>');
  try {
    const j = await api("/api/home?source=" + encodeURIComponent(source) + "&limit=30" + (nocache ? "&nocache=1" : ""));
    if (state.view !== view) return;
    if (j.error) { showEmpty('<div class="loading">' + esc(j.error) + "</div>"); return; }
    if (source === "douyin") {
      let songs = (j.songs || []).slice(0, 30);
      if (songs.length) {
        renderSongs(songs, { songs: songs });
        $("list").insertAdjacentHTML("afterbegin",
          '<div class="home-head"><h3>抖音推荐流</h3>' +
          '<button class="home-refresh" id="douyin-feed-refresh">↻</button></div>');
        const refresh = $("douyin-feed-refresh");
        if (refresh) refresh.addEventListener("click", (e) => {
          e.stopPropagation();
          showMusicHome(source);
        });
        return;
      }
      const r = await api("/api/recommend?source=douyin&limit=30&mode=feed");
      if (state.view !== view) return;
      renderHome(j, source);
      $("list").insertAdjacentHTML("beforeend",
        '<section class="home-section"><div class="home-head"><h3>抖音推荐流</h3></div>' +
        '<p class="set-hint">' + esc(r.error || "暂无推荐内容，可粘贴抖音分享链接播放") + "</p>" +
        "</section>");
      return;
    }
    renderHome(j, source);
  } catch (e) {
    if (state.view !== view) return;
    showEmpty('<div class="loading">首页加载失败: ' + esc(e) + "</div>");
  }
}
async function openHomeRecommend(source, mode, title) {
  const v = state.view = { type: "recommend", source: source };
  setCrumb((SRC_NAME[source] || source) + " · " + esc(title));
  showEmpty('<div class="loading">加载中…</div>');
  const j = await api("/api/recommend?source=" + encodeURIComponent(source) +
                      "&limit=50&mode=" + encodeURIComponent(mode || ""));
  if (state.view !== v) return;
  if (j.error && !(j.songs || []).length) { showEmpty('<div class="loading">' + esc(j.error) + "</div>"); return; }
  renderSongs(j.songs || [], { songs: j.songs || [] });
}
async function openHomeCard(kind, idx, source) {
  let data;
  try { data = JSON.parse($("home-data").value || "{}"); } catch (e) { return; }
  const c = (data[kind] || [])[idx];
  if (!c) return;
  if (c.action === "playlist" && c.ref && (source !== "qq" || !c.topid) && source !== "douyin") {
    openPlaylist(source, c.ref, c.title || "歌单");
    return;
  }
  if (c.action === "playlist" && c.ref && source === "douyin") {
    state.source = "douyin";
    if (c.keyword) { $("search-input").value = c.keyword; doSearch(1); }
    else openHomeRecommend(source, c.mode || "hot", c.title || "推荐");
    return;
  }
  if (c.action === "playlist" && c.ref && source === "qq" && c.topid) {
    const v = state.view = { type: "recommend", source: source };
    setCrumb((SRC_NAME[source] || source) + " · " + esc(c.title || "排行榜"));
    showEmpty('<div class="loading">加载中…</div>');
    const j = await api("/api/recommend?source=qq&limit=50&topid=" + encodeURIComponent(c.topid));
    if (state.view !== v) return;
    renderSongs(j.songs || [], { songs: j.songs || [] });
    return;
  }
  if (c.action === "toplist" && c.topid) {
    const tid = c.topid;
    const v = state.view = { type: "recommend", source: source };
    setCrumb((SRC_NAME[source] || source) + " · " + esc(c.title || "排行榜"));
    showEmpty('<div class="loading">加载中…</div>');
    const u = source === "netease"
      ? "/api/recommend?source=netease&limit=50&mode=toplist&topid=" + encodeURIComponent(tid)
      : "/api/recommend?source=" + encodeURIComponent(source) + "&limit=50&topid=" + encodeURIComponent(tid);
    const j = await api(u);
    if (state.view !== v) return;
    renderSongs(j.songs || [], { songs: j.songs || [] });
    return;
  }
  if (c.action === "album" && (c.albumid || c.ref)) {
    const aid = c.albumid || c.ref;
    const v = state.view = { type: "recommend", source: source };
    setCrumb((SRC_NAME[source] || source) + " · " + esc(c.title || "精选活动"));
    showEmpty('<div class="loading">加载中…</div>');
    const j = await api("/api/recommend?source=qq&limit=50&albumid=" + encodeURIComponent(aid));
    if (state.view !== v) return;
    renderSongs(j.songs || [], { songs: j.songs || [] });
    return;
  }
  if (c.action === "songs") {
    const v = state.view = { type: "recommend", source: source };
    setCrumb((SRC_NAME[source] || source) + " · " + esc(c.title || "推荐"));
    showEmpty('<div class="loading">加载中…</div>');
    const j = await api("/api/recommend?source=" + encodeURIComponent(source) +
                        "&limit=50&mode=" + encodeURIComponent(c.mode || ""));
    if (state.view !== v) return;
    renderSongs(j.songs || [], { songs: j.songs || [] });
    return;
  }
  if (c.action === "search" && c.keyword) {
    $("search-input").value = c.keyword;
    doSearch(1);
  }
}
function bindHome() {
  $("list").addEventListener("click", (e) => {
    const refresh = e.target.closest("[data-home-refresh]");
    if (refresh) {
      e.stopPropagation();
      const source = $("home-data").dataset.source || state.source;
      if (source === "douyin") showDouyinFeed();
      else if (source === "netease" || source === "qq" || source === "migu") showMusicHome(source, true);
      return;
    }
    const card = e.target.closest("[data-home-kind]");
    if (!card) return;
    const src = $("home-data").dataset.source || state.source;
    openHomeCard(card.dataset.homeKind, Number(card.dataset.homeIdx), src);
  });
}
bindHome();
async function cloudPl(action, payload) {
  const r = await fetch("/api/cloudplaylist/" + action, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload || {}),
  });
  return r.json();
}

async function openPlaylist(source, ref, name, plMeta, autoplay) {
  const canEditCloud = !!(plMeta && plMeta.editable && (source === "netease" || source === "qq"));
  const cloudPlaylist = canEditCloud ? {
    source: source,
    id: plMeta.id != null ? plMeta.id : ref,
    dirid: plMeta.dirid,
    name: name,
    meta: plMeta,
  } : null;
  const view = state.view = { type: "playlist", source: source, ref: ref, name: name, plMeta: plMeta || null };
  setCrumb('<a id="crumb-back">‹ 返回</a> ' + esc(name));
  const back = $("crumb-back");
  if (back) back.addEventListener("click", () => openSourceLists(source));
  showEmpty('<div class="loading">加载中…</div>');
  const j = await api("/api/playlist?source=" + source + "&ref=" + encodeURIComponent(ref));
  if (state.view !== view) return;
  if (j.error) { showEmpty('<div class="loading">' + esc(j.error) + "</div>"); return; }
  const songs = j.songs || [];
  if (!songs.length) {
    showEmpty('<div class="loading">该歌单暂无歌曲' + (canEditCloud ? "，可在歌曲上右键/长按“收藏到歌单”添加" : "") + "</div>");
    return;
  }
  renderSongs(songs, { songs: songs, playlist: true, cloudPlaylist: cloudPlaylist });
  const bar = document.createElement("div");
  bar.style.cssText = "padding:8px 12px;";
  bar.innerHTML = '<button class="go-btn" id="add-all" style="height:40px">全部加入播放列表</button>';
  $("list").prepend(bar);
  $("add-all").addEventListener("click", () => {
    let n = 0;
    songs.forEach((s) => { if (!inQueue(s)) { state.queue.push(s); n++; } });
    if (n) { renderQueue(); saveQueue(); toast("已加入 " + n + " 首"); }
    else toast("歌曲均已在播放列表中");
  });
  if (autoplay && songs.length) playNow(songs[0], songs);
}

function cloudListMenu(source, p) {
  const menu = ensureCtxMount();
  menu.innerHTML = "";
  const items = [
    { t: "▶ 播放全部", fn: () => openPlaylist(source, p.id, p.name, p, true) },
  ];
  if (p.editable && !p.isLike) {
    items.push({
      t: "✎ 重命名歌单",
      fn: () => askName("重命名云歌单", p.name || "", async (nn) => {
        const res = await cloudPl("rename", { source, id: p.id, dirid: p.dirid, name: nn });
        if (res.error) { toast(res.error); return; }
        toast("已重命名为「" + nn + "」");
        openSourceLists(source);
      }),
    });
    items.push({
      t: "✕ 删除云歌单",
      danger: true,
      fn: async () => {
        if (!await showConfirm("删除" + (SRC_NAME[source] || "") + "歌单「" + p.name + "」？此操作将同步删除云端歌单。")) return;
        const res = await cloudPl("delete", { source, id: p.id, dirid: p.dirid, subscribed: false });
        if (res.error) { toast(res.error); return; }
        toast("已删除歌单");
        openSourceLists(source);
      },
    });
  } else if (source === "netease" && p.subscribed) {
    items.push({
      t: "✕ 取消收藏歌单",
      danger: true,
      fn: async () => {
        if (!await showConfirm("取消收藏网易云歌单「" + p.name + "」？")) return;
        const res = await cloudPl("delete", { source, id: p.id, subscribed: true });
        if (res.error) { toast(res.error); return; }
        toast("已取消收藏");
        openSourceLists(source);
      },
    });
  }
  items.forEach((it) => {
    const d = document.createElement("div");
    d.className = "ctx-item" + (it.danger ? " danger" : "");
    d.textContent = it.t;
    d.addEventListener("click", () => { hideCtx(); it.fn(); });
    menu.appendChild(d);
  });
  menu.classList.remove("hidden");
  const r = lastTouchPos;
  menu.style.left = Math.min(r.x, innerWidth - 190) + "px";
  menu.style.top = Math.max(10, Math.min(r.y, innerHeight - menu.offsetHeight - 10)) + "px";
}

async function removeCloudSong(cp, s) {
  if (!cp || !s) return;
  if (!await showConfirm("从" + (SRC_NAME[cp.source] || "") + "歌单「" + (cp.name || "") + "」移除《" + s.title + "》？")) return;
  const res = await cloudPl("remove", { source: cp.source, id: cp.id, dirid: cp.dirid, song: s });
  if (res.error) { toast(res.error); return; }
  toast("已从云歌单移除");
  openPlaylist(cp.source, cp.id, cp.name, cp.meta);
}

async function openSourceLists(source) {
  const view = state.view = { type: "mylists", source: source };
  setCrumb(SRC_NAME[source] + " · 我的歌单");
  showEmpty('<div class="loading">加载中…</div>');
  const j = await api("/api/mylists?source=" + source);
  if (state.view !== view) return;
  if (j.error) { showEmpty('<div class="empty-ic src-logo-lg">' + (SRC_LOGO[source] || "📂") + "</div><p>" + esc(j.error) + "</p>"); return; }
  const pls = j.playlists || [];
  const canManage = source === "netease" || source === "qq";
  if (!pls.length && !canManage) {
    showEmpty('<div class="empty-ic src-logo-lg">' + (SRC_LOGO[source] || "📂") + "</div><p>暂无歌单（请先登录该音源）</p>");
    return;
  }
  renderPlaylistCards(
    pls,
    (p) => openPlaylist(source, p.id, p.name, p),
    source,
    canManage ? (p) => cloudListMenu(source, p) : null
  );
  if (canManage) {
    const bar = document.createElement("div");
    bar.style.cssText = "padding:8px 12px;display:flex;align-items:center;gap:10px;";
    bar.innerHTML = '<button class="go-btn" id="new-cloud-pl" style="height:38px">＋ 新建' + esc(SRC_NAME[source] || "") + '歌单</button>' +
      '<span class="s-artist" style="font-size:12px">右键或长按歌单可重命名 / 删除</span>';
    $("list").prepend(bar);
    $("new-cloud-pl").addEventListener("click", () => {
      askName("新建" + (SRC_NAME[source] || "") + "歌单", "", async (name) => {
        const res = await cloudPl("create", { source, name });
        if (res.error) { toast(res.error); return; }
        toast("已创建云歌单「" + name + "」");
        openSourceLists(source);
      });
    });
    if (!pls.length) {
      const hint = document.createElement("div");
      hint.className = "s-artist";
      hint.style.cssText = "padding:20px;text-align:center;color:var(--fg-dim)";
      hint.textContent = "暂无云歌单，可点上方按钮新建";
      $("list").appendChild(hint);
    }
  }
}

// 网易云 / QQ 音乐推荐页: 使用与搜索结果一致的歌曲列表, 点击即可播放或加入播放列表
async function showMusicRecommend(source) {
  const view = state.view = { type: "recommend", source: source };
  setCrumb((SRC_NAME[source] || source) + " · 推荐");
  showEmpty('<div class="loading">推荐加载中…</div>');
  try {
    const j = await api("/api/recommend?source=" + encodeURIComponent(source) + "&limit=30");
    if (state.view !== view) return;
    if (j.error) { showEmpty('<div class="loading">' + esc(j.error) + "</div>"); return; }
    const songs = j.songs || [];
    if (!songs.length) { showEmpty(srcEmptyHtml() + "<p>暂无推荐歌曲</p>"); return; }
    renderSongs(songs, { songs: songs });
    $("list").scrollTop = 0;
  } catch (e) {
    if (state.view !== view) return;
    showEmpty('<div class="loading">推荐加载失败: ' + esc(e) + "</div>");
  }
}

function renderPlaylistCards(pls, onOpen, source, onContext) {
  $("empty").classList.add("hidden");
  const list = $("list");
  list.innerHTML = "";
  pls.forEach((p) => {
    const row = document.createElement("div");
    row.className = "song-row";
    const subTag = p.subscribed ? " · 收藏" : "";
    row.innerHTML =
      (p.cover ? '<img class="s-cover" loading="lazy" src="' + esc(proxyImgUrl(p.cover)) + '">'
               : '<div class="s-cover-ph src-logo">' + (SRC_LOGO[source] || "📂") + "</div>") +
      '<div class="s-meta"><div class="s-title">' + esc(p.name) + "</div>" +
      '<div class="s-artist">' + (p.count || 0) + " 首" + subTag + "</div></div>";
    row.addEventListener("click", () => onOpen(p));
    if (onContext) bindLongPress(row, () => onContext(p));
    list.appendChild(row);
  });
}

// ---------------- 歌单: 本地(收藏) ----------------
async function localPl(action, payload) {
  const r = await fetch("/api/localplaylist/" + action, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload || {}),
  });
  return r.json();
}

async function postJSON(path, payload) {
  const r = await fetch(path, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload || {}),
  });
  return r.json();
}

// 歌单封面: http/data: 开头视为图片, 否则回退默认占位符
function plCover(icon) {
  if (icon && /^(https?:|data:)/i.test(icon))
    return '<img class="s-cover" loading="lazy" src="' + esc(proxyImgUrl(icon)) + '">';
  return '<div class="s-cover-ph">♪</div>';
}

async function openLocalLists() {
  const view = state.view = { type: "locallists" };
  clearSrcPlActive();
  setCrumb("我的歌单 · 本地收藏");
  showEmpty('<div class="loading">加载中…</div>');
  const j = await api("/api/locallists");
  if (state.view !== view) return;
  const pls = j.lists || [];
  $("empty").classList.add("hidden");
  const list = $("list");
  list.innerHTML = "";
  const bar = document.createElement("div");
  bar.style.cssText = "padding:8px 12px;";
  bar.innerHTML = '<button class="go-btn" id="new-pl" style="height:40px">＋ 新建歌单</button>';
  list.appendChild(bar);
  $("new-pl").addEventListener("click", () => askName("新建歌单", "", (name) => {
    localPl("create", { name }).then((j2) => {
      if (j2.error) { toast(j2.error); return; }
      toast("已创建歌单");
      openLocalLists();
    });
  }));
  pls.forEach((p) => {
    const row = document.createElement("div");
    row.className = "song-row";
    row.innerHTML =
      plCover(p.icon) +
      '<div class="s-meta"><div class="s-title">' + esc(p.name) + "</div>" +
      '<div class="s-artist">' + (p.count || 0) + " 首</div></div>";
    row.addEventListener("click", () => openLocalPlaylist(p.id, p.name));
    bindLongPress(row, () => localListMenu(p));
    list.appendChild(row);
  });
  if (!pls.length) {
    const hint = document.createElement("div");
    hint.className = "s-artist";
    hint.style.cssText = "padding:20px;text-align:center;color:var(--fg-dim)";
    hint.textContent = "还没有歌单，点上方“新建歌单”，再在歌曲上长按“收藏”";
    list.appendChild(hint);
  }
}

function localListMenu(p) {
  const menu = ensureCtxMount();
  menu.innerHTML = "";
  const items = [
    { t: "✎ 重命名", fn: () => askName("重命名歌单", p.name, (nn) => {
        localPl("rename", { id: p.id, name: nn }).then(() => openLocalLists());
      }) },
    { t: "▣ 修改封面", fn: () => openIconPicker(p) },
    { t: "▶ 播放全部", fn: () => openLocalPlaylist(p.id, p.name, true) },
    { t: "✕ 删除歌单", danger: true, fn: async () => {
        if (await showConfirm("删除歌单「" + p.name + "」？（不影响已下载文件）")) {
          localPl("delete", { id: p.id }).then(() => { toast("已删除"); openLocalLists(); });
        }
      } },
  ];
  items.forEach((it) => {
    const d = document.createElement("div");
    d.className = "ctx-item" + (it.danger ? " danger" : "");
    d.textContent = it.t;
    d.addEventListener("click", () => { hideCtx(); it.fn(); });
    menu.appendChild(d);
  });
  menu.classList.remove("hidden");
  const r = lastTouchPos;
  menu.style.left = Math.min(r.x, innerWidth - 190) + "px";
  menu.style.top = Math.max(10, r.y - menu.offsetHeight - 8) + "px";
}

// ---------------- 通用输入弹窗(替代 prompt) ----------------
let nameCb = null;
function askName(title, initial, cb) {
  $("plname-title").textContent = title;
  const inp = $("plname-input");
  inp.value = initial || "";
  nameCb = cb;
  $("plname-modal").classList.remove("hidden");
  setTimeout(() => inp.focus(), 50);
}
function closeNameModal() { $("plname-modal").classList.add("hidden"); nameCb = null; }
$("plname-ok").addEventListener("click", () => {
  const v = $("plname-input").value.trim();
  if (!v) { toast("名称不能为空"); return; }
  const cb = nameCb; closeNameModal(); if (cb) cb(v);
});
$("plname-input").addEventListener("keydown", (e) => { if (e.key === "Enter") $("plname-ok").click(); });
$("plname-cancel").addEventListener("click", closeNameModal);
$("plname-close").addEventListener("click", closeNameModal);
$("plname-modal").addEventListener("pointerdown", (e) => { if (e.target === $("plname-modal")) closeNameModal(); });

// ---------------- 歌单封面选择 ----------------
let iconPl = null;
let iconReq = 0;   // 请求代次: 旧歌单的迟到响应不得重建当前网格
async function openIconPicker(p) {
  const req = ++iconReq;
  iconPl = p;
  const grid = $("plicon-grid");
  grid.innerHTML = '<div class="loading" style="grid-column:1/-1">加载中…</div>';
  $("plicon-modal").classList.remove("hidden");
  const j = await api("/api/localplaylist?pid=" + encodeURIComponent(p.id));
  if (req !== iconReq || iconPl !== p) return;  // 已切换/关闭: 丢弃迟到响应
  const covers = [];
  (j.songs || []).forEach((s) => {
    const c = s.cover || s.album_cover || s.pic;
    if (c && !covers.includes(c)) covers.push(c);
  });
  grid.innerHTML = "";
  const mk = (src, label) => {
    const c = document.createElement("div");
    c.className = "icon-cell" + (p.icon === src ? " sel" : "");
    c.innerHTML = '<img src="' + esc(proxyImgUrl(src)) + '" loading="lazy" onerror="this.parentNode.remove()">' +
                  (label ? '<span class="ic-label">' + esc(label) + "</span>" : "");
    c.addEventListener("click", () => setPlaylistIcon(p.id, src));
    grid.appendChild(c);
  };
  // 自定义图片入口
  const up = document.createElement("div");
  up.className = "icon-cell upload";
  up.innerHTML = '<span class="up-ic">＋</span><span class="ic-label">本地图片</span>';
  up.addEventListener("click", () => $("plicon-file").click());
  grid.appendChild(up);
  if (covers.length) {
    const t = document.createElement("div");
    t.className = "grid-title";
    t.textContent = "歌单封面";
    grid.appendChild(t);
    covers.slice(0, 24).forEach((c) => mk(c, ""));
  } else {
    const t = document.createElement("div");
    t.className = "grid-title";
    t.textContent = "歌单暂无歌曲，可上传自定义图片";
    grid.appendChild(t);
  }
}

async function setPlaylistIcon(pid, src) {
  // 只写入当前有效歌单: 选择器已切换/关闭时忽略旧网格点击
  if (!iconPl || iconPl.id !== pid) return;
  const r = await localPl("seticon", { id: pid, icon: src });
  if (r.error) { toast(r.error); return; }
  $("plicon-modal").classList.add("hidden");
  iconReq++;  // 关闭后作废在途的网格请求
  toast("已设置封面");
  if (state.view && state.view.type === "locallists") openLocalLists();
}

// 本地图片 -> 裁切弹窗 -> dataURL
$("plicon-file").addEventListener("change", (e) => {
  const f = e.target.files && e.target.files[0];
  e.target.value = "";
  if (!f || !iconPl) return;
  if (f.size > 12 * 1024 * 1024) { toast("图片过大（限 12MB）"); return; }
  const fr = new FileReader();
  fr.onload = () => openCrop(fr.result);
  fr.onerror = () => toast("读取失败");
  fr.readAsDataURL(f);
});

// ---------------- 图片裁切(拖动/缩放自选区域) ----------------
const CROP = { img: null, scale: 1, minScale: 1, x: 0, y: 0, size: 280, out: 320 };
function cropDraw() {
  const cv = $("crop-canvas");
  const ctx = cv.getContext("2d");
  ctx.clearRect(0, 0, CROP.size, CROP.size);
  if (!CROP.img) return;
  const w = CROP.img.width * CROP.scale, h = CROP.img.height * CROP.scale;
  ctx.imageSmoothingQuality = "high";
  ctx.drawImage(CROP.img, CROP.x, CROP.y, w, h);
}
function cropClamp() {
  const w = CROP.img.width * CROP.scale, h = CROP.img.height * CROP.scale, s = CROP.size;
  // 图片始终铺满裁切框(不允许出现空白边)
  CROP.x = Math.min(0, Math.max(s - w, CROP.x));
  CROP.y = Math.min(0, Math.max(s - h, CROP.y));
}
function openCrop(src) {
  const img = new Image();
  img.onload = () => {
    CROP.img = img;
    // 初始: 等比铺满(cover), 居中
    CROP.minScale = Math.max(CROP.size / img.width, CROP.size / img.height);
    CROP.scale = CROP.minScale;
    CROP.x = (CROP.size - img.width * CROP.scale) / 2;
    CROP.y = (CROP.size - img.height * CROP.scale) / 2;
    const zr = $("crop-zoom");
    zr.min = String(CROP.minScale.toFixed(3));
    zr.max = String((CROP.minScale * 4).toFixed(3));
    zr.step = "0.01";
    zr.value = CROP.scale.toFixed(3);
    cropDraw();
    $("plicon-modal").classList.add("hidden");
    $("crop-modal").classList.remove("hidden");
  };
  img.onerror = () => toast("图片无法读取");
  img.src = src;
}
function closeCrop() { $("crop-modal").classList.add("hidden"); CROP.img = null; }

$("crop-zoom").addEventListener("input", (e) => {
  if (!CROP.img) return;
  const old = CROP.scale;
  CROP.scale = parseFloat(e.target.value) || CROP.minScale;
  // 以画面中心为锚点缩放
  const cx = CROP.size / 2, cy = CROP.size / 2;
  CROP.x = cx - (cx - CROP.x) * (CROP.scale / old);
  CROP.y = cy - (cy - CROP.y) * (CROP.scale / old);
  cropClamp(); cropDraw();
});

(function cropDrag() {
  const stage = $("crop-stage");
  let drag = null;
  stage.addEventListener("pointerdown", (e) => {
    if (!CROP.img) return;
    drag = { px: e.clientX, py: e.clientY, ox: CROP.x, oy: CROP.y };
    stage.setPointerCapture(e.pointerId);
    e.preventDefault();
  });
  stage.addEventListener("pointermove", (e) => {
    if (!drag) return;
    CROP.x = drag.ox + (e.clientX - drag.px);
    CROP.y = drag.oy + (e.clientY - drag.py);
    cropClamp(); cropDraw();
  });
  const end = () => { drag = null; };
  stage.addEventListener("pointerup", end);
  stage.addEventListener("pointercancel", end);
  // 滚轮 / 触控板捏合缩放
  stage.addEventListener("wheel", (e) => {
    if (!CROP.img) return;
    e.preventDefault();
    const zr = $("crop-zoom");
    const old = CROP.scale;
    let ns = old * (e.deltaY < 0 ? 1.12 : 1 / 1.12);
    ns = Math.min(parseFloat(zr.max), Math.max(parseFloat(zr.min), ns));
    zr.value = ns.toFixed(3);
    CROP.scale = ns;
    const r = stage.getBoundingClientRect();
    const cx = e.clientX - r.left, cy = e.clientY - r.top;
    CROP.x = cx - (cx - CROP.x) * (ns / old);
    CROP.y = cy - (cy - CROP.y) * (ns / old);
    cropClamp(); cropDraw();
  }, { passive: false });
})();

$("crop-ok").addEventListener("click", () => {
  if (!CROP.img || !iconPl) { closeCrop(); return; }
  const o = CROP.out;
  const cv = document.createElement("canvas");
  cv.width = o; cv.height = o;
  const ctx = cv.getContext("2d");
  ctx.imageSmoothingQuality = "high";
  const k = o / CROP.size;
  ctx.drawImage(CROP.img, CROP.x * k, CROP.y * k,
                CROP.img.width * CROP.scale * k, CROP.img.height * CROP.scale * k);
  closeCrop();
  setPlaylistIcon(iconPl.id, cv.toDataURL("image/jpeg", 0.86));
});
$("crop-cancel").addEventListener("click", closeCrop);
$("crop-close").addEventListener("click", closeCrop);
$("crop-modal").addEventListener("pointerdown", (e) => { if (e.target === $("crop-modal")) closeCrop(); });

$("plicon-none").addEventListener("click", () => {
  if (!iconPl) return;
  setPlaylistIcon(iconPl.id, "");
});
$("plicon-close").addEventListener("click", () => $("plicon-modal").classList.add("hidden"));
$("plicon-modal").addEventListener("pointerdown", (e) => { if (e.target === $("plicon-modal")) $("plicon-modal").classList.add("hidden"); });

async function openLocalPlaylist(pid, name, autoplay) {
  const view = state.view = { type: "localplaylist", pid: pid, name: name };
  setCrumb('<a id="crumb-back">‹ 返回</a> ' + esc(name));
  const back = $("crumb-back");
  if (back) back.addEventListener("click", openLocalLists);
  showEmpty('<div class="loading">加载中…</div>');
  const j = await api("/api/localplaylist?pid=" + encodeURIComponent(pid));
  if (state.view !== view) return;
  if (j.error) { showEmpty('<div class="loading">' + esc(j.error) + "</div>"); return; }
  const songs = j.songs || [];
  renderSongs(songs, { songs: songs, playlist: true, local: true, pid: pid });
  const bar = document.createElement("div");
  bar.style.cssText = "padding:8px 12px;";
  bar.innerHTML = '<button class="go-btn" id="add-all" style="height:40px">全部加入播放列表</button>';
  $("list").prepend(bar);
  $("add-all").addEventListener("click", () => {
    let n = 0;
    songs.forEach((s) => { if (!inQueue(s)) { state.queue.push(s); n++; } });
    if (n) { renderQueue(); saveQueue(); toast("已加入 " + n + " 首"); }
    else toast("歌曲均已在播放列表中");
  });
  if (autoplay && songs.length) playNow(songs[0], songs);
}

async function collectSong(s) {
  const canCloud = s && (s.source === "netease" || s.source === "qq");
  const [j, cj] = await Promise.all([
    api("/api/locallists"),
    canCloud ? api("/api/mylists?source=" + encodeURIComponent(s.source)).catch(() => null) : Promise.resolve(null),
  ]);
  const pls = j.lists || [];
  const cloudPls = (cj && !cj.error && Array.isArray(cj.playlists))
    ? cj.playlists.filter((p) => p && p.editable)
    : [];
  const menu = ensureCtxMount();
  menu.innerHTML = "";
  const items = [];
  if (canCloud && cj && !cj.error) {
    cloudPls.forEach((p) => {
      items.push({
        t: "☁ " + p.name + "（" + (p.count || 0) + "）",
        fn: async () => {
          const a = await cloudPl("add", { source: s.source, id: p.id, dirid: p.dirid, song: s });
          if (a.error) { toast(a.error); return; }
          toast(a.existed ? "该云歌单已包含此曲" : "已添加到云歌单「" + p.name + "」");
        },
      });
    });
    items.push({
      t: "☁ ＋ 新建" + (SRC_NAME[s.source] || "") + "歌单并收藏",
      fn: () => {
        askName("新建" + (SRC_NAME[s.source] || "") + "歌单", "", async (name) => {
          const c = await cloudPl("create", { source: s.source, name });
          if (c.error) { toast(c.error); return; }
          const a = await cloudPl("add", { source: s.source, id: c.id, dirid: c.dirid, song: s });
          if (a.error) { toast("已创建歌单，但添加歌曲失败：" + a.error); return; }
          toast("已收藏到云歌单「" + name + "」");
        });
      },
    });
  }
  pls.forEach((p) => {
    items.push({
      t: "♪ " + p.name + "（" + (p.count || 0) + "）",
      fn: async () => {
        const a = await localPl("add", { id: p.id, song: s });
        if (a.error) { toast(a.error); return; }
        toast(a.existed ? "该歌单已收藏" : "已收藏到「" + p.name + "」");
      },
    });
  });
  items.push({ t: "＋ 新建本地歌单并收藏", fn: () => {
    askName("新建歌单", "", async (name) => {
      const c = await localPl("create", { name });
      if (c.error) { toast(c.error); return; }
      await localPl("add", { id: c.id, song: s });
      toast("已收藏到「" + name + "」");
    });
  } });
  items.forEach((it) => {
    const d = document.createElement("div");
    d.className = "ctx-item";
    d.textContent = it.t;
    d.addEventListener("click", () => { hideCtx(); it.fn(); });
    menu.appendChild(d);
  });
  menu.classList.remove("hidden");
  const r = lastTouchPos;
  menu.style.left = Math.min(r.x, innerWidth - 240) + "px";
  menu.style.top = Math.max(10, Math.min(r.y, innerHeight - menu.offsetHeight - 10)) + "px";
}

async function removeCollected(pid, s) {
  if (!await showConfirm("从该歌单移除《" + s.title + "》？")) return;
  await localPl("remove", { id: pid, song: s });
  openLocalPlaylist(pid, state.view.name);
}

function enqueueDownloadWithQuality(s, quality) {
  const payload = quality ? { song: s, quality } : { song: s };
  postJSON("/api/dl/add", payload).then((j) => {
    if (j.error) { toast(j.error); return; }
    const qLabel = quality ? ("（" + audioQualityMeta(quality).short + "）") : "";
    toast("已加入下载队列" + qLabel + "：" + (s.title || ""));
    startDlPoll();
  });
}

function downloadSong(s) {
  if (!s || !["netease", "qq", "migu"].includes(s.source)) {
    enqueueDownloadWithQuality(s, "");
    return;
  }
  const menu = ensureCtxMount();
  menu.innerHTML = "";
  const curQ = normalizeAudioQuality(settings.audioQuality);
  const head = document.createElement("div");
  head.className = "ctx-item";
  head.style.cssText = "opacity:.65;font-size:12px;pointer-events:none;padding-bottom:4px;";
  head.textContent = "选择下载音质（不支持自动降级）";
  menu.appendChild(head);
  AUDIO_QUALITY_OPTIONS.forEach((opt) => {
    const d = document.createElement("div");
    d.className = "ctx-item";
    d.textContent = "⬇ " + opt.label + (opt.key === curQ ? " · 默认" : "");
    if (opt.key === curQ) d.style.color = "var(--accent)";
    d.addEventListener("click", () => {
      hideCtx();
      enqueueDownloadWithQuality(s, opt.key);
    });
    menu.appendChild(d);
  });
  menu.classList.remove("hidden");
  const r = lastTouchPos;
  const mw = menu.offsetWidth || 230;
  const mh = menu.offsetHeight || 220;
  menu.style.left = Math.max(8, Math.min(r.x, innerWidth - mw - 8)) + "px";
  menu.style.top = Math.max(10, Math.min(r.y, innerHeight - mh - 10)) + "px";
}

// ---------------- 下载管理 ----------------
let dlTimer = null;
function stopDlPoll() {
  if (dlTimer) { clearInterval(dlTimer); dlTimer = null; }
}
function startDlPoll() {
  if (dlTimer) return;
  dlTimer = setInterval(() => {
    if (!(state.view && state.view.type === "downloads")) { stopDlPoll(); return; }
    if (document.visibilityState === "hidden") return;
    renderDownloads();
  }, 1200);
}

async function openDownloads() {
  state.view = { type: "downloads" };
  clearSrcPlActive();
  setCrumb("下载管理");
  showEmpty('<div class="loading">加载中…</div>');
  await renderDownloads();
}

function fmtSize(b) {
  if (!b) return "";
  if (b < 1024 * 1024) return (b / 1024).toFixed(0) + " KB";
  return (b / 1024 / 1024).toFixed(1) + " MB";
}
function fmtTime(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  const p = (n) => (n < 10 ? "0" : "") + n;
  return (d.getMonth() + 1) + "/" + d.getDate() + " " + p(d.getHours()) + ":" + p(d.getMinutes());
}

async function renderDownloads() {
  const [tj, ij] = await Promise.all([api("/api/dl/tasks"), api("/api/downloads")]);
  if (!state.view || state.view.type !== "downloads") return;
  const tasks = (tj.tasks || []).filter((t) => t.status !== "done");
  const hasActive = tasks.some((t) => t.status === "downloading" || t.status === "pending");
  if (hasActive) startDlPoll();
  else stopDlPoll();
  const items = ij.items || [];
  const list = $("list");
  list.innerHTML = "";
  // 顶部操作条
  const bar = document.createElement("div");
  bar.style.cssText = "padding:8px 12px;display:flex;gap:10px;align-items:center;";
  bar.innerHTML =
    '<span class="s-artist" style="flex:1">进行中 ' + tasks.length + " · 已下载 " + items.length + "</span>" +
    (tasks.length ? '<button class="go-btn ghost" id="dl-clear" style="height:36px">清除已完成</button>' : "") +
    '<button class="go-btn" id="dl-open" style="height:36px">打开文件夹</button>';
  list.appendChild(bar);
  $("dl-open").addEventListener("click", () => {
    if (window.pywebview && pywebview.api && pywebview.api.open_downloads) pywebview.api.open_downloads();
  });
  if ($("dl-clear")) $("dl-clear").addEventListener("click", () => {
    postJSON("/api/dl/clear", {}).then(renderDownloads);
  });

  // 进行中 / 出错的任务
  tasks.forEach((t) => {
    const row = document.createElement("div");
    row.className = "song-row dl-task";
    // 已知总大小才显示百分比, 否则只显示已收字节数
    const prog = t.size
      ? Math.min(100, Math.floor(t.received / t.size * 100)) + "% (" + fmtSize(t.received) + " / " + fmtSize(t.size) + ")"
      : (fmtSize(t.received) || "0 KB");
    const stText = t.status === "downloading" ? "下载中 " + prog
      : t.status === "pending" ? "排队中" + (t.received ? "（已下载 " + fmtSize(t.received) + "）" : "")
      : t.status === "cancelled" ? "已取消"
      : "失败: " + esc(t.error || "");
    const canRetry = t.status === "error" || t.status === "cancelled";
    const canCancel = t.status === "pending" || t.status === "downloading" || t.status === "error";
    row.innerHTML =
      '<div class="s-cover-ph">⬇</div>' +
      '<div class="s-meta"><div class="s-title">' + esc(t.title) + "</div>" +
      '<div class="s-artist">' + esc(t.artist) + " · " + stText + "</div></div>" +
      '<span class="src-tag">' + (SRC_NAME[t.source] || t.source) + "</span>" +
      (canRetry ? '<button class="s-add dl-retry" title="重试">↻</button>' : "") +
      (canCancel ? '<button class="s-add dl-cancel" title="取消">✕</button>' : "");
    const rb = row.querySelector(".dl-retry");
    if (rb) rb.addEventListener("click", (e) => {
      e.stopPropagation();
      postJSON("/api/dl/retry", { task_id: t.task_id }).then((j) => {
        if (j.error) toast(j.error); else { toast("已重新加入下载队列"); startDlPoll(); }
        renderDownloads();
      });
    });
    const cb = row.querySelector(".dl-cancel");
    if (cb) cb.addEventListener("click", async (e) => {
      e.stopPropagation();
      if (!await showConfirm("取消下载《" + t.title + "》？已下载的部分会被删除")) return;
      postJSON("/api/dl/cancel", { task_id: t.task_id }).then((j) => {
        if (j.error) toast(j.error);
        renderDownloads();
      });
    });
    list.appendChild(row);
  });

  // 已下载歌曲
  if (!items.length && !tasks.length) {
    showEmpty('<div class="empty-ic">⬇</div><p>还没有下载的歌曲<br><span class="s-artist">在歌曲上长按选择“下载”</span></p>');
    return;
  }
  $("empty").classList.add("hidden");
  items.forEach((it, i) => {
    const s = { source: "local", id: it.file, file: it.file, title: it.title, artist: it.artist, cover: it.cover || "" };
    const row = document.createElement("div");
    row.className = "song-row";
    row.innerHTML =
      '<div class="s-idx">' + (i + 1) + "</div>" +
      '<div class="s-cover-ph">♪</div>' +
      '<div class="s-meta"><div class="s-title">' + esc(it.title) + "</div>" +
      '<div class="s-artist">' + esc(it.artist) + " · " + fmtSize(it.size) + " · " + fmtTime(it.time) + "</div></div>" +
      '<span class="src-tag">' + (SRC_NAME[it.source] || it.source || "") + "</span>" +
      '<button class="s-add" title="删除文件">✕</button>';
    row.querySelector(".s-add").addEventListener("click", async (e) => {
      e.stopPropagation();
      if (!await showConfirm("删除文件「" + it.file + "」？")) return;
      postJSON("/api/dl/delete", { file: it.file }).then(() => { toast("已删除"); renderDownloads(); });
    });
    row.addEventListener("click", () => playNow(s, items.map((x) =>
      ({ source: "local", id: x.file, file: x.file, title: x.title, artist: x.artist, cover: x.cover || "" }))));
    bindLongPress(row, () => dlItemMenu(it, s));
    list.appendChild(row);
  });
}

function dlItemMenu(it, s) {
  const menu = ensureCtxMount();
  menu.innerHTML = "";
  const items = [
    { t: "▶ 播放", fn: () => playNow(s, [s]) },
    { t: "＋ 加入播放列表", fn: () => addToQueue(s) },
    { t: "★ 收藏到歌单", fn: () => collectSong(s) },
    { t: "✕ 删除文件", danger: true, fn: async () => {
        if (await showConfirm("删除文件「" + it.file + "」？"))
          postJSON("/api/dl/delete", { file: it.file }).then(() => { toast("已删除"); renderDownloads(); });
      } },
  ];
  items.forEach((it2) => {
    const d = document.createElement("div");
    d.className = "ctx-item" + (it2.danger ? " danger" : "");
    d.textContent = it2.t;
    d.addEventListener("click", () => { hideCtx(); it2.fn(); });
    menu.appendChild(d);
  });
  menu.classList.remove("hidden");
  const r = lastTouchPos;
  menu.style.left = Math.min(r.x, innerWidth - 190) + "px";
  menu.style.top = Math.max(10, r.y - menu.offsetHeight - 8) + "px";
}

// ---------------- 播放队列 ----------------
// canonicalJson: 对象键升序且递归, 数组保序, 不做 ASCII 转义, 紧凑无空白
// (契约 A: 等价 Python json.dumps(separators=(",", ":"), ensure_ascii=False) 且 sort_keys)
function canonicalJson(v) {
  if (Array.isArray(v)) return "[" + v.map(canonicalJson).join(",") + "]";
  if (v && typeof v === "object") {
    return "{" + Object.keys(v).sort().map(function (k) {
      return JSON.stringify(k) + ":" + canonicalJson(v[k]);
    }).join(",") + "}";
  }
  return JSON.stringify(v === undefined ? null : v);
}
// 全文件唯一 songKey 声明(契约 A): source + ":" + String(id) + ":" + canonicalJson(extra || {})
function songKey(s) { return s ? (s.source + ":" + String(s.id) + ":" + canonicalJson(s.extra || {})) : ""; }
// 统一歌曲身份比较: 队列去重/播放高亮/下载去重与推荐流一律走同一身份函数
function sameSong(a, b) { return songKey(a) === songKey(b); }
function inQueue(s) {
  return state.queue.some((q) => sameSong(q, s));
}
function findQueue(s) {
  return state.queue.findIndex((q) => sameSong(q, s));
}

function addToQueue(s) {
  roomIntent("queue_add", { song: JSON.parse(JSON.stringify(s)) }, () => {
    if (inQueue(s)) { toast("已在播放列表中"); return; }
    state.queue.push(s);
    // 首曲自动播放分支也要持久化并置 userTouchedQueue(经 saveQueue): 否则启动恢复守卫失效、首曲漏存
    if (state.index < 0 && !state.feedMode) { playAt(state.queue.length - 1); saveQueue(); }
    else { renderQueue(); saveQueue(); }
    toast("已加入: " + s.title);
  });
}

function playNow(s, fromList, biliCtx) {
  if (window.WatchRoom?.beforePlay(s, fromList || [s], true)) {
    return;
  }
  roomIntent("play_song", { song: JSON.parse(JSON.stringify(s)),
                            fromList: (fromList || []).map((x) => JSON.parse(JSON.stringify(x))) }, () => {
    // 视频类音源: 不加入主播放列表, 用视频列表作为前后切换序列
    if (s.source === "bilibili" || s.source === "douyin") {
      playFeed(s, (fromList && fromList.length) ? fromList : [s], s.source === "douyin", biliCtx || null);
      if (s.source === "douyin") dyPlOpen(s);
      return;
    }
    exitFeed();
    let i = findQueue(s);
    if (i < 0) {
      i = Math.min(Math.max(state.index + 1, 0), state.queue.length);
      state.queue.splice(i, 0, s);
    }
    playAt(i);
    renderQueue();
    saveQueue();
  });
}

// 当前播放上下文: 推荐流播放时用独立的"当前视频列表", 否则用播放列表
function aq() { return state.feedMode ? state.feedQueue : state.queue; }
function curSong() { return state.index >= 0 ? aq()[state.index] : null; }

// B站 个性推荐 / 热门 / 短视频 播放列表自动续拉上下文(类似抖音机制)
let biliFeedCtx = null;

// 推荐流播放: 进入 feed 模式, 用独立的当前视频列表作为前后切换序列(不占用/不修改播放列表)
// lockExtend=true 表示列表是固定集合(如收藏), 播到末尾不再自动续拉推荐
function playFeed(s, list, lockExtend, biliCtx) {
  const copyList = uniqueSongs((list || []).map((x) => JSON.parse(JSON.stringify(x))));
  roomIntent("feed_enter", { song: JSON.parse(JSON.stringify(s)), list: copyList,
                             lock: !!lockExtend }, () => {
    userTouchedQueue = true;   // 进入推荐流也算用户操作, 启动恢复不得覆盖
    if (!state.feedMode) { state.feedMode = true; state.mainIndex = state.index; }
    state.feedLocked = !!lockExtend;
    biliFeedCtx = (!lockExtend && biliCtx && ["feed", "hot", "short"].includes(biliCtx.mode))
      ? Object.assign({ loading: false, ended: false }, biliCtx) : null;
    state.plView = "feed";
    if (list && list.length && list !== state.feedQueue) state.feedQueue = list.slice();
    let i = state.feedQueue.findIndex((q) => sameSong(q, s));
    if (i < 0) {
      i = state.index + 1;
      if (i < 0 || i >= state.feedQueue.length) i = Math.max(0, state.feedQueue.length - 1);
      state.feedQueue.splice(i, 0, s);
    }
    playAt(i);
    renderQueue();
  });
}
// 退出 B站推荐流: 当前视频列表立即清空, 播放列表不受影响
function exitFeed() {
  dyPlClose();
  biliFeedCtx = null;
  roomIntent("feed_exit", {}, () => {
    if (!state.feedMode) return;
    state.feedMode = false;
    state.feedLocked = false;
    state.feedQueue = [];
    state.index = state.mainIndex >= 0 && state.mainIndex < state.queue.length ? state.mainIndex : -1;
    state.plView = "feed";
    renderQueue();
  });
}

async function extendBiliRecForPlayback() {
  const ctx = biliFeedCtx;
  if (!state.feedMode || state.feedLocked || !ctx || ctx.loading || ctx.ended) return;
  const cur = curSong();
  if (!cur || cur.source !== "bilibili") return;
  ctx.loading = true;
  try {
    const nextPn = (ctx.page || 1) + 1;
    const j = await api("/api/bili/recommend?limit=20&pn=" + nextPn + "&mode=" + encodeURIComponent(ctx.mode));
    if (biliFeedCtx !== ctx || !state.feedMode) return;
    const raw = j.songs || [];
    const seen = new Set(state.feedQueue.map(songKey));
    const fresh = raw.filter((x) => !seen.has(songKey(x)));
    if (fresh.length) {
      ctx.page = nextPn;
      for (const x of fresh) state.feedQueue.push(x);
      trimFeedQueue(BILI_LIST_MAX);
      renderQueue();
      // 若页面正停留在同一 B站二级菜单, 同步追加卡片保持一致(最多 200 条, 保护正在播放项)
      if (state.view && state.view.type === "bili_rec" && (state.view.mode || biliRecMode) === ctx.mode) {
        const grid = $("list").querySelector(".video-grid");
        const recSeen = new Set(recSongs.map(songKey));
        recPage = Math.max(recPage, nextPn);
        if (grid) {
          for (const x of fresh) {
            if (recSeen.has(songKey(x))) continue;
            recSongs.push(x);
            grid.appendChild(recCardEl(x));
          }
          trimBiliRecView(grid, BILI_LIST_MAX);
        }
        syncBiliFeedCache(ctx.mode, false);
      }
    }
    if (!raw.length || j.no_more) ctx.ended = true;
  } catch (e) {}
  finally {
    ctx.loading = false;
  }
}

let playVersion = 0;
let skipTimer = null;
function playAt(i) {
  const q = aq();
  if (i < 0 || i >= q.length) return;
  const target = q[i];
  if (window.BiliLive && window.BiliLive.isLiveFeedSong && window.BiliLive.isLiveFeedSong(target)) {
    state.index = i;
    renderQueue();
    try { audio.pause(); } catch (e) {}
    const seed = window.BiliLive.songToRoomSeed(target);
    window.BiliLive.openRoom(seed, { platform: seed.platform, fromFeed: true });
    return;
  }
  if (window.BiliLive && window.BiliLive.isActive && window.BiliLive.isActive()) {
    window.BiliLive.closeRoom(true);
  }
  playVersion++;
  clearTimeout(skipTimer);
  skipTimer = null;
  const prevSongObj = curSong();
  const previousKey = prevSongObj ? songKey(prevSongObj) : "";
  const songChanged = previousKey !== songKey(q[i]);
  // 切换视频前先落盘上一条 B站视频的观看进度, 避免还没到 15s 心跳周期就切走而漏记
  if (songChanged && prevSongObj && prevSongObj.source === "bilibili" && audio.currentTime >= 0.5) {
    reportBiliHistory({ song: prevSongObj, pos: audio.currentTime, force: true });
  }
  if (roomActive() && !roomApplying() && songChanged) {
    const c = roomClock();
    if (c) window.MusicHubPlayer.setTimeline(Object.assign({}, c, {
      time: 0, status: "preparing", reason: "song_changed",
      song_rev: c.song_rev + 1, state_seq: c.state_seq + 1,
      anchor_wall_ms: Date.now(), correction: "none", drift_ms: 0,
    }), { render: false });
  }
  state.index = i;
  const s = q[i];
  mediaUpdateMetadata(s);
  mediaUpdateState();
  // 抖音 / B站(个性推荐、热门、短视频)推荐流: 播到列表末尾时自动续拉新内容追加到末尾
  if (state.feedMode && s && s.source === "douyin" && i >= q.length - 2) {
    extendDouyinForPlayback();
  } else if (state.feedMode && s && s.source === "bilibili" && biliFeedCtx && i >= q.length - 2) {
    extendBiliRecForPlayback();
  }
  if (desktopLyrics.enabled) desktopBeginSong(s);
  $("pb-title").textContent = s.title;
  $("pb-artist").textContent = (s.artist || "—") + " · " + (SRC_NAME[s.source] || s.source);
  const pcs = coverSrc(s);
  $("pb-cover").innerHTML = pcs ? '<img src="' + esc(pcs) + '" onerror="this.parentNode.innerHTML=\'♪\'">' : "♪";
  if (songChanged) reclaimOnMedia();
  audio.src = proxyUrl(s);
  // 恢复该歌曲上次播放进度
  const key = songKey(s);
  audio.dataset.key = key;
  if (settings.pos && settings.pos.key === key && settings.pos.time > 3) {
    audio.dataset.resume = String(settings.pos.time);
  } else {
    audio.dataset.resume = "";
  }
  if (!(window.WatchRoom && WatchRoom.isMember && WatchRoom.isMember())) audio.play().catch(() => {});
  renderQueue();
  markPlayingRows();
  if (lyricOpen) {
    if (s.source === "douyin") {
      // 抖音视频走专用播放器, 作为同一个全屏覆盖层
      dyPlOpen(s);
    } else {
      // 覆盖层打开时切歌: 自动刷新视频/歌词与标题信息
      $("lo-title").textContent = s.title;
      syncDeskUpHeader(s);
      const cs = coverSrc(s);
      $("lo-bg").style.backgroundImage = cs ? 'url("' + esc(cs) + '")' : "";
      setupVideo(s);
    }
  }
  // 抖音视频播放器打开时, 切歌同步换视频源
  if (dyPl.open) {
    if (s.source === "douyin") dyPlLoad(s);
    else dyPlClose();
  }
  // 桌面歌词不依赖覆盖层是否打开。
  if (desktopLyrics.enabled) loadLyrics(s);
}

function markPlayingRows() {
  const cur = curSong();
  const curKey = (cur && state.index >= 0) ? songKey(cur) : "";
  document.querySelectorAll("#list .song-row").forEach((r) => {
    // 完整身份(音源+ID+extra): 同名不同 ID 只高亮正确项, 同 BV 不同分 P 只高亮实际播放的分 P
    const playing = !!curKey && r.dataset.songKey === curKey;
    r.classList.toggle("playing", playing);
  });
}

function nextIndex(step) {
  const n = aq().length;
  if (!n) return -1;
  // 抖音推荐流: 第一条不再回绕到最后一条
  if (state.feedMode && state.source === "douyin" && step < 0 && state.index <= 0) return -1;
  if (state.mode === "shuffle") {
    if (n === 1) return 0;
    let r;
    do { r = Math.floor(Math.random() * n); } while (r === state.index);
    return r;
  }
  let i = state.index + step;
  if (i < 0) i = n - 1;
  if (i >= n) i = state.mode === "order" ? n - 1 : 0;
  if (state.mode === "order" && state.index >= n - 1 && step > 0) return -1;
  return i;
}

function playLiveIndex(i) {
  if (i < 0 || i >= state.liveQueue.length) return;
  const target = state.liveQueue[i];
  if (!target || !window.BiliLive) return;
  state.liveIndex = i;
  state.plView = "live";
  renderQueue();
  try { audio.pause(); } catch (e) {}
  const seed = window.BiliLive.songToRoomSeed(target);
  window.BiliLive.openRoom(seed, { platform: seed.platform, fromFeed: true });
}
async function next() {
  if (window.BiliLive && window.BiliLive.isActive && window.BiliLive.isActive()) {
    if (state.liveQueue.length > 1) {
      playLiveIndex((state.liveIndex + 1 + state.liveQueue.length) % state.liveQueue.length);
    }
    return;
  }
  if (window.WatchRoom?.isMember()) { WatchRoom.intent("next", {}); return; }
  if (state.feedMode && biliFeedCtx && state.index >= aq().length - 1) {
    await extendBiliRecForPlayback();
  }
  const i = nextIndex(1);
  if (i >= 0) { playAt(i); saveQueue(); }
}
function prev() {
  if (window.BiliLive && window.BiliLive.isActive && window.BiliLive.isActive()) {
    if (state.liveQueue.length > 1) {
      playLiveIndex((state.liveIndex - 1 + state.liveQueue.length) % state.liveQueue.length);
    }
    return;
  }
  if (window.WatchRoom?.isMember()) { WatchRoom.intent("prev", {}); return; }
  const i = nextIndex(-1);
  if (i >= 0) { playAt(i); saveQueue(); }
}

// ---------------- 播放列表右栏渲染 + 触控 ----------------
// 右栏当前显示的列表: 直播列表 / 当前视频列表 / 默认播放列表
function vq() {
  if (state.plView === "live" && state.liveQueue.length) return state.liveQueue;
  return (state.feedMode && state.plView === "main") ? state.queue : aq();
}
function renderQueue() {
  const box = $("pl-list");
  const tabs = $("pl-tabs");
  const hasLive = state.liveQueue.length > 0;
  const hasFeed = !!state.feedMode;
  if (state.plView === "live" && !hasLive) state.plView = hasFeed ? "feed" : "main";
  if (state.plView === "feed" && !hasFeed) state.plView = hasLive ? "live" : "main";
  const showTabs = hasLive || hasFeed;
  if (tabs) {
    tabs.classList.toggle("hidden", !showTabs);
    const liveTab = tabs.querySelector('[data-v="live"]');
    const feedTab = tabs.querySelector('[data-v="feed"]');
    if (liveTab) liveTab.classList.toggle("hidden", !hasLive);
    if (feedTab) feedTab.classList.toggle("hidden", !hasFeed);
    tabs.querySelectorAll(".pl-tab").forEach((t) => t.classList.toggle("active", t.dataset.v === state.plView));
  }
  const showLive = hasLive && state.plView === "live";
  const showMain = !showLive && (!hasFeed || state.plView === "main");
  const q = showLive ? state.liveQueue : (showMain ? state.queue : aq());
  $("pl-count").textContent = q.length;
  const ttl = document.querySelector(".pl-title");
  if (ttl) {
    if (showLive) ttl.textContent = roomActive() ? "直播列表（一起看）" : "直播列表";
    else if (roomActive()) ttl.textContent = hasFeed && !showMain ? "当前视频列表（一起听）" : "一起听播放列表";
    else ttl.textContent = (hasFeed && !showMain) ? "当前视频列表" : "播放列表";
  }
  box.innerHTML = "";
  if (!q.length) {
    box.innerHTML = showLive ? '<div class="pl-empty">直播列表为空</div>'
      : showMain ? '<div class="pl-empty">播放列表为空<br>点击歌曲行的 ＋ 加入</div>'
      : hasFeed ? '<div class="pl-empty">当前视频列表为空</div>'
      : '<div class="pl-empty">播放列表为空<br>点击歌曲行的 ＋ 加入</div>';
    return;
  }
  q.forEach((s, i) => box.appendChild(plRow(s, i, showMain, showLive)));
}

function plRow(s, i, showMain, showLive) {
  const row = document.createElement("div");
  row.className = "pl-row";
  if (showLive) {
    if (i === state.liveIndex && window.BiliLive?.isActive?.()) row.classList.add("playing");
  } else if (!showMain && i === state.index && !window.BiliLive?.isActive?.()) {
    row.classList.add("playing");
  } else if (showMain && !state.feedMode && i === state.index && !window.BiliLive?.isActive?.()) {
    row.classList.add("playing");
  }
  const srcLabel = window.BiliLive?.isLiveFeedSong?.(s)
    ? ((s.extra?.platform === "douyu" || s.source === "douyu") ? "斗鱼直播" : "B站直播")
    : (SRC_NAME[s.source] || s.source);
  row.innerHTML =
    '<div class="pl-grip">⠿</div>' +
    '<div class="pl-t"><div class="n">' + esc(s.title) + "</div>" +
    '<div class="a">' + esc(s.artist) + " · " + esc(srcLabel) + "</div></div>" +
    '<button class="pl-del">✕</button>';
  row.querySelector(".pl-del").addEventListener("click", (e) => {
    e.stopPropagation();
    if (showLive) {
      const wasActive = (i === state.liveIndex && window.BiliLive?.isActive?.());
      state.liveQueue.splice(i, 1);
      if (i < state.liveIndex) state.liveIndex--;
      else if (wasActive) {
        if (state.liveQueue.length) playLiveIndex(Math.min(i, state.liveQueue.length - 1));
        else { state.liveIndex = -1; window.BiliLive?.closeRoom?.(false); }
      }
      renderQueue();
      return;
    }
    removeAt(i, showMain);
  });
  row.addEventListener("click", () => {
    if (plDragged) { plDragged = false; return; }
    if (showLive) { playLiveIndex(i); return; }
    roomIntent("play_index", { index: i, main: !!showMain }, () => playIndexLocal(i, showMain));
  });
  if (!showLive) bindRowTouch(row, i, showMain, s);
  return row;
}

// 左滑删除延迟执行: 绑定渲染时的原队列引用与原歌曲身份, 上下文切换后不误删新队列同下标项
function removeSwiped(q0, s, showMain) {
  const i = q0.indexOf(s);
  if (i < 0) return;                    // 原队列已不含该歌曲(增删/重排): 放弃
  const cur = showMain ? state.queue : aq();
  if (cur !== q0) {
    // 播放上下文已切换: 只操作原队列, 不动当前播放下标
    if (q0 === state.queue) {
      if (i === state.mainIndex) state.mainIndex = -1;
      else if (i < state.mainIndex) state.mainIndex--;
      q0.splice(i, 1);
      renderQueue();
      saveQueue();
    }
    return;                             // q0 是已废弃的旧 feedQueue: 无需处理
  }
  removeAt(i, showMain);
}

function playIndexLocal(i, main) {
  if (main) { exitFeed(); playAt(i); saveQueue(); renderQueue(); }
  else { playAt(i); saveQueue(); }
}
function clearRoomQueueLocal(main) {
  if (state.feedMode && !main) {
    state.feedQueue = []; state.index = -1;
    audio.pause(); audio.removeAttribute("src"); resetPlayerBar(); renderQueue();
    return;
  }
  state.queue = [];
  state.mainIndex = -1;
  if (!state.feedMode) {
    state.index = -1;
    audio.pause(); audio.removeAttribute("src"); resetPlayerBar();
  }
  renderQueue(); saveQueue();
}
function applyQueueReorder(from, target, main) {
  const q = main ? state.queue : aq();
  if (!(target >= 0 && target !== from && from < q.length)) return;
  const [moved] = q.splice(from, 1);
  q.splice(target, 0, moved);
  const fix = (v) => {
    if (v === from) return target;
    let p = v > from ? v - 1 : v;
    if (p >= target) p += 1;
    return p;
  };
  if (main && state.feedMode) state.mainIndex = fix(state.mainIndex);
  else if (!main || !state.feedMode) state.index = fix(state.index);
  renderQueue(); saveQueue();
}
function removeAt(i, showMain) {
  roomIntent("queue_remove", { index: i, main: !!showMain }, () => removeAtLocal(i, showMain));
  return;
}
function removeAtLocal(i, showMain) {
  const q = showMain ? state.queue : aq();
  const wasPlaying = !showMain && i === state.index;
  q.splice(i, 1);
  if (wasPlaying) {
    audio.pause();
    if (q.length) { state.index = Math.min(i, q.length - 1); playAt(state.index); }
    else { state.index = -1; audio.removeAttribute("src"); resetPlayerBar(); }
  } else if (!showMain && i < state.index) {
    state.index--;
  } else if (showMain && state.feedMode) {
    if (i === state.mainIndex) state.mainIndex = -1;
    else if (i < state.mainIndex) state.mainIndex--;
  }
  renderQueue();
  saveQueue();
}

function resetPlayerBar() {
  playVersion++;
  clearTimeout(skipTimer);
  skipTimer = null;
  $("pb-title").textContent = "未在播放";
  $("pb-artist").textContent = "— · —";
  $("pb-cover").innerHTML = "<span>♪</span>";
  $("seek-fill").style.width = "0";
  $("t-cur").textContent = "0:00";
  $("t-dur").textContent = "0:00";
  setPlayIcon(false);
  settings.pos = null;
  desktopReset();
  mediaReset();
  saveSettings();
}

// Windows 媒体风格播放/暂停图标
const ICON_PLAY = '<svg viewBox="0 0 48 48" fill="currentColor"><path d="M16 10.5v27c0 1.2 1.3 1.9 2.3 1.3l20.6-13.5c1-.6 1-2 0-2.6L18.3 9.2c-1-.6-2.3.1-2.3 1.3z"/></svg>';
const ICON_PAUSE = '<svg viewBox="0 0 48 48" fill="currentColor"><rect x="13" y="10" width="8" height="28" rx="1"/><rect x="27" y="10" width="8" height="28" rx="1"/></svg>';
function setPlayIcon(playing, force = false) {
  const next = !!playing;
  if (!force && setPlayIcon._last === next) return;
  setPlayIcon._last = next;
  $("btn-play").innerHTML = next ? ICON_PAUSE : ICON_PLAY;
  const vp = $("v-play");
  if (vp) vp.innerHTML = next ? ICON_PAUSE : ICON_PLAY;
}

// 播放列表行触控/鼠标: 长按拖动排序(触屏) / 竖向拖动排序(鼠标) / 左滑删除
let plDragged = false;   // 拖动结束后抑制紧随的 click
function bindRowTouch(row, idx, showMain, song) {
  const q0 = showMain ? state.queue : aq();   // 渲染时的原队列引用
  const s0 = song || q0[idx];                  // 渲染时的原歌曲对象
  let startX = 0, startY = 0, mode = null, lpTimer = null, dx = 0, down = false;
  row.addEventListener("pointerdown", (e) => {
    plDragged = false;
    if (e.target.closest(".pl-del")) return;
    down = true;
    startX = e.clientX; startY = e.clientY; mode = null; dx = 0;
    if (e.pointerType === "mouse") return;      // 鼠标: 竖向移动超阈值直接起拖
    lpTimer = setTimeout(() => {
      mode = "drag";
      document.body.style.touchAction = "none";  // 冻结页面滚动
      dragStart(row, idx, showMain, startY);
      row.setPointerCapture(e.pointerId);
      if (navigator.vibrate) navigator.vibrate(15);
    }, 480);
  });
  // 拖动中阻止浏览器把手势判定为列表滚动(否则 pointercancel 中断拖动)
  row.addEventListener("touchmove", (e) => { if (mode === "drag") e.preventDefault(); }, { passive: false });
  row.addEventListener("pointermove", (e) => {
    if (!down && !mode) return;
    const mx = e.clientX - startX, my = e.clientY - startY;
    if (!mode) {
      if (e.pointerType === "mouse") {
        if (Math.abs(my) > 6) {                  // 鼠标按住竖向移动 -> 拖动排序
          mode = "drag";
          dragStart(row, idx, showMain, e.clientY);
          row.setPointerCapture(e.pointerId);
          dragMove(e.clientY);
        }
        return;
      }
      if (!lpTimer) return;
      if (Math.abs(my) > 12 && Math.abs(my) > Math.abs(mx)) { clearTimeout(lpTimer); lpTimer = null; return; } // 交给滚动
      if (mx < -14 && Math.abs(mx) > Math.abs(my) * 1.6) {  // 左滑
        clearTimeout(lpTimer); lpTimer = null;
        mode = "swipe";
        row.setPointerCapture(e.pointerId);
        row.style.transition = "none";
      } else if (Math.abs(mx) > 12) { clearTimeout(lpTimer); lpTimer = null; }
      return;
    }
    if (mode === "swipe") {
      dx = Math.min(0, mx);
      row.style.transform = "translateX(" + dx + "px)";
      row.style.opacity = String(Math.max(0.3, 1 + dx / 200));
    } else if (mode === "drag") {
      dragMove(e.clientY);
    }
  });
  const finish = (e) => {
    down = false;
    clearTimeout(lpTimer); lpTimer = null;
    if (mode === "swipe") {
      row.style.transition = "transform .2s, opacity .2s";
      if (dx < -80) {
        row.style.transform = "translateX(-100%)"; row.style.opacity = "0";
        setTimeout(() => removeSwiped(q0, s0, showMain), 180);
      } else {
        row.style.transform = ""; row.style.opacity = "";
      }
    } else if (mode === "drag") {
      plDragged = true;
      dragEnd();
    } else {
      // 轻点: 交给 click
    }
    mode = null;
    document.body.style.touchAction = "";
  };
  row.addEventListener("pointerup", finish);
  row.addEventListener("pointercancel", finish);
}

// 拖拽排序: 悬浮跟手 + 指示线 + 松手数据驱动落位
const drag = { active: false, row: null, ghost: null, line: null, from: 0, main: false, oy: 0, target: -1, pid: -1 };
function dragStart(row, idx, showMain, clientY) {
  drag.active = true;
  drag.row = row;
  drag.from = idx;
  drag.main = !!showMain;
  drag.oy = clientY - row.getBoundingClientRect().top;
  drag.target = idx;
  // ghost 挂进滚动容器内用文档坐标定位: 避免 WebView2 高DPI 下 fixed 坐标系错位
  const box = $("pl-list");
  const r = row.getBoundingClientRect();
  const br = box.getBoundingClientRect();
  const g = row.cloneNode(true);
  g.classList.remove("pl-row", "playing", "dragging");
  g.classList.add("pl-ghost");
  g.style.left = (r.left - br.left + box.scrollLeft) + "px";
  g.style.width = r.width + "px";
  g.style.top = (r.top - br.top + box.scrollTop) + "px";
  box.appendChild(g);
  drag.ghost = g;
  // 独立指示线层级高于悬浮卡片, 避免红线被 ghost 背景覆盖
  const line = document.createElement("div");
  line.className = "pl-drop-line";
  box.appendChild(line);
  drag.line = line;
  row.classList.add("dragging");
  dragMove(clientY);  // 起拖立即显示指示线
}
function dragMove(clientY) {
  if (!drag.active) return;
  const box = $("pl-list");
  const all = [...box.querySelectorAll(".pl-row")];   // 含被拖行(占位), 用于命中与画线
  const rows = all.filter((r) => r !== drag.row);     // 排除被拖行, 用于换算插入下标
  const br = box.getBoundingClientRect();
  drag.ghost.style.top = (clientY - drag.oy - br.top + box.scrollTop) + "px";
  if (clientY < br.top + 40) box.scrollTop -= 10;
  else if (clientY > br.bottom - 40) box.scrollTop += 10;
  all.forEach((r) => r.classList.remove("drop-above", "drop-below"));
  let target = rows.length, lineRow = null, below = true;
  for (let i = 0; i < all.length; i++) {
    const r = all[i];
    const rect = r.getBoundingClientRect();
    if (clientY < rect.bottom) {
      const upper = clientY < rect.top + rect.height / 2;
      lineRow = r; below = !upper;
      // 被拖行占位自身: 上/下半都对应它原槽位; 其它行: 上半=该行前, 下半=该行后
      target = r === drag.row ? i : rows.indexOf(r) + (upper ? 0 : 1);
      break;
    }
  }
  drag.target = target;
  if (lineRow) lineRow.classList.add(below ? "drop-below" : "drop-above");
  else if (all.length) all[all.length - 1].classList.add("drop-below");
  const anchor = lineRow || all[all.length - 1];
  if (anchor && drag.line) {
    const ar = anchor.getBoundingClientRect();
    const edge = lineRow ? (below ? ar.bottom : ar.top) : ar.bottom;
    // 与 ghost 一样使用滚动容器文档坐标, 红线居中落在插入边界上
    drag.line.style.top = (edge - br.top + box.scrollTop - 1) + "px";
    drag.line.style.display = "block";
  } else if (drag.line) {
    drag.line.style.display = "none";
  }
}
function dragEnd() {
  if (!drag.active) return;
  drag.active = false;
  const { row, ghost, line, from, main, target } = drag;
  drag.row = null; drag.ghost = null; drag.line = null;
  if (ghost) ghost.remove();
  if (line) line.remove();
  document.querySelectorAll(".pl-row").forEach((r) => r.classList.remove("drop-above", "drop-below", "dragging"));
  const q = main ? state.queue : aq();
  // target 即"排除被拖行"序列中的插入下标, 直接数据驱动落位
  if (target >= 0 && target !== from && from < q.length) {
    roomIntent("queue_reorder", { from: from, target: target, main: !!main },
               () => applyQueueReorder(from, target, main));
  }
  renderQueue();
}

// ---------------- 长按上下文菜单(搜索结果行) ----------------
let ctxSong = null;
// 共享菜单挂载点: 全屏时必须在全屏元素内才可见, 否则回到 body;
// 投币菜单曾把节点移入全屏元素, 所有菜单打开前都必须纠正挂载位置
function ensureCtxMount() {
  const menu = $("ctx-menu");
  const host = document.fullscreenElement || document.body;
  if (menu.parentElement !== host) host.appendChild(menu);
  return menu;
}
function openCtxMenu(s, opts) {
  ctxSong = s;
  const menu = ensureCtxMount();
  menu.innerHTML = "";
  const items = [
    { t: "▶ 立即播放", fn: () => {
        if (opts.onPlay) { opts.onPlay(s); return; }
        if (s.source === "douyin" && !window.WatchRoom?.active) {
          playFeed(s, (opts.songs && opts.songs.length) ? opts.songs : [s], true);
          dyPlOpen(s);
          return;
        }
        playNow(s, opts.songs);
      } },
    { t: "＋ 加入播放列表", fn: () => addToQueue(s) },
    { t: "★ 收藏到歌单", fn: () => collectSong(s) },
    { t: "⬇ 下载", fn: () => downloadSong(s) },
  ];
  if (s && s.source === "bilibili") {
    items.push({ t: "👤 查看 UP 主主页", fn: () => openUpSpace({ bvid: s.id, mid: s.extra && s.extra.mid, name: s.artist }) });
  }
  if (opts.playlist) items.push({ t: "⇓ 从此处全部加入", fn: () => $("add-all") && $("add-all").click() });
  if (opts.local && opts.pid) items.push({ t: "✕ 从本歌单移除", fn: () => removeCollected(opts.pid, s), danger: true });
  if (opts.cloudPlaylist) items.push({ t: "✕ 从该云歌单移除", fn: () => removeCloudSong(opts.cloudPlaylist, s), danger: true });
  if (opts.biliHistory) items.push({ t: "✕ 删除该条历史记录", fn: () => deleteBiliHistoryItem(s, opts.cardEl), danger: true });
  items.forEach((it) => {
    const d = document.createElement("div");
    d.className = "ctx-item" + (it.danger ? " danger" : "");
    d.textContent = it.t;
    d.addEventListener("click", () => { hideCtx(); it.fn(); });
    menu.appendChild(d);
  });
  menu.classList.remove("hidden");
  const r = lastTouchPos;
  menu.style.left = Math.min(r.x, innerWidth - 190) + "px";
  menu.style.top = Math.max(10, r.y - menu.offsetHeight - 8) + "px";
}
function hideCtx() {
  const menu = $("ctx-menu");
  menu.classList.add("hidden");
  ctxSong = null;
  // 关闭菜单时把可能残留在全屏元素内的共享菜单归还 body
  if (!document.fullscreenElement && menu.parentElement !== document.body)
    document.body.appendChild(menu);
}
document.addEventListener("pointerdown", (e) => {
  if (!e.target.closest("#ctx-menu")) hideCtx();
}, true);
let lastTouchPos = { x: innerWidth / 2, y: innerHeight / 2 };
document.addEventListener("pointermove", (e) => { lastTouchPos = { x: e.clientX, y: e.clientY }; }, { passive: true });
document.addEventListener("pointerdown", (e) => { lastTouchPos = { x: e.clientX, y: e.clientY }; }, { passive: true });

// 长按检测: 500ms 静止
function bindLongPress(el, fn) {
  let timer = null, sx = 0, sy = 0;
  el.addEventListener("pointerdown", (e) => {
    if (e.pointerType === "mouse") {
      // 鼠标右键也弹菜单
      return;
    }
    sx = e.clientX; sy = e.clientY;
    timer = setTimeout(() => { timer = null; fn(); }, 550);
  });
  el.addEventListener("pointermove", (e) => {
    if (timer && (Math.abs(e.clientX - sx) > 10 || Math.abs(e.clientY - sy) > 10)) {
      clearTimeout(timer); timer = null;
    }
  });
  el.addEventListener("pointerup", () => { if (timer) { clearTimeout(timer); timer = null; } });
  el.addEventListener("contextmenu", (e) => { e.preventDefault(); fn(); });
}

// ---------------- 播放条 ----------------
$("btn-play").addEventListener("click", () => {
  if (window.BiliLive && window.BiliLive.isActive && window.BiliLive.isActive()) {
    window.BiliLive.togglePlay();
    return;
  }
  if (window.WatchRoom && WatchRoom.active && WatchRoom.toggle()) return;
  if (!audio.src) { if (aq().length) playAt(Math.max(0, state.index)); return; }
  roomIntent(audio.paused ? "play" : "pause", {}, () => {
    audio.paused ? audio.play() : audio.pause();
  });
});
$("btn-prev").addEventListener("click", () => roomIntent("prev", {}, prev));
$("btn-next").addEventListener("click", () => roomIntent("next", {}, next));
$("btn-audio-quality")?.addEventListener("click", (e) => {
  e.stopPropagation();
  openAudioQualityMenu(e.currentTarget);
});
$("btn-mode").addEventListener("click", () => {
  const order = ["loop", "single", "order", "shuffle"];
  const nextMode = order[(order.indexOf(state.mode) + 1) % order.length];
  roomIntent("set_mode", { mode: nextMode }, () => {
    state.mode = nextMode;
    $("btn-mode").innerHTML = MODES[state.mode].icon;
    $("btn-mode").title = MODES[state.mode].name;
    toast(MODES[state.mode].name);
  });
});

audio.addEventListener("play", () => { state.playing = true; setPlayIcon(true); desktopPush(true); mediaUpdateState(); mediaUpdatePosition(); });
audio.addEventListener("pause", () => { state.playing = false; setPlayIcon(false); savePos(); desktopPush(true); mediaUpdateState(); mediaUpdatePosition(); });
audio.addEventListener("waiting", () => { if (Listen.active) roomSetStatus("buffering", "media_waiting", true); });
audio.addEventListener("playing", () => {
  if (Listen.active && !roomApplying()) {
    const c = roomClock();
    if (c && (c.status === "buffering" || c.status === "reconnecting" || c.status === "preparing"))
      roomSetStatus("playing", "media_playing", true);
  }
});
audio.addEventListener("canplay", () => {
  if (Listen.active && !roomApplying()) {
    const c = roomClock();
    if (c && c.status === "preparing") roomSetStatus(c.playing ? "playing" : "paused", "media_ready", true);
  }
});
audio.addEventListener("loadedmetadata", () => {
  mediaUpdatePosition();
  if (roomActive() || roomApplying()) return;
  const t = parseFloat(audio.dataset.resume || "0");
  if (t > 0.5 && audio.duration && t < audio.duration - 1) {
    audio.currentTime = t;
    audio.dataset.resume = "";
    if (!seekDrag.on) {
      $("t-cur").textContent = fmt(audio.currentTime);
      $("t-dur").textContent = fmt(audio.duration);
      $("seek-fill").style.width = (audio.duration ? (audio.currentTime / audio.duration * 100) : 0) + "%";
    }
  }
});
audio.addEventListener("timeupdate", () => {
  if (window.BiliLive && window.BiliLive.isActive && window.BiliLive.isActive()) return;
  const c = roomClock();
  mediaUpdatePosition();
  if (c) {
    const d = c.duration || audio.duration || 0;
    const t = Math.min(c.pos, d || c.pos);
    if (!seekDrag.on) {
      $("t-cur").textContent = fmt(t);
      $("t-dur").textContent = fmt(d);
      $("seek-fill").style.width = (d ? (t / d * 100) : 0) + "%";
    }
    syncLyric();
    syncLoSeek();
    desktopPush(false);
    return;
  }
  if (seekDrag.on) return;
  const d = audio.duration || 0;
  $("t-cur").textContent = fmt(audio.currentTime);
  $("t-dur").textContent = fmt(d);
  $("seek-fill").style.width = (d ? (audio.currentTime / d * 100) : 0) + "%";
  syncLyric();
  syncLoSeek();
  desktopPush(false);
  // 每 5 秒记录一次播放进度
  const now = Date.now();
  if (d && audio.currentTime > 3 && now - lastPosSave > 5000) {
    lastPosSave = now;
    settings.pos = { key: audio.dataset.key, time: audio.currentTime };
    saveSettings();
  }
});
audio.addEventListener("seeked", () => {
  desktopPush(true);
  mediaUpdatePosition();
  reportBiliHistory({ force: true });
});
// B站观看进度上报(默认开启计入 B站历史记录; 开启「允许匿名观看哔哩哔哩视频」后跳过)
const biliHistSync = { key: "", at: 0, sec: -1, earlyDone: false, inflight: false };
function reportBiliHistory(opts) {
  if (settings.biliAnonymous) return;
  const o = opts || {};
  const s = o.song || curSong();
  if (!s || s.source !== "bilibili") return;
  const key = songKey(s);
  const now = Date.now();
  const finished = !!o.finished;
  const started = !!o.started;
  const force = !!o.force;
  const rawPos = o.pos != null ? Number(o.pos) : (finished ? (audio.duration || audio.currentTime) : audio.currentTime);
  const sec = Math.max(0, Math.floor(rawPos || 0));
  if (!finished && !started && !force) {
    // 刚开播时 3 秒补报一次真实进度, 之后每 15 秒上报一次
    const needEarly = biliHistSync.key === key && !biliHistSync.earlyDone && sec >= 3;
    if (!needEarly && biliHistSync.key === key && now - biliHistSync.at < 15000) return;
    if (needEarly) biliHistSync.earlyDone = true;
  } else if (!finished && !started) {
    if (biliHistSync.key === key && biliHistSync.sec === sec && now - biliHistSync.at < 2500) return;
  }
  if (biliHistSync.inflight && !finished && !o.song) return;
  if (biliHistSync.key !== key) biliHistSync.earlyDone = sec >= 3;
  biliHistSync.key = key;
  biliHistSync.at = now;
  biliHistSync.sec = sec;
  biliHistSync.inflight = true;
  fetch("/api/bili/history/report", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      id: s.id, extra: s.extra || {},
      progress: started ? Math.max(1, sec) : sec,
      finished, started,
    }),
    keepalive: !!(finished || o.song),
  }).catch(() => {}).finally(() => { biliHistSync.inflight = false; });
}
audio.addEventListener("playing", () => {
  const s = curSong();
  if (!s || s.source !== "bilibili") return;
  const key = songKey(s);
  reportBiliHistory({ started: biliHistSync.key !== key, force: biliHistSync.key !== key });
});
audio.addEventListener("timeupdate", () => {
  if (!audio.paused) reportBiliHistory({});
});
audio.addEventListener("pause", () => {
  if (audio.currentTime >= 1) reportBiliHistory({ force: true });
});
audio.addEventListener("ended", () => {
  reportBiliHistory({ finished: true, force: true });
});
audio.addEventListener("ratechange", () => { desktopPush(true); mediaUpdatePosition(); });
audio.addEventListener("ended", async () => {
  if (roomActive()) {
    if (window.Listen.role === "host" && typeof window.Listen.hostAdvance === "function") {
      if (window.MusicHubPlayer.setStatus) window.MusicHubPlayer.setStatus("ended", "media_ended", false);
      window.Listen.hostAdvance();
    }
    return;
  }
  settings.pos = null;  // 播完不再恢复
  if (state.mode === "single") { audio.currentTime = 0; audio.play(); return; }
  if (state.feedMode && biliFeedCtx && state.index >= aq().length - 1) {
    await extendBiliRecForPlayback();
  }
  let i = nextIndex(1);
  if (i < 0 && state.feedMode && state.source === "douyin") {
    await extendDouyinForPlayback();
    i = nextIndex(1);
  }
  if (i >= 0) { playAt(i); saveQueue(); }
});
let skipGuard = 0;
audio.addEventListener("error", () => {
  if (!audio.src || roomActive()) return;
  const s = curSong();
  const restricted = s && (s.source === "netease" || s.source === "qq") &&
    s.extra && s.extra.vip;
  toast(restricted
    ? "「" + s.title + "」需要 VIP 或付费权限，当前非会员无法播放，已跳过"
    : "「" + (s ? s.title : "") + "」播放失败，已跳过", restricted ? 5000 : 2200);
  // 防止全部失败时死循环
  const now = Date.now();
  if (now - skipGuard < 1500) { skipGuard = now; return; }
  skipGuard = now;
  const version = playVersion, queue = aq();
  clearTimeout(skipTimer);
  skipTimer = setTimeout(() => {
    skipTimer = null;
    if (version !== playVersion || aq() !== queue || curSong() !== s) return;
    const i = nextIndex(1);
    if (i >= 0 && i !== state.index) playAt(i);
  }, 600);
});

// 进度条拖动 (Pointer Events, 鼠标/触摸统一)
const seekBar = $("seek-bar");
const seekDrag = { on: false, pid: null };
function roomSeekDur() { const c = roomClock(); return (c && c.duration) || 0; }
function seekFromEvent(e) {
  const r = seekBar.getBoundingClientRect();
  const x = Math.min(Math.max(e.clientX - r.left, 0), r.width);
  const ratio = r.width ? x / r.width : 0;
  const d = roomActive() ? roomSeekDur() : (audio.duration || 0);
  $("seek-fill").style.width = ratio * 100 + "%";
  $("t-cur").textContent = fmt(ratio * d);
  const tip = $("seek-tip");
  tip.textContent = fmt(ratio * d);
  tip.style.left = x + "px";
  tip.classList.add("show");
  return ratio;
}
seekBar.addEventListener("pointerdown", (e) => {
  if (window.BiliLive && window.BiliLive.isActive && window.BiliLive.isActive()) return;
  if (!audio.duration && !roomSeekDur()) return;
  seekDrag.on = true;
  seekDrag.pid = e.pointerId;
  seekBar.setPointerCapture(e.pointerId);
  seekBar.classList.add("dragging");
  seekDrag.ratio = seekFromEvent(e);
});
seekBar.addEventListener("pointermove", (e) => {
  if (seekDrag.on) seekDrag.ratio = seekFromEvent(e);
});
seekBar.addEventListener("pointerup", (e) => {
  if (!seekDrag.on) return;
  seekDrag.on = false;
  seekBar.classList.remove("dragging");
  $("seek-tip").classList.remove("show");
  const d = roomActive() ? roomSeekDur() : (audio.duration || 0);
  if (!d) return;
  const t = clampSeek(seekDrag.ratio * d, d);
  roomIntent("seek", { time: t }, () => { audio.currentTime = t; });
});
seekBar.addEventListener("pointercancel", () => {
  seekDrag.on = false;
  seekBar.classList.remove("dragging");
  $("seek-tip").classList.remove("show");
});

// 音量
function positionVolPop() {
  const pop = $("vol-pop"), btn = $("btn-vol");
  if (!pop || !btn || pop.classList.contains("hidden")) return;
  const br = btn.getBoundingClientRect();
  const pw = pop.offsetWidth || 44;
  const ph = pop.offsetHeight || 150;
  const left = Math.min(Math.max(8, br.left + br.width / 2 - pw / 2), window.innerWidth - pw - 8);
  const top = Math.max(8, br.top - ph - 10);
  pop.style.left = Math.round(left) + "px";
  pop.style.top = Math.round(top) + "px";
  pop.style.right = "auto";
  pop.style.bottom = "auto";
}
$("btn-vol").addEventListener("click", (e) => {
  e.stopPropagation();
  const pop = $("vol-pop");
  pop.classList.toggle("hidden");
  if (!pop.classList.contains("hidden")) positionVolPop();
});
window.addEventListener("resize", positionVolPop);
document.addEventListener("pointerdown", (e) => {
  if (!e.target.closest("#vol-pop") && !e.target.closest("#btn-vol")) $("vol-pop").classList.add("hidden");
});
const volTrack = $("vol-track");
let volDrag = false;
function volFromEvent(e) {
  const r = volTrack.getBoundingClientRect();
  const y = Math.min(Math.max(r.bottom - e.clientY, 0), r.height);
  const v = r.height ? y / r.height : 0;
  audio.volume = v;
  audio.muted = false;
  $("vol-fill").style.height = v * 100 + "%";
  $("vol-val").textContent = Math.round(v * 100);
  settings.volume = v;
  saveSettings();
}
volTrack.addEventListener("pointerdown", (e) => {
  volDrag = true;
  volTrack.setPointerCapture(e.pointerId);
  volFromEvent(e);
});
volTrack.addEventListener("pointermove", (e) => { if (volDrag) volFromEvent(e); });
volTrack.addEventListener("pointerup", () => { volDrag = false; });

// ---------------- 侧栏 ----------------
function clearSrcPlActive() {
  document.querySelectorAll(".src-pl").forEach((x) => x.classList.remove("active"));
}
// 音源默认空状态: 显示当前音源 logo
function srcEmptyHtml() {
  return '<div class="empty-ic src-logo-lg">' + (SRC_LOGO[state.source] || "🎵") + "</div>";
}
// 历史记录从侧栏图标独立进入，保留上次浏览的 B 站栏目。
const BILI_MODE_LABEL = { feed: "个性推荐", hot: "热门", short: "短视频", bangumi: "番剧", live: "直播" };
const BILI_MODES = Object.keys(BILI_MODE_LABEL);
let biliRecMode = "feed";
let recPage = 0, recEnd = false, recLoading = false, recSongs = [];
let biliHistCursor = { max: 0, view_at: 0, business: "" };
let biliBgPage = 0, biliBgEnd = false, biliBgLoading = false, biliBgSeasons = [];

function syncBiliSubmenu(show) {
  const bar = $("bili-tabs");
  if (!bar) return;
  bar.classList.toggle("hidden", !show);
  if (!show) return;
  bar.querySelectorAll(".bili-tab").forEach((btn) => {
    const on = btn.dataset.biliMode === biliRecMode;
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-selected", on ? "true" : "false");
    if (on) btn.scrollIntoView({ inline: "nearest", block: "nearest", behavior: "smooth" });
  });
  const ref = $("bili-tab-refresh");
  if (ref) ref.textContent = (biliRecMode === "bangumi" || biliRecMode === "live") ? "↻ 刷新" : "↻ 换一批";
}
function recCardEl(s) {
  const card = document.createElement("div");
  card.className = "vg-card";
  const ex = s.extra || {};
  // B站官方风格图标: 播放量为圆角三角, 点赞为拇指
  const icPlay = '<svg viewBox="0 0 16 16" fill="currentColor"><path d="M4.5 3.05v9.9a.5.5 0 0 0 .76.42l8.3-4.95a.5.5 0 0 0 0-.84l-8.3-4.95a.5.5 0 0 0-.76.42z"/></svg>';
  const icLike = '<svg viewBox="2 2 20 20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M7 10v11H4a1 1 0 0 1-1-1v-9a1 1 0 0 1 1-1h3Zm0 0 4.2-7a2 2 0 0 1 3.7 1.3L13.8 9H19a2 2 0 0 1 2 2.4l-1.3 7A2 2 0 0 1 17.8 20H7"/></svg>';
  const artistHtml = s.artist
    ? '<span class="vg-up" title="查看 UP 主主页">' + esc(s.artist) + "</span>"
    : "";
  const sub = artistHtml +
    (ex.view != null ? ' <span class="vg-stat">' + icPlay + fmtCount(ex.view) + "</span>" : "") +
    (ex.like != null ? ' <span class="vg-stat">' + icLike + fmtCount(ex.like) + "</span>" : "");
  const isBiliHist = !!(state.view && state.view.type === "bili_history");
  card.innerHTML =
    '<div class="vg-cover">' +
    (s.cover ? '<img loading="lazy" src="' + esc(coverSrc(s)) + '" onerror="this.parentNode.innerHTML=\'♪\'">' : "♪") +
    (s.duration ? '<span class="vg-dur">' + fmt(s.duration) + "</span>" : "") +
    (isBiliHist ? '<button type="button" class="vg-del-btn" title="删除该条历史记录" aria-label="删除该条历史记录">✕</button>' : "") +
    "</div>" +
    '<div class="vg-title">' + esc(s.title) + "</div>" +
    '<div class="vg-sub">' + sub + "</div>";
  const delBtn = card.querySelector(".vg-del-btn");
  if (delBtn) {
    delBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      hideCardPlayer();
      deleteBiliHistoryItem(s, card);
    });
  }
  const upEl = card.querySelector(".vg-up");
  if (upEl) {
    upEl.addEventListener("click", (e) => {
      e.stopPropagation();
      hideCardPlayer();
      openUpSpace({ bvid: s.id, mid: ex.mid, name: s.artist });
    });
  }
  card.addEventListener("click", () => {
    hideCardPlayer();
    const watching = window.WatchRoom && WatchRoom.active;
    const ctx = (state.view && state.view.type === "bili_rec")
      ? { mode: state.view.mode || biliRecMode || "feed", page: recPage || 1, ended: !!recEnd }
      : null;
    playNow(s, recSongs, ctx);
    // 一起看需要等选片确认后再打开，避免先弹出上一条视频。
    if (!watching) openLyric();
  });
  bindLongPress(card, () => openCtxMenu(s, {
    songs: recSongs,
    biliHistory: !!(state.view && state.view.type === "bili_history"),
    cardEl: card,
  }));
  bindCardHover(card, s);
  return card;
}
const BILI_FEED_CACHE_TTL = 15 * 60 * 1000;  // 个性推荐、短视频暂存 15 分钟
const biliFeedCache = {};  // mode("feed"|"short") -> { songs, page, ended, at, scrollTop }

function isCachedBiliMode(mode) {
  return mode === "feed" || mode === "short";
}
function syncBiliFeedCache(mode, resetTimestamp) {
  if (!isCachedBiliMode(mode) || !recSongs.length) return;
  const prev = biliFeedCache[mode];
  biliFeedCache[mode] = {
    songs: recSongs.slice(),
    page: recPage || 1,
    ended: !!recEnd,
    at: resetTimestamp || !prev ? Date.now() : prev.at,
    scrollTop: resetTimestamp ? 0 : ($("content") ? $("content").scrollTop : 0),
  };
}
function saveCurrentBiliFeedScroll() {
  if (state.view && state.view.type === "bili_rec" && isCachedBiliMode(state.view.mode)) {
    const c = biliFeedCache[state.view.mode];
    if (c && $("content")) c.scrollTop = $("content").scrollTop;
  }
}

async function loadMoreRec() {
  if (recLoading || recEnd) return;
  const view = state.view;
  if (!view || view.type !== "bili_rec") return;
  const mode = view.mode || biliRecMode || "feed";
  recLoading = true;
  try {
    const j = await api("/api/bili/recommend?limit=20&pn=" + (recPage + 1) + "&mode=" + encodeURIComponent(mode));
    if (state.view !== view) { recLoading = false; return; }
    const seen = new Set(recSongs.map(songKey));
    const songs = (j.songs || []).filter((s) => !seen.has(songKey(s)));
    if (songs.length) {
      recPage++;
      const grid = $("list").querySelector(".video-grid");
      if (grid) {
        for (const s of songs) { recSongs.push(s); grid.appendChild(recCardEl(s)); }
        // 最多同时显示 200 个推荐, 超出时删除最早进入列表的项(若第 0 项正在播放则删除其下一条)
        trimBiliRecView(grid, BILI_LIST_MAX);
      }
      syncBiliFeedCache(mode, false);
      // 若当前正播放同一推荐模式, 同步把新加载的视频追加到播放列表末尾(同样最多 200 条)
      if (state.feedMode && biliFeedCtx && biliFeedCtx.mode === mode && curSong()?.source === "bilibili") {
        biliFeedCtx.page = Math.max(biliFeedCtx.page || 1, recPage);
        const qSeen = new Set(state.feedQueue.map(songKey));
        for (const s of songs) {
          if (!qSeen.has(songKey(s))) state.feedQueue.push(s);
        }
        trimFeedQueue(BILI_LIST_MAX);
        renderQueue();
      }
    }
    if (!(j.songs || []).length || j.no_more) recEnd = true;
  } catch (e) { recEnd = true; }
  recLoading = false;
}

async function loadMoreBiliHistory() {
  if (recLoading || recEnd) return;
  const view = state.view;
  if (!view || view.type !== "bili_history") return;
  if (!biliHistCursor.max || !biliHistCursor.view_at) { recEnd = true; return; }
  recLoading = true;
  try {
    const q = new URLSearchParams({
      limit: "30",
      max: String(biliHistCursor.max),
      view_at: String(biliHistCursor.view_at),
      business: biliHistCursor.business || "",
    });
    const j = await api("/api/bili/history?" + q.toString());
    if (state.view !== view) { recLoading = false; return; }
    const seen = new Set(recSongs.map(songKey));
    const songs = (j.songs || []).filter((s) => !seen.has(songKey(s)));
    if (j.cursor) biliHistCursor = j.cursor;
    if (songs.length) {
      const grid = $("list").querySelector(".video-grid");
      if (grid) {
        for (const s of songs) { recSongs.push(s); grid.appendChild(recCardEl(s)); }
      }
    }
    if (!songs.length || !j.has_more) recEnd = true;
  } catch (e) { recEnd = true; }
  recLoading = false;
}

let biliHistPaused = false;
async function deleteBiliHistoryItem(s, cardEl) {
  if (!s) return;
  const ex = s.extra || {};
  try {
    const r = await fetch("/api/bili/history/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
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
    recSongs = recSongs.filter((x) => songKey(x) !== k);
    if (cardEl && cardEl.parentNode) cardEl.remove();
    toast("已删除该条历史记录");
    if (!recSongs.length && state.view && state.view.type === "bili_history") {
      showEmpty(srcEmptyHtml() + "<p>暂无观看历史</p>");
    }
  } catch (e) {
    toast("删除失败：" + e);
  }
}

async function clearAllBiliHistory() {
  const ok = window.MusicHubControls?.confirm
    ? await window.MusicHubControls.confirm("确定要清空全部哔哩哔哩观看历史吗？该操作不可恢复。", {
      title: "清空历史记录", okText: "确认清空", cancelText: "取消", danger: true,
    })
    : window.confirm("确定要清空全部哔哩哔哩观看历史吗？");
  if (!ok) return;
  try {
    const r = await fetch("/api/bili/history/clear", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
    });
    const j = await r.json();
    if (!j || !j.ok) { toast((j && j.error) || "清空失败"); return; }
    recSongs = [];
    recEnd = true;
    showEmpty(srcEmptyHtml() + "<p>已清空全部观看历史</p>");
    toast("已清空哔哩哔哩观看历史");
  } catch (e) {
    toast("清空失败：" + e);
  }
}

async function toggleBiliHistoryPause(btn) {
  const next = !biliHistPaused;
  if (btn) btn.disabled = true;
  try {
    const r = await fetch("/api/bili/history/shadow", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ paused: next }),
    });
    const j = await r.json();
    if (!j || !j.ok) { toast((j && j.error) || "操作失败"); return; }
    biliHistPaused = !!j.paused;
    if (btn) {
      btn.textContent = biliHistPaused ? "▶ 恢复记录" : "⏸ 暂停记录";
      btn.classList.toggle("active", biliHistPaused);
    }
    toast(biliHistPaused ? "已暂停记录 B 站观看历史" : "已恢复记录 B 站观看历史");
  } catch (e) {
    toast("操作失败：" + e);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function showBiliHistory() {
  saveCurrentBiliFeedScroll();
  setCrumb(
    '哔哩哔哩 · 历史记录' +
    '<button type="button" class="crumb-refresh" id="bili-history-refresh">↻ 刷新</button>' +
    '<button type="button" class="crumb-refresh" id="bili-history-pause">⏸ 暂停记录</button>' +
    '<button type="button" class="crumb-refresh danger" id="bili-history-clear">🗑 清空历史</button>'
  );
  $("bili-history-refresh").addEventListener("click", showBiliHistory);
  const pauseBtn = $("bili-history-pause");
  if (pauseBtn) pauseBtn.addEventListener("click", () => toggleBiliHistoryPause(pauseBtn));
  const clearBtn = $("bili-history-clear");
  if (clearBtn) clearBtn.addEventListener("click", clearAllBiliHistory);
  const view = state.view = { type: "bili_history" };
  showEmpty('<div class="loading">历史记录加载中…</div>');
  $("content").scrollTop = 0;
  recPage = 0; recEnd = false; recLoading = false; recSongs = [];
  biliHistCursor = { max: 0, view_at: 0, business: "" };
  api("/api/bili/history/shadow").then((st) => {
    if (state.view !== view || !st || !st.ok) return;
    biliHistPaused = !!st.paused;
    const pb = $("bili-history-pause");
    if (pb) {
      pb.textContent = biliHistPaused ? "▶ 恢复记录" : "⏸ 暂停记录";
      pb.classList.toggle("active", biliHistPaused);
    }
  }).catch(() => {});
  try {
    const j = await api("/api/bili/history?limit=30");
    if (state.view !== view) return;
    const songs = j.songs || [];
    if (j.cursor) biliHistCursor = j.cursor;
    if (!j.has_more) recEnd = true;
    if (!songs.length) {
      showEmpty(srcEmptyHtml() + "<p>" + esc(j.error || "暂无观看历史，请先登录哔哩哔哩") + "</p>");
      return;
    }
    recSongs = songs.slice();
    $("empty").classList.add("hidden");
    const list = $("list");
    list.innerHTML = "";
    const grid = document.createElement("div");
    grid.className = "video-grid";
    for (const s of songs) grid.appendChild(recCardEl(s));
    list.appendChild(grid);
  } catch (e) {
    if (state.view === view) showEmpty(srcEmptyHtml() + "<p>历史记录加载失败</p>");
  }
}

function biliBangumiCardEl(season, view, opts) {
  const card = document.createElement("button");
  card.type = "button";
  card.className = "bangumi-button bangumi-card";
  if (season.cover) {
    const img = document.createElement("img");
    img.alt = "";
    img.loading = "lazy";
    img.src = coverSrc({ source: "bilibili", cover: season.cover });
    card.append(img);
  }
  const title = document.createElement("strong");
  title.className = "bangumi-title";
  title.textContent = season.title || "番剧";
  const prog = document.createElement("small");
  prog.className = "bangumi-progress";
  prog.textContent = season.progress || "";
  card.append(title, prog);
  card.onclick = () => openBiliBangumiEpisodes(season, view, opts);
  return card;
}

async function openBiliBangumiEpisodes(season, parentView, opts) {
  const view = state.view = { type: "bili_bangumi_ep", seasonId: season.id };
  const list = $("list");
  $("empty").classList.add("hidden");
  list.innerHTML = '<div class="loading">剧集加载中…</div>';
  $("content").scrollTop = 0;
  try {
    const j = await api("/api/bili/bangumi/episodes?season=" + encodeURIComponent(season.id));
    if (state.view !== view) return;
    if (j.error) throw new Error(j.error);
    const episodes = j.songs || [];
    const header = document.createElement("div");
    header.className = "bangumi-toolbar";
    const back = document.createElement("button");
    back.type = "button";
    back.className = "bangumi-button";
    back.textContent = (opts && opts.backLabel) || "← 返回番剧列表";
    back.onclick = () => (opts && opts.onBack ? opts.onBack() : showBiliBangumi());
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
        if (window.WatchRoom?.beforePlay(ep, episodes, true)) return;
        playFeed(ep, episodes, true);
        if (!lyricOpen) openLyric();
      };
      grid.append(btn);
    });
    if (!episodes.length) {
      const emp = document.createElement("div");
      emp.className = "loading";
      emp.textContent = "暂无可播放剧集";
      grid.append(emp);
    }
    list.replaceChildren(header, grid);
  } catch (e) {
    if (state.view !== view) return;
    list.innerHTML = '<div class="loading">' + esc(e.message || "加载剧集失败") + "</div>";
  }
}

async function loadMoreBiliBangumi() {
  if (biliBgLoading || biliBgEnd) return;
  const view = state.view;
  if (!view || view.type !== "bili_bangumi") return;
  biliBgLoading = true;
  try {
    const nextPage = biliBgPage + 1;
    const j = await api("/api/bili/bangumi/list?page=" + nextPage + "&pagesize=20");
    if (state.view !== view) { biliBgLoading = false; return; }
    const seen = new Set(biliBgSeasons.map((x) => String(x.id)));
    const fresh = (j.seasons || []).filter((x) => !seen.has(String(x.id)));
    if (fresh.length) {
      biliBgPage = nextPage;
      const grid = $("list").querySelector(".bangumi-grid");
      if (grid) {
        for (const season of fresh) {
          biliBgSeasons.push(season);
          grid.appendChild(biliBangumiCardEl(season, view));
        }
      }
    }
    if (!fresh.length || j.has_more === false) biliBgEnd = true;
  } catch (e) { biliBgEnd = true; }
  biliBgLoading = false;
}

async function showBiliBangumi() {
  biliRecMode = "bangumi";
  setCrumb("");
  syncBiliSubmenu(true);
  const view = state.view = { type: "bili_bangumi" };
  showEmpty('<div class="loading">番剧加载中…</div>');
  $("content").scrollTop = 0;
  biliBgPage = 0; biliBgEnd = false; biliBgLoading = false; biliBgSeasons = [];
  try {
    const j = await api("/api/bili/bangumi/list?page=1&pagesize=20");
    if (state.view !== view) return;
    const seasons = j.seasons || [];
    if (!seasons.length) {
      showEmpty(srcEmptyHtml() + "<p>" + esc(j.error || "暂无番剧内容") + "</p>");
      return;
    }
    biliBgPage = 1;
    biliBgSeasons = seasons.slice();
    if (j.has_more === false) biliBgEnd = true;
    $("empty").classList.add("hidden");
    const list = $("list");
    list.innerHTML = "";
    const grid = document.createElement("div");
    grid.className = "bangumi-grid";
    for (const season of seasons) grid.appendChild(biliBangumiCardEl(season, view));
    list.appendChild(grid);
  } catch (e) {
    showEmpty(srcEmptyHtml() + "<p>番剧加载失败</p>");
  }
}

async function showBiliLive() {
  biliRecMode = "live";
  setCrumb("");
  syncBiliSubmenu(true);
  const view = state.view = { type: "bili_live" };
  $("empty").classList.add("hidden");
  $("content").scrollTop = 0;
  const list = $("list");
  list.innerHTML = "";
  if (window.BiliLive) {
    await window.BiliLive.renderDirectory(list, { platform: "bilibili", mobile: false });
  } else {
    showEmpty(srcEmptyHtml() + "<p>直播模块未加载</p>");
  }
}

async function showDouyuHistory() {
  const view = state.view = { type: "douyu_history" };
  setCrumb('斗鱼直播 · 历史记录<button type="button" class="crumb-refresh hidden" id="douyu-history-clear">清空本机记录</button>');
  $("content").scrollTop = 0;
  showEmpty('<div class="loading">历史记录加载中…</div>');
  try {
    const {rooms, local_count, warning, error} = await api("/api/douyu/live/history");
    if (state.view !== view) return;
    if (error || !Array.isArray(rooms)) throw new Error();
    if (!rooms.length) {
      showEmpty(srcEmptyHtml() + "<p>" + esc(warning || "暂无斗鱼观看记录") + "</p>");
      return;
    }
    if (warning) toast(warning);
    const clear = $("douyu-history-clear");
    clear.classList.toggle("hidden", !local_count);
    clear.onclick = async () => {
      if (!await showConfirm("确定清空本机的斗鱼观看历史？", "清空") || state.view !== view) return;
      try {
        const result = await postJSON("/api/douyu/live/history", {clear: true});
        if (!result.ok) throw new Error();
        if (state.view === view) showDouyuHistory();
      } catch { toast("清空斗鱼观看历史失败"); }
    };
    const grid = document.createElement("div");
    grid.className = "blive-grid";
    for (const room of rooms) {
      const label = room.watched_at ? new Date(room.watched_at * 1000).toLocaleString("zh-CN", {
        month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit",
      }) : "账号历史";
      grid.appendChild(BiliLive.createCard(room, () => BiliLive.openRoom(room, {roomList: rooms}), label));
    }
    $("empty").classList.add("hidden");
    $("list").replaceChildren(grid);
  } catch {
    if (state.view === view) showEmpty(srcEmptyHtml() + "<p>斗鱼历史记录加载失败</p>");
  }
}

async function showDouyuLive(areaId) {
  setCrumb("");
  syncBiliSubmenu(false);
  const view = state.view = { type: "douyu_live" };
  $("empty").classList.add("hidden");
  $("content").scrollTop = 0;
  const list = $("list");
  list.innerHTML = "";
  if (window.BiliLive) {
    await window.BiliLive.renderDirectory(list, {
      platform: "douyu",
      mobile: false,
      areaId: areaId != null ? areaId : undefined,
    });
  } else {
    showEmpty(srcEmptyHtml() + "<p>直播模块未加载</p>");
  }
}

async function showBiliRecommend(mode, forceRefresh) {
  saveCurrentBiliFeedScroll();
  if (mode && BILI_MODE_LABEL[mode]) biliRecMode = mode;
  const activeMode = biliRecMode;
  if (activeMode === "bangumi") return showBiliBangumi();
  if (activeMode === "live") return showBiliLive();
  const label = BILI_MODE_LABEL[activeMode] || "个性推荐";
  setCrumb("");
  syncBiliSubmenu(true);
  const view = state.view = { type: "bili_rec", mode: activeMode };
  const cached = !forceRefresh && isCachedBiliMode(activeMode) ? biliFeedCache[activeMode] : null;
  if (cached && cached.songs.length && (Date.now() - cached.at) < BILI_FEED_CACHE_TTL) {
    recPage = cached.page || 1;
    recEnd = !!cached.ended;
    recLoading = false;
    recSongs = cached.songs.slice();
    $("empty").classList.add("hidden");
    const list = $("list");
    list.innerHTML = "";
    const grid = document.createElement("div");
    grid.className = "video-grid";
    for (const s of recSongs) grid.appendChild(recCardEl(s));
    list.appendChild(grid);
    $("content").scrollTop = cached.scrollTop || 0;
    return;
  }
  showEmpty('<div class="loading">' + esc(label) + '加载中…</div>');
  $("content").scrollTop = 0;
  recPage = 0; recEnd = false; recLoading = false; recSongs = [];
  try {
    const j = await api("/api/bili/recommend?limit=20&pn=1&mode=" + encodeURIComponent(activeMode));
    if (state.view !== view) return;
    const songs = j.songs || [];
    if (!songs.length) {
      showEmpty(srcEmptyHtml() + (j.error ? '<p>' + esc(j.error) + '</p>' : '<p>暂无内容，请点击换一批重试</p>'));
      return;
    }
    recPage = 1;
    recSongs = songs.slice();
    if (j.no_more) recEnd = true;
    $("empty").classList.add("hidden");
    const list = $("list");
    list.innerHTML = "";
    const grid = document.createElement("div");
    grid.className = "video-grid";
    for (const s of songs) grid.appendChild(recCardEl(s));
    list.appendChild(grid);
    syncBiliFeedCache(activeMode, true);
  } catch (e) {
    showEmpty(srcEmptyHtml());
  }
}

function stepBiliMode(delta) {
  if (state.source !== "bilibili") return;
  const bar = $("bili-tabs");
  if (!bar || bar.classList.contains("hidden")) return;
  const idx = BILI_MODES.indexOf(biliRecMode);
  const next = idx < 0 ? 0 : idx + delta;
  if (next < 0 || next >= BILI_MODES.length) return;
  showBiliRecommend(BILI_MODES[next]);
}

function isElAtBottom(el, threshold) {
  if (!el) return false;
  // 无滚动条时 scrollHeight <= clientHeight，同样视为已在底部
  return el.scrollTop + el.clientHeight >= el.scrollHeight - (threshold || 0);
}

// 通用触底加载绑定: 同时支持 scroll、滚轮向下(deltaY > 0)与触控上滑, 不依赖必须出现滚动条
function bindBottomLoadMore(el, onBottom, opts) {
  if (!el) return;
  const threshold = (opts && opts.threshold != null) ? opts.threshold : 180;
  const cooldown = (opts && opts.cooldown != null) ? opts.cooldown : 260;
  const onScroll = opts && opts.onScroll;
  let lastTrigger = 0;
  const trigger = () => {
    const now = Date.now();
    if (now - lastTrigger < cooldown) return;
    lastTrigger = now;
    onBottom();
  };
  el.addEventListener("scroll", () => {
    if (onScroll) onScroll();
    if (isElAtBottom(el, threshold)) trigger();
  }, { passive: true });
  el.addEventListener("wheel", (e) => {
    if (e.deltaY <= 0 || Math.abs(e.deltaY) < Math.abs(e.deltaX)) return;
    if (isElAtBottom(el, threshold)) trigger();
  }, { passive: true });
  let touch = null;
  el.addEventListener("touchstart", (e) => {
    if (e.touches.length !== 1) { touch = null; return; }
    const t = e.touches[0];
    touch = { x: t.clientX, y: t.clientY, at: Date.now(), atBottom: isElAtBottom(el, threshold) };
  }, { passive: true });
  el.addEventListener("touchend", (e) => {
    const s = touch;
    touch = null;
    if (!s || Date.now() - s.at > 1000) return;
    const t = e.changedTouches[0];
    const dx = t.clientX - s.x, dy = t.clientY - s.y;
    if (dy <= -35 && Math.abs(dy) > Math.abs(dx) * 1.2 && (s.atBottom || isElAtBottom(el, threshold))) {
      trigger();
    }
  }, { passive: true });
  el.addEventListener("touchcancel", () => { touch = null; }, { passive: true });
}

bindBottomLoadMore($("content"), () => {
  if (!state.view) return;
  const emp = $("empty");
  if (emp && !emp.classList.contains("hidden")) return;
  if (state.view.type === "bili_rec") { if (recPage > 0) loadMoreRec(); }
  else if (state.view.type === "bili_history") { if (recSongs.length) loadMoreBiliHistory(); }
  else if (state.view.type === "bili_bangumi") { if (biliBgPage > 0) loadMoreBiliBangumi(); }
  else if (state.view.type === "bili_live" || state.view.type === "douyu_live") { if (window.BiliLive) window.BiliLive.loadMoreDirectory(); }
  else if (state.view.type === "douyinfeed") loadMoreDouyin(state.view);
}, { threshold: 180, onScroll: () => { hideCardPlayer(); saveCurrentBiliFeedScroll(); } });

// 桌面端 B站二级菜单左右滑动切换(触控/触摸板横向滑动) + 标签栏滚轮横向滚动
(function bindBiliSwipe() {
  const tabsScroll = $("bili-tabs-scroll");
  if (tabsScroll) {
    tabsScroll.addEventListener("wheel", (e) => {
      if (Math.abs(e.deltaY) > Math.abs(e.deltaX)) {
        tabsScroll.scrollLeft += e.deltaY;
        e.preventDefault();
      }
    }, { passive: false });
  }
  const content = $("content");
  if (!content) return;
  let touch = null;
  content.addEventListener("touchstart", (e) => {
    if (e.touches.length !== 1 || state.source !== "bilibili") { touch = null; return; }
    if (e.target.closest(".blive-areas, input, textarea")) { touch = null; return; }
    const bar = $("bili-tabs");
    if (!bar || bar.classList.contains("hidden")) { touch = null; return; }
    const t = e.touches[0];
    touch = { x: t.clientX, y: t.clientY, at: Date.now() };
  }, { passive: true });
  content.addEventListener("touchend", (e) => {
    const s = touch;
    touch = null;
    if (!s || Date.now() - s.at > 900) return;
    const t = e.changedTouches[0];
    const dx = t.clientX - s.x, dy = Math.abs(t.clientY - s.y);
    if (Math.abs(dx) >= 60 && Math.abs(dx) > dy * 1.25) {
      stepBiliMode(dx < 0 ? 1 : -1);
    }
  }, { passive: true });
  content.addEventListener("touchcancel", () => { touch = null; }, { passive: true });

  // 触控板双指横向轻扫切换二级菜单
  let wheelLockUntil = 0;
  content.addEventListener("wheel", (e) => {
    if (state.source !== "bilibili") return;
    const bar = $("bili-tabs");
    if (!bar || bar.classList.contains("hidden")) return;
    if (Math.abs(e.deltaX) < 38 || Math.abs(e.deltaX) <= Math.abs(e.deltaY) * 1.5) return;
    const now = Date.now();
    if (now < wheelLockUntil) return;
    wheelLockUntil = now + 450;
    stepBiliMode(e.deltaX > 0 ? 1 : -1);
  }, { passive: true });

  // 搜索页面左滑手势退出搜索(触控左滑 / 触控板双指横向左滑)
  const isSearchView = () => !!(state.view && (state.view.type === "search_home" || state.view.type === "search"));
  const exitSearchBySwipe = () => {
    $("search-input").blur();
    returnFromSearch();
  };
  let searchTouch = null;
  content.addEventListener("touchstart", (e) => {
    if (e.touches.length !== 1 || !isSearchView()) { searchTouch = null; return; }
    if (e.target.closest("input, textarea")) { searchTouch = null; return; }
    const t = e.touches[0];
    searchTouch = { x: t.clientX, y: t.clientY, at: Date.now() };
  }, { passive: true });
  content.addEventListener("touchend", (e) => {
    const s = searchTouch;
    searchTouch = null;
    if (!s || !isSearchView() || Date.now() - s.at > 900) return;
    const t = e.changedTouches[0];
    const dx = t.clientX - s.x, dy = Math.abs(t.clientY - s.y);
    if (dx <= -60 && Math.abs(dx) > dy * 1.25) exitSearchBySwipe();
  }, { passive: true });
  content.addEventListener("touchcancel", () => { searchTouch = null; }, { passive: true });
  let searchWheelLockUntil = 0;
  content.addEventListener("wheel", (e) => {
    if (!isSearchView()) return;
    if (e.deltaX <= 38 || Math.abs(e.deltaX) <= Math.abs(e.deltaY) * 1.5) return;
    const now = Date.now();
    if (now < searchWheelLockUntil) return;
    searchWheelLockUntil = now + 450;
    exitSearchBySwipe();
  }, { passive: true });
})();

// 推荐卡片内嵌预览播放器: 悬停时封面变视频, 自带弹幕/声音/进度条/触控手势/控件自动隐藏
const CARD_IC = {
  play: '<svg viewBox="7 4 13 16" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>',
  pause: '<svg viewBox="6 4 12 16" fill="currentColor"><rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/></svg>',
  dm: '<svg viewBox="0 0 24 24"><rect x="2.5" y="4.5" width="19" height="15" rx="3.5" fill="none" stroke="currentColor" stroke-width="1.8"/><text x="12" y="16" text-anchor="middle" font-size="10" font-weight="700" fill="currentColor">弹</text></svg>',
  vol: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M3 9v6h4l5 5V4L7 9H3z"/><path d="M16 8a4 4 0 0 1 0 8" fill="none" stroke="currentColor" stroke-width="2"/></svg>',
  mute: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M3 9v6h4l5 5V4L7 9H3z" fill="currentColor"/><path d="M16 9l5 5M21 9l-5 5"/></svg>',
};
let vgTimer = null, cardP = null;

function hideCardPlayer() {
  if (vgTimer) { clearTimeout(vgTimer); vgTimer = null; }
  if (!cardP) return;
  const p = cardP; cardP = null;
  if (p.dmTimer) clearInterval(p.dmTimer);
  if (p.hideTimer) clearTimeout(p.hideTimer);
  try { p.v.pause(); p.v.removeAttribute("src"); p.v.load(); } catch (e) {}
  if (p.el && p.el.parentNode) p.el.parentNode.removeChild(p.el);
  if (p.v && p.v.parentNode) p.v.parentNode.removeChild(p.v);
  if (p.img) p.img.style.visibility = "";
}

let _dmMeasureCtx = null;
let _dmMeasureFont = "";
function measureDmWidth(text, fontSizePx) {
  const s = String(text || "");
  if (!s) return 0;
  try {
    if (!_dmMeasureCtx) {
      const cv = document.createElement("canvas");
      _dmMeasureCtx = cv.getContext("2d");
    }
    if (_dmMeasureCtx) {
      const fam = (settings && settings.font && settings.font.ui_family) ? cssFontFamily(settings.font.ui_family) : "sans-serif";
      const f = "600 " + fontSizePx + "px " + fam;
      if (_dmMeasureFont !== f) {
        _dmMeasureCtx.font = f;
        _dmMeasureFont = f;
      }
      return Math.ceil(_dmMeasureCtx.measureText(s).width) + 6;
    }
  } catch (e) {}
  return Math.ceil(s.length * fontSizePx * 0.9) + 6;
}

function cardSpawnDm(p, d) {
  if (p.mode === "off" || p.dm.childElementCount >= 24) return;
  const W = p.cover.clientWidth;
  if (!W) return;
  const now = Date.now();
  const fs = Math.min(18, Math.max(12, (d.size || 25) * 0.5));
  const fixed = (d.mode === 4 || d.mode === 5);
  if (fixed) {
    const key = d.mode === 5 ? "top" : "bottom";
    const lanes = p.fixedLanes[key] || (p.fixedLanes[key] = {});
    let lane = 0;
    while (lanes[lane] && lanes[lane] > now) lane++;
    if (lane > 5) return;
    lanes[lane] = now + 4200;
    const el = document.createElement("div");
    el.className = "dm-item " + (key === "top" ? "dm-top" : "dm-bottom");
    el.textContent = d.text;
    el.style.color = (d.color && d.color !== 16777215) ? colorHex(d.color) : "#fff";
    el.style.fontSize = fs + "px";
    el.style.left = "0"; el.style.right = "0"; el.style.textAlign = "center"; el.style.transform = "none";
    if (key === "top") el.style.top = (4 + lane * 20) + "px"; else el.style.bottom = (30 + lane * 20) + "px";
    el.style.animationDuration = "4.2s";
    el.onanimationend = () => el.remove();
    p.dm.appendChild(el);
    return;
  }
  const lanes = Math.max(3, Math.floor(p.cover.clientHeight * (p.mode === "half" ? 0.5 : 0.7) / 22));
  if (p.scrollLanes.length < lanes) { const nl = new Array(lanes).fill(0); for (let i = 0; i < p.scrollLanes.length; i++) nl[i] = p.scrollLanes[i]; p.scrollLanes = nl; }
  let lane = -1;
  for (let i = 0; i < p.scrollLanes.length; i++) if (p.scrollLanes[i] <= now) { lane = i; break; }
  if (lane < 0) return;
  const tw = measureDmWidth(d.text, fs);
  const speed = 90;
  const dur = (W + tw + 20) / speed;
  const el = document.createElement("div");
  el.className = "dm-item dm-scroll";
  el.textContent = d.text;
  el.style.color = (d.color && d.color !== 16777215) ? colorHex(d.color) : "#fff";
  el.style.fontSize = fs + "px";
  el.style.top = (4 + lane * 22) + "px";
  el.style.setProperty("--dm-travel", (W + tw) + "px");
  el.style.animationDuration = dur.toFixed(2) + "s";
  el.onanimationend = () => el.remove();
  p.scrollLanes[lane] = now + dur * 1000 * 0.4;
  p.dm.appendChild(el);
}
function cardTick(p) {
  if (!p.dmList.length) return;
  const t = p.v.currentTime;
  if (p.dmLastT < 0 || Math.abs(t - p.dmLastT) > 1.2) {
    p.dmPtr = 0;
    while (p.dmPtr < p.dmList.length && p.dmList[p.dmPtr].time < t) p.dmPtr++;
    p.dm.innerHTML = "";
  }
  p.dmLastT = t;
  if (p.v.paused) return;
  let guard = 0;
  while (p.dmPtr < p.dmList.length && p.dmList[p.dmPtr].time <= t && guard++ < 10) { cardSpawnDm(p, p.dmList[p.dmPtr]); p.dmPtr++; }
}
function cardShowCtl(p) {
  p.el.classList.add("show");
  if (p.hideTimer) clearTimeout(p.hideTimer);
  p.hideTimer = setTimeout(() => p.el.classList.remove("show"), 3000);
}
function cardToggleDm(p) {
  p.mode = p.mode === "full" ? "half" : p.mode === "half" ? "off" : "full";
  p.dmBtn.classList.toggle("on", p.mode !== "off");
  p.dm.classList.toggle("half", p.mode === "half");
  if (p.mode === "off") p.dm.innerHTML = "";
  cardShowCtl(p);
}
function cardToggleMute(p) {
  p.muted = !p.muted;
  p.v.muted = p.muted;
  p.volBtn.innerHTML = p.muted ? CARD_IC.mute : CARD_IC.vol;
  p.volBtn.classList.toggle("on", !p.muted);
  cardShowCtl(p);
}
function cardTogglePlay(p) {
  if (p.v.paused) p.v.play().catch(() => {}); else p.v.pause();
  p.ppBtn.innerHTML = p.v.paused ? CARD_IC.play : CARD_IC.pause;
  cardShowCtl(p);
}
function cardSeekRatio(p, clientX) {
  const r = p.seekBar.getBoundingClientRect();
  return Math.min(Math.max((clientX - r.left) / r.width, 0), 1);
}

function createCardPlayer(card, s) {
  const cover = card.querySelector(".vg-cover");
  if (!cover) return null;
  const img = cover.querySelector("img");
  if (img) img.style.visibility = "hidden";
  const el = document.createElement("div");
  el.className = "vg-player show";
  el.innerHTML =
    '<div class="vg-dm"></div>' +
    '<div class="vg-ctl">' +
      '<div class="vg-seek"><div class="vg-seek-fill"></div></div>' +
      '<div class="vg-row">' +
        '<button class="vg-btn vg-pp">' + CARD_IC.pause + '</button>' +
        '<button class="vg-btn vg-dmb on">' + CARD_IC.dm + '</button>' +
        '<button class="vg-btn vg-vol">' + CARD_IC.mute + '</button>' +
        '<span class="vg-time">0:00</span>' +
      '</div>' +
    '</div>';
  const v = document.createElement("video");
  v.className = "vg-video"; v.muted = true; v.playsInline = true; v.preload = "auto";
  cover.appendChild(v); cover.appendChild(el);
  const p = {
    card, s, cover, img, v, el, mode: "full", muted: true,
    dm: el.querySelector(".vg-dm"), fill: el.querySelector(".vg-seek-fill"), seekBar: el.querySelector(".vg-seek"),
    ppBtn: el.querySelector(".vg-pp"), dmBtn: el.querySelector(".vg-dmb"), volBtn: el.querySelector(".vg-vol"),
    timeEl: el.querySelector(".vg-time"),
    dmList: [], dmPtr: 0, dmLastT: -1, dmTimer: null, scrollLanes: [], fixedLanes: {}, hideTimer: null, lastTap: 0,
  };
  v.src = withTok("/proxy?source=bilibili&id=" + encodeURIComponent(s.id) +
          "&kind=video&qn=32&extra=" + encodeURIComponent(JSON.stringify(s.extra || {})));
  v.play().catch(() => {});
  v.addEventListener("timeupdate", () => {
    const d = v.duration || 0;
    p.fill.style.width = (d ? (v.currentTime / d) * 100 : 0) + "%";
    p.timeEl.textContent = fmt(v.currentTime) + (d ? " / " + fmt(d) : "");
  });
  v.addEventListener("play", () => { p.ppBtn.innerHTML = CARD_IC.pause; });
  v.addEventListener("pause", () => { p.ppBtn.innerHTML = CARD_IC.play; });
  p.dmTimer = setInterval(() => cardTick(p), 200);
  (async () => {
    try {
      const url = "/api/bili/danmaku?id=" + encodeURIComponent(s.id) + "&extra=" + encodeURIComponent(JSON.stringify(s.extra || {}));
      const j = await (await fetch(url)).json();
      p.dmList = j.danmaku || [];
    } catch (e) {}
  })();
  // 控制条按钮
  p.ppBtn.addEventListener("pointerdown", (e) => { e.stopPropagation(); cardTogglePlay(p); });
  p.dmBtn.addEventListener("pointerdown", (e) => { e.stopPropagation(); cardToggleDm(p); });
  p.volBtn.addEventListener("pointerdown", (e) => { e.stopPropagation(); cardToggleMute(p); });
  // 进度条拖动
  const sb = p.seekBar;
  sb.addEventListener("pointerdown", (e) => {
    e.stopPropagation(); sb.setPointerCapture(e.pointerId); sb._on = true;
    const r = cardSeekRatio(p, e.clientX); v.currentTime = r * (v.duration || 0);
  });
  sb.addEventListener("pointermove", (e) => {
    if (!sb._on) return; e.stopPropagation();
    const r = cardSeekRatio(p, e.clientX); p.fill.style.width = r * 100 + "%";
  });
  const sbEnd = (e) => { if (sb._on) { sb._on = false; try { sb.releasePointerCapture(e.pointerId); } catch (err) {} } };
  sb.addEventListener("pointerup", sbEnd); sb.addEventListener("pointercancel", sbEnd);
  // 视频区触控手势(除评论区外): 横向 seek / 单击打开视频 / 左右半屏竖向调亮度音量
  bindCardGesture(p);
  // 播放器内: 控制条点击不外泄; 拖动后的合成 click 抑制; 视频区点击冒泡到卡片 -> 打开视频
  el.addEventListener("click", (e) => {
    if (e.target.closest(".vg-ctl")) { e.stopPropagation(); return; }
    if (p._suppress) { p._suppress = false; e.stopPropagation(); }
  });
  el.addEventListener("mousemove", () => cardShowCtl(p));
  el.addEventListener("mouseenter", () => cardShowCtl(p));
  cardShowCtl(p);
  return p;
}

function bindCardGesture(p) {
  const v = p.v, el = p.el;
  const st = { id: null, x0: 0, y0: 0, mode: null, moved: false, base: 0, bright: 1 };
  el.addEventListener("pointerdown", (e) => {
    if (e.target !== v && e.target !== el && !e.target.classList.contains("vg-dm")) return;
    if (e.pointerType === "mouse" && e.button !== 0) return;
    st.id = e.pointerId; st.x0 = e.clientX; st.y0 = e.clientY; st.mode = null; st.moved = false;
    st.base = v.duration ? v.currentTime / v.duration : 0;
    try { el.setPointerCapture(e.pointerId); } catch (err) {}
  });
  el.addEventListener("pointermove", (e) => {
    if (st.id !== e.pointerId) return;
    const dx = e.clientX - st.x0, dy = st.y0 - e.clientY;
    if (!st.mode) {
      if (Math.abs(dx) < 8 && Math.abs(dy) < 8) return;
      st.mode = Math.abs(dx) > Math.abs(dy) ? "seek" : "vert"; st.moved = true;
    }
    if (st.mode === "seek") {
      const d = v.duration || 0; if (!d) return;
      const ratio = Math.min(Math.max(st.base + dx * 0.7 / el.clientWidth, 0), 1);
      p.fill.style.width = ratio * 100 + "%"; st.ratio = ratio;
    } else {
      const delta = dy / el.clientHeight;
      if (e.clientX - el.getBoundingClientRect().left < el.clientWidth / 2) {
        st.bright = Math.min(Math.max(st.bright + delta, 0.3), 1.6);
        v.style.filter = "brightness(" + st.bright + ")";
      } else {
        let vol = Math.min(Math.max((v.muted ? 0.5 : v.volume) + delta, 0), 1);
        v.muted = false; v.volume = vol; p.muted = false;
        p.volBtn.innerHTML = CARD_IC.vol; p.volBtn.classList.add("on");
      }
      st.y0 = e.clientY;
    }
    cardShowCtl(p);
  });
  function end(e) {
    if (st.id !== e.pointerId) return;
    st.id = null;
    if (st.mode === "seek") { if (st.ratio != null) v.currentTime = st.ratio * (v.duration || 0); p._suppress = true; }
    else if (st.mode === "vert") { p._suppress = true; }
    else if (!st.moved) {
      const now = Date.now();
      if (now - p.lastTap < 320) { p.lastTap = 0; p._suppress = true; cardTogglePlay(p); } // 双击=暂停/播放
      else { p.lastTap = now; cardShowCtl(p); }  // 单击: 放行 click 冒泡 -> 打开视频
    }
    st.mode = null; st.moved = false;
  }
  el.addEventListener("pointerup", end);
  el.addEventListener("pointercancel", end);
}

function bindCardHover(card, s) {
  card.addEventListener("pointerenter", (e) => {
    if (e.pointerType !== "mouse") return;
    if (vgTimer) clearTimeout(vgTimer);
    vgTimer = setTimeout(() => {
      vgTimer = null;
      if (cardP && cardP.card === card) return;
      hideCardPlayer();
      cardP = createCardPlayer(card, s);
    }, 600);
  });
  card.addEventListener("pointerleave", () => {
    if (vgTimer) { clearTimeout(vgTimer); vgTimer = null; }
    if (cardP && cardP.card === card) hideCardPlayer();
  });
}
async function showDouyinFavorites() {
  const view = state.view = { type: "douyinfavorites", source: "douyin" };
  state.source = "douyin";
  setCrumb("抖音 · 我的收藏");
  showEmpty('<div class="loading">正在读取收藏…</div>');
  const local = await api("/api/localplaylist?pid=dy_favorites").catch(() => ({ songs: [] }));
  if (state.view !== view) return;
  const localSongs = (local.songs || []).filter((s) => s && s.source === "douyin");
  const bridge = window.pywebview && window.pywebview.api;
  const draw = (remoteSongs, remoteError, pending) => {
    const seen = new Set();
    const songs = [];
    localSongs.concat(remoteSongs).forEach((s) => {
      const k = String(s.id || "");
      if (!k || seen.has(k)) return;
      seen.add(k);
      songs.push(s);
    });
    if (!songs.length) {
      showEmpty('<div class="empty-ic src-logo-lg">' + DOUYIN_LOGO + "</div><p>" +
        esc(pending ? "正在读取账号收藏…" : (remoteError || "还没有收藏，点亮视频右侧的星星吧")) + "</p>");
      return;
    }
    renderSongs(songs, { songs: songs });
    $("list").insertAdjacentHTML("afterbegin",
      '<div class="home-head"><h3>我的抖音收藏</h3><span class="set-hint">' +
      "本地 " + localSongs.length + " 条 · 抖音账号 " + remoteSongs.length + " 条" +
      (remoteError ? " · " + esc(remoteError) : "") + "</span></div>");
    $("content").scrollTop = 0;
  };
  // 先展示本地收藏, 账号收藏在后台补充, 不阻塞页面
  draw([], "", !!bridge);
  if (!bridge || !bridge.douyin_favorites) return;
  let r;
  try {
    r = await bridge.douyin_favorites(80);
  } catch (e) {
    r = { songs: [], error: String((e && e.message) || e || "账号收藏读取失败") };
  }
  if (state.view !== view) return;
  draw((r && r.songs) || [], (r && r.error) || "", false);
}

document.querySelectorAll(".src-btn").forEach((b) => {
  b.addEventListener("click", () => {
    document.querySelectorAll(".src-btn").forEach((x) => x.classList.remove("active"));
    b.classList.add("active");
    clearSrcPlActive();
    state.view = null;  // 退出下载管理等页面视图, 停止其轮询重渲染
    state.source = b.dataset.source;
    setCrumb("");
    setSearchEnabled(state.source !== "douyin");
    syncBiliSubmenu(state.source === "bilibili");
    if (state.source === "bilibili") showBiliRecommend(biliRecMode);
    else if (state.source === "douyin") showDouyinFeed();
    else if (state.source === "douyu") showDouyuLive();
    else if (state.source === "netease" || state.source === "qq" || state.source === "migu") showMusicHome(state.source);
    else showEmpty(srcEmptyHtml());
    $("search-input").value = "";
  });
});
document.querySelectorAll(".bili-tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".src-btn").forEach((x) => {
      x.classList.toggle("active", x.dataset.source === "bilibili");
    });
    clearSrcPlActive();
    state.source = "bilibili";
    setSearchEnabled(true);
    $("search-input").value = "";
    showBiliRecommend(btn.dataset.biliMode);
  });
});
const biliRefreshBtn = $("bili-tab-refresh");
if (biliRefreshBtn) {
  biliRefreshBtn.addEventListener("click", () => showBiliRecommend(biliRecMode, true));
}
document.querySelectorAll(".src-pl").forEach((b) => {
  b.addEventListener("click", () => {
    document.querySelectorAll(".src-btn").forEach((x) => x.classList.remove("active"));
    clearSrcPlActive();
    b.classList.add("active");
    syncBiliSubmenu(false);
    if (b.dataset.source === "bilibili" || b.dataset.source === "douyu") {
      state.source = b.dataset.source;
      setSearchEnabled(true);
      $("search-input").value = "";
      if (state.source === "bilibili") showBiliHistory();
      else showDouyuHistory();
    } else if (b.dataset.source === "douyin") showDouyinFavorites();
    else openSourceLists(b.dataset.source);
  });
});
$("btn-mylists").addEventListener("click", () => { syncBiliSubmenu(false); openLocalLists(); });
$("btn-downloads").addEventListener("click", () => { syncBiliSubmenu(false); openDownloads(); });
$("btn-queue").addEventListener("click", () => {
  // 播放列表非常驻: 点击展开, 再次点击收起
  const on = document.body.classList.toggle("show-queue");
  $("btn-queue").classList.toggle("active", on);
  if (on) $("playlist-panel").scrollTop = 0;
});
$("pl-clear").addEventListener("click", async () => {
  if (state.plView === "live" && state.liveQueue.length) {
    state.liveQueue = [];
    state.liveIndex = -1;
    if (window.BiliLive?.isActive?.()) window.BiliLive.closeRoom(false);
    renderQueue();
    return;
  }
  const showMain = state.feedMode && state.plView === "main";
  const q = showMain ? state.queue : aq();
  if (!q.length) return;
  if (state.feedMode && !showMain) {
    roomIntent("queue_clear", { main: false }, () => clearRoomQueueLocal(false));
    return;
  }
  if (!await showConfirm("确定清空播放列表？")) return;
  roomIntent("queue_clear", { main: !!showMain }, () => clearRoomQueueLocal(showMain));
});
// 右栏标签: 直播列表 / 当前视频列表 / 默认播放列表
$("pl-tabs").addEventListener("click", (e) => {
  const t = e.target.closest(".pl-tab");
  if (!t || (!state.feedMode && !state.liveQueue.length)) return;
  if (state.plView === t.dataset.v) return;
  state.plView = t.dataset.v;
  renderQueue();
});
$("btn-search").addEventListener("click", () => {
  if (!$("search-input").value.trim()) showSearchHome();
  else doSearch(1);
});
$("search-input").addEventListener("focus", () => {
  if (state.source === "douyin") return;
  if (!$("search-input").value.trim() && (!state.view || state.view.type !== "search_home")) {
    showSearchHome();
  }
});
$("search-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") doSearch(1);
  else if (e.key === "Escape" && state.view && state.view.type === "search_home") {
    $("search-input").blur();
    returnFromSearch();
  }
});
$("search-clear").addEventListener("click", () => {
  $("search-input").value = "";
  $("search-input").focus();
  if (state.source !== "douyin") showSearchHome();
});

// ---------------- 网易云登录 ----------------
$("btn-login").addEventListener("click", () => {
  $("login-modal").classList.remove("hidden");
  $("ne-logout").classList.toggle("hidden", !state.loggedIn);
  if (state.loggedIn) { $("qr-mask").innerHTML = "已登录 ✓"; }
  else refreshQR();
  preloadNeteaseLogin();   // 后台预加载官方登录卡片, 点页签即可秒开
});
$("ne-logout").addEventListener("click", async () => {
  try {
    await fetch("/api/netease/logout", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    toast("已退出网易云登录");
    $("ne-logout").classList.add("hidden");
    $("qr-mask").innerHTML = "";
    refreshLoginState();
  } catch (e) { toast("退出失败: " + e); }
});
$("login-close").addEventListener("click", () => {
  $("login-modal").classList.add("hidden");
  stopPoll();
  stopQrBridge();
  stopNeNativePoll();
});
document.querySelectorAll(".lt").forEach((t) => {
  t.addEventListener("click", () => {
    document.querySelectorAll(".lt").forEach((x) => x.classList.remove("active"));
    t.classList.add("active");
    $("pane-qr").classList.toggle("hidden", t.dataset.tab !== "qr");
    $("pane-phone").classList.toggle("hidden", t.dataset.tab !== "phone");
    $("pane-cookie").classList.toggle("hidden", t.dataset.tab !== "cookie");
    stopPoll();
    // 扫码: 从后台隐藏窗口里取官方二维码, 不弹任何窗口; 手机号: 直接在本弹窗填写
    if (t.dataset.tab === "qr") refreshQR();
  });
});
// 桌面客户端: 从后台隐藏窗口提取官方二维码图片, 直接显示在本弹窗里
let qrBridgeTimer = null;
let qrAutoTimer = null;
function stopQrBridge() {
  if (qrBridgeTimer) { clearInterval(qrBridgeTimer); qrBridgeTimer = null; }
  if (qrAutoTimer) { clearInterval(qrAutoTimer); qrAutoTimer = null; }
}
// 官方二维码有效期约 2 分钟: 登录弹窗开着且停在扫码页时, 每 60 秒换一张新码
function startQrAutoRefresh(bridge) {
  if (!bridge || !bridge.netease_qr_refresh) return;
  if (qrAutoTimer) clearInterval(qrAutoTimer);
  qrAutoTimer = setInterval(async () => {
    if ($("login-modal").classList.contains("hidden")) { stopQrBridge(); return; }
    if ($("pane-qr").classList.contains("hidden")) return;
    if (state.loggedIn) return;
    try {
      const r = await bridge.netease_qr_refresh();
      if (r && r.data) $("qr-img").src = r.data;
    } catch (e) {}
  }, 60000);
}
function startQrBridgePoll() {
  const bridge = window.pywebview && window.pywebview.api;
  if (!bridge || !bridge.netease_qr_image) return false;
  stopQrBridge();
  stopPoll();
  const tick = async () => {
    try {
      const r = await bridge.netease_qr_image();
      const img = $("qr-img");
      if (r && r.data) {
        if (img.getAttribute("src") !== r.data) img.src = r.data;
        $("qr-mask").innerHTML = "";
        $("qr-tip").textContent = "用网易云音乐 App 扫码";
      } else if (!img.getAttribute("src")) {
        $("qr-mask").innerHTML = "正在加载官方二维码…";
      }
      const s = await api("/api/netease/status");
      if (s.logged_in) {
        stopQrBridge();
        $("qr-mask").innerHTML = "登录成功 ✓";
        refreshLoginState();
        setTimeout(() => $("login-modal").classList.add("hidden"), 900);
      }
    } catch (e) {}
  };
  tick();
  qrBridgeTimer = setInterval(tick, 1200);
  startQrAutoRefresh(bridge);
  return true;
}
async function refreshQR(force) {
  const img = $("qr-img");
  const bridge = window.pywebview && window.pywebview.api;
  // 点「刷新」按钮时后台还没出图: 等它出来就行, 不要清掉已有提示
  if (force && bridge && bridge.netease_qr_refresh) {
    $("qr-mask").innerHTML = "正在刷新二维码…";
    $("qr-tip").textContent = "用网易云音乐 App 扫码";
    try {
      const r = await bridge.netease_qr_refresh();
      if (r && r.data) img.src = r.data;
      if (r && r.refreshed === false) $("qr-tip").textContent = "二维码未能刷新，请稍后重试";
    } catch (e) {}
    $("qr-mask").innerHTML = "";
    startQrBridgePoll();
    return;
  }
  $("qr-mask").innerHTML = "";
  $("qr-tip").textContent = "用网易云音乐 App 扫码";
  if (startQrBridgePoll()) return;   // 桌面端走后台取图, 不弹窗
  $("qr-img").src = withTok("/api/netease/qr?ts=" + Date.now());
  startPoll();
}
$("qr-refresh").addEventListener("click", () => refreshQR(true));
let pollTimer = null;
function startPoll() {
  stopPoll();
  pollTimer = setInterval(async () => {
    try {
      const j = await api("/api/netease/poll");
      if (j.code === 803) {
        stopPoll();
        $("qr-mask").innerHTML = "登录成功 ✓";
        refreshLoginState();
        setTimeout(() => $("login-modal").classList.add("hidden"), 900);
      } else if (j.code === 800 || j.code === 802) {
        $("qr-tip").textContent = { 800: "等待确认扫码…", 802: "已扫码，请在手机上确认" }[j.code];
      } else if (j.code === 805) {
        $("qr-mask").innerHTML = "二维码已过期<br>点击刷新";
        stopPoll();
      } else if (j.code === 8821) {
        $("qr-mask").innerHTML = "扫码登录被平台风控拦截";
        $("qr-tip").textContent = j.error || "请改用粘贴 Cookie 登录";
        stopPoll();
      } else if (j.error) {
        $("qr-tip").textContent = "登录状态查询失败：" + j.error;
      }
    } catch (e) {
      $("qr-tip").textContent = "登录状态查询失败，请检查网络后刷新二维码";
    }
  }, 2000);
}
function stopPoll() { clearInterval(pollTimer); pollTimer = null; }

let neNativeTimer = null;
let neNativeTimeout = null;
function stopNeNativePoll() {
  if (neNativeTimer) { clearInterval(neNativeTimer); neNativeTimer = null; }
  if (neNativeTimeout) { clearTimeout(neNativeTimeout); neNativeTimeout = null; }
}
// 在应用内显示网易云官方登录卡片: 窗口已在后台预加载, 点开即用
async function openNeteaseInApp(msg, mode) {
  const bridge = window.pywebview && window.pywebview.api;
  if (!bridge || !bridge.netease_login) {
    msg.textContent = "当前是浏览器模式，请在桌面客户端内使用";
    return;
  }
  msg.textContent = "正在打开官方登录…";
  stopPoll();
  stopNeNativePoll();
  try {
    const r = await bridge.netease_login(mode);
    if (r && r.started === false) {
      msg.textContent = r.message || "登录窗口已经打开了";
      return;
    }
    msg.textContent = (r && r.shown)
      ? "登录窗口已打开"
      : "官方登录卡片就绪后会自动弹出…";
  } catch (e) {
    msg.textContent = "打开登录窗口失败：" + e;
    return;
  }
  neNativeTimer = setInterval(async () => {
    try {
      const s = await api("/api/netease/status");
      if (s.logged_in) {
        stopNeNativePoll();
        msg.textContent = "登录成功 ✓";
        refreshLoginState();
        setTimeout(() => $("login-modal").classList.add("hidden"), 900);
      }
    } catch (e) {}
  }, 1500);
  neNativeTimeout = setTimeout(stopNeNativePoll, 300000);
}
function preloadNeteaseLogin() {
  const bridge = window.pywebview && window.pywebview.api;
  if (bridge && bridge.netease_preload) {
    try { bridge.netease_preload(); } catch (e) {}
  }
}
$("qr-native").addEventListener("click", () => openNeteaseInApp($("qr-native-msg"), "qr"));
$("ne-official").addEventListener("click", () => openNeteaseInApp($("ne-official-msg"), "phone"));
// 手机号 + 短信验证码登录
let neCodeTimer = null;
function startNeCountdown(seconds) {
  const btn = $("ne-send-code");
  let left = seconds;
  clearInterval(neCodeTimer);
  btn.disabled = true;
  btn.textContent = left + "s 后重发";
  neCodeTimer = setInterval(() => {
    left -= 1;
    if (left <= 0) {
      clearInterval(neCodeTimer);
      neCodeTimer = null;
      btn.disabled = false;
      btn.textContent = "获取验证码";
    } else {
      btn.textContent = left + "s 后重发";
    }
  }, 1000);
}
// 桌面客户端: 由后台隐藏的官方登录组件代发验证码/登录, 不显示任何窗口
function neBridgeApi() {
  const b = window.pywebview && window.pywebview.api;
  return (b && b.netease_sms_send) ? b : null;
}
// 官方组件冷启动要 15~20 秒, 这里按时间预算等待(而不是固定次数), 并说明当前阶段
const NE_BRIDGE_WAIT_MS = 75000;
async function neBridgeWait(fn, msg, pendingText) {
  const deadline = Date.now() + NE_BRIDGE_WAIT_MS;
  while (Date.now() < deadline) {
    let r = null;
    try { r = await fn(); } catch (e) { r = null; }
    if (r && (r.ok || r.error || r.captcha)) return r;
    if (msg) {
      const loading = !r || r.stage === "window" || r.stage === "page";
      msg.textContent = loading ? "正在加载官方登录组件，请稍候…" : pendingText;
    }
    await new Promise((res) => setTimeout(res, 700));
  }
  return { error: "官方登录组件加载超时，请稍后重试" };
}
function neBridgeSend(phone, msg) {
  const b = neBridgeApi();
  return neBridgeWait(() => b.netease_sms_send(phone), msg, "发送中…");
}
function neBridgeLogin(phone, code, msg) {
  const b = neBridgeApi();
  return neBridgeWait(() => b.netease_sms_login(phone, code), msg, "登录中…");
}
// ---------------- 官方安全验证(滑块/点选)内嵌 ----------------
// 后台把官方登录窗口挪到屏幕外渲染, 这里定时取它的画面显示; 用户在图上拖动时
// 把指针坐标换算回页面 CSS 像素, 原样转发给官方页面, 验证通过后自动继续。
let neCapTimer = null;
let neCapSize = { w: 620, h: 540 };
let neCapResume = "";
let neCapSeen = false;
let neCapPressing = false;
function stopNeCaptcha() {
  if (neCapTimer) { clearInterval(neCapTimer); neCapTimer = null; }
}
function neCapPagePoint(ev) {
  const img = $("ne-captcha-img");
  const r = img.getBoundingClientRect();
  if (!r.width || !r.height) return null;
  return {
    x: (ev.clientX - r.left) / r.width * neCapSize.w,
    y: (ev.clientY - r.top) / r.height * neCapSize.h,
  };
}
function neCapForward(kind, ev) {
  const bridge = window.pywebview && window.pywebview.api;
  if (!bridge || !bridge.netease_captcha_input) return;
  const p = neCapPagePoint(ev);
  if (!p) return;
  try { bridge.netease_captcha_input(kind, p.x, p.y); } catch (e) {}
}
async function neCapTick() {
  const bridge = window.pywebview && window.pywebview.api;
  if (!bridge || !bridge.netease_captcha_frame) return;
  let r = null;
  try { r = await bridge.netease_captcha_frame(); } catch (e) { return; }
  if (!r || !r.ready) return;
  neCapSize = { w: r.w || 620, h: r.h || 540 };
  if (r.data) {
    const img = $("ne-captcha-img");
    const old = img.getAttribute("src") || "";
    if (old !== r.data) img.src = r.data;
  }
  if (r.captcha) { neCapSeen = true; return; }
  // 只有先看到过验证框、之后它消失, 才算验证通过(避免刚开始误判)
  if (!neCapSeen) return;
  neCapSeen = false;
  stopNeCaptcha();
  $("ne-captcha").classList.add("hidden");
  if (r.error) { $("ne-phone-msg").textContent = r.error; return; }
  if (neCapResume === "login") {
    $("ne-phone-msg").textContent = "验证通过，正在确认登录结果…";
    if (await neWaitLoggedIn(20)) {
      $("ne-phone-msg").textContent = "登录成功 ✓";
      refreshLoginState();
      setTimeout(() => $("login-modal").classList.add("hidden"), 800);
    } else {
      $("ne-phone-msg").textContent = "登录未完成，请重试";
    }
  } else {
    $("ne-phone-msg").textContent = "验证通过，验证码已发送，请查收短信";
    startNeCountdown(60);
  }
}
function openNeCaptcha(resume) {
  neCapResume = resume || "";
  neCapSeen = false;
  $("ne-captcha").classList.remove("hidden");
  $("ne-phone-msg").textContent = "官方要求安全验证，请在下方完成";
  stopNeCaptcha();
  neCapTick();
  neCapTimer = setInterval(neCapTick, 900);
}
(function bindNeCaptcha() {
  const img = $("ne-captcha-img");
  if (!img) return;
  img.addEventListener("pointerdown", (ev) => {
    ev.preventDefault();
    neCapPressing = true;
    try { img.setPointerCapture(ev.pointerId); } catch (e) {}
    neCapForward("down", ev);
  });
  img.addEventListener("pointermove", (ev) => {
    if (!neCapPressing) return;
    ev.preventDefault();
    neCapForward("move", ev);
  });
  const up = (ev) => {
    if (!neCapPressing) return;
    neCapPressing = false;
    neCapForward("up", ev);
  };
  img.addEventListener("pointerup", up);
  img.addEventListener("pointercancel", up);
  $("ne-captcha-close").addEventListener("click", () => {
    stopNeCaptcha();
    $("ne-captcha").classList.add("hidden");
    $("ne-phone-msg").textContent = "";
  });
})();
function neWaitLoggedIn(seconds) {
  return new Promise(async (resolve) => {
    for (let i = 0; i < seconds * 2; i++) {
      await new Promise((res) => setTimeout(res, 500));
      try {
        const s = await api("/api/netease/status");
        if (s.logged_in) { resolve(true); return; }
      } catch (e) {}
    }
    resolve(false);
  });
}
$("ne-send-code").addEventListener("click", async () => {
  const phone = ($("ne-phone").value || "").trim();
  const msg = $("ne-phone-msg");
  if (!/^1\d{10}$/.test(phone)) { msg.textContent = "请输入 11 位手机号"; return; }
  msg.textContent = "发送中…";
  try {
    if (neBridgeApi()) {
      const r = await neBridgeSend(phone, msg);
      if (r.ok) { msg.textContent = "验证码已发送，请查收短信"; startNeCountdown(60); }
      else if (r.captcha) { openNeCaptcha("send"); }
      else { msg.textContent = r.error || "发送失败，请稍后重试"; }
      return;
    }
    const r = await fetch("/api/netease/sms/send", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ phone }),
    });
    const j = await r.json();
    if (j.ok) { msg.textContent = "验证码已发送，请查收短信"; startNeCountdown(60); }
    else { msg.textContent = j.error || "发送失败，请稍后重试"; }
  } catch (e) { msg.textContent = "请求失败: " + e; }
});
$("ne-phone-login").addEventListener("click", async () => {
  const phone = ($("ne-phone").value || "").trim();
  const code = ($("ne-code").value || "").trim();
  const msg = $("ne-phone-msg");
  if (!/^1\d{10}$/.test(phone)) { msg.textContent = "请输入 11 位手机号"; return; }
  if (!/^\d{4,6}$/.test(code)) { msg.textContent = "请输入短信验证码"; return; }
  msg.textContent = "登录中…";
  try {
    if (neBridgeApi()) {
      const r = await neBridgeLogin(phone, code, msg);
      if (r.captcha) { openNeCaptcha("login"); return; }
      if (!r.ok) { msg.textContent = r.error || "登录失败，请检查验证码"; return; }
      msg.textContent = "登录中，正在确认登录结果…";
      if (await neWaitLoggedIn(20)) {
        msg.textContent = "登录成功 ✓";
        refreshLoginState();
        setTimeout(() => $("login-modal").classList.add("hidden"), 800);
      } else {
        msg.textContent = "登录未完成，请检查验证码后重试";
      }
      return;
    }
    const r = await fetch("/api/netease/sms/login", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ phone, captcha: code }),
    });
    const j = await r.json();
    if (j.ok || j.logged_in) {
      msg.textContent = "登录成功 ✓";
      refreshLoginState();
      setTimeout(() => $("login-modal").classList.add("hidden"), 800);
    } else {
      msg.textContent = j.error || "登录失败，请检查验证码";
    }
  } catch (e) { msg.textContent = "请求失败: " + e; }
});
$("cookie-save").addEventListener("click", async () => {
  const raw = $("cookie-input").value.trim();
  if (!raw) { $("cookie-msg").textContent = "请粘贴 Cookie"; return; }
  $("cookie-msg").textContent = "保存中…";
  try {
    const j = await api("/api/netease/manual?x=1"); // 占位防缓存
  } catch (e) {}
  const r = await fetch("/api/netease/manual", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ cookie: raw }),
  });
  const j = await r.json();
  if (j.ok || j.logged_in) {
    $("cookie-msg").textContent = "登录成功";
    refreshLoginState();
    setTimeout(() => $("login-modal").classList.add("hidden"), 800);
  } else {
    $("cookie-msg").textContent = j.error || "保存失败，Cookie 可能无效";
  }
});
async function refreshLoginState() {
  try {
    const j = await api("/api/netease/status");
    state.loggedIn = !!(j.logged_in || j.nickname);
    const q = await api("/api/qq/status");
    state.qqStatus = q || {};
    state.qqLoggedIn = !!(q && q.logged_in && !q.expired);
    const b = await api("/api/bili/status");
    state.biliLoggedIn = !!(b.logged_in);
    state.biliVip = !!(b.vip);
    const d = await api("/api/douyin/status");
    state.douyinLoggedIn = !!(d.logged_in);
    const dyu = await api("/api/douyu/status");
    state.douyuLoggedIn = !!(dyu.logged_in);
    state.douyuUname = dyu.uname || "";
    const bl = $("btn-login"), bq = $("btn-qqlogin"), bb = $("btn-bililogin"), bd = $("btn-douyinlogin"), bdyu = $("btn-douyulogin");
    bl.title = state.loggedIn ? "网易云账号（已登录）" : "网易云登录";
    bq.title = state.qqLoggedIn
      ? ("QQ音乐账号（已登录" + (q.can_refresh ? " · 自动续期" : "") + "）")
      : (q && q.expired ? "QQ音乐账号（Cookie 已过期，请重新登录）" : "QQ音乐登录");
    bb.title = state.biliLoggedIn ? ("哔哩哔哩账号（已登录" + (state.biliVip ? " · 大会员" : "") + "）") : "哔哩哔哩登录";
    if (bd) bd.title = state.douyinLoggedIn ? "抖音 Cookie（已配置）" : "抖音 Cookie";
    if (bdyu) bdyu.title = state.douyuLoggedIn ? ("斗鱼账号（已登录" + (state.douyuUname ? " · " + state.douyuUname : "") + "）") : "斗鱼登录";
    bl.classList.toggle("logged-in", state.loggedIn);
    bq.classList.toggle("logged-in", state.qqLoggedIn);
    bb.classList.toggle("logged-in", state.biliLoggedIn);
    if (bd) bd.classList.toggle("logged-in", state.douyinLoggedIn);
    if (bdyu) bdyu.classList.toggle("logged-in", state.douyuLoggedIn);
    const nl = $("ne-logout");
    if (nl) nl.classList.toggle("hidden", !state.loggedIn);
  } catch (e) {}
}

// ---------------- QQ音乐登录 ----------------
function updateQqModalState() {
  const qs = state.qqStatus || {};
  const tip = $("qq-status-tip");
  const btnRef = $("qq-refresh");
  if (tip) {
    if (qs.expired) {
      tip.textContent = "当前 QQ 音乐 Cookie 已过期，请重新登录（重新登录后会自动保存续期凭证）";
      tip.className = "qr-tip err";
    } else if (state.qqLoggedIn && qs.can_refresh) {
      tip.textContent = "已登录 · 已开启自动续期";
      tip.className = "qr-tip";
    } else if (state.qqLoggedIn) {
      tip.textContent = "已登录 · 当前 Cookie 缺少续期凭证，重新登录后可启用自动续期";
      tip.className = "qr-tip";
    } else {
      tip.textContent = "";
      tip.className = "qr-tip hidden";
    }
  }
  if (btnRef) btnRef.classList.toggle("hidden", !(qs.has_cookie && qs.can_refresh));
  $("qq-logout").classList.toggle("hidden", !(state.qqLoggedIn || qs.has_cookie));
}
$("btn-qqlogin").addEventListener("click", async () => {
  $("qqlogin-modal").classList.remove("hidden");
  $("qq-cookie-msg").textContent = "";
  $("qq-native-msg").textContent = "";
  updateQqModalState();
  await refreshLoginState();
  updateQqModalState();
});
if ($("qq-refresh")) {
  $("qq-refresh").addEventListener("click", async () => {
    const btn = $("qq-refresh");
    const msg = $("qq-cookie-msg");
    btn.disabled = true;
    msg.textContent = "正在续期 QQ 音乐 Cookie…";
    try {
      const r = await fetch("/api/qq/refresh", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
      });
      const j = await r.json();
      if (j && j.ok) {
        msg.textContent = "续期成功 ✓";
        await refreshLoginState();
        updateQqModalState();
      } else {
        msg.textContent = (j && j.error) || "续期失败，请重新登录";
        await refreshLoginState();
        updateQqModalState();
      }
    } catch (e) {
      msg.textContent = "续期失败: " + e;
    } finally {
      btn.disabled = false;
    }
  });
}
let qqNativeTimer = null;
let qqNativeTimeout = null;
function stopQqNativePoll() {
  if (qqNativeTimer) { clearInterval(qqNativeTimer); qqNativeTimer = null; }
  if (qqNativeTimeout) { clearTimeout(qqNativeTimeout); qqNativeTimeout = null; }
}
$("qq-native").addEventListener("click", async () => {
  const msg = $("qq-native-msg");
  const bridge = window.pywebview && window.pywebview.api;
  if (!bridge || !bridge.qq_login) {
    msg.textContent = "当前是浏览器模式，请在桌面客户端内使用";
    return;
  }
  msg.textContent = "已打开登录窗口，登录完成后会自动写入…";
  stopQqNativePoll();
  try {
    const r = await bridge.qq_login();
    if (r && r.started === false) {
      msg.textContent = r.message || "登录窗口已经打开了";
      return;
    }
  } catch (e) {
    msg.textContent = "打开登录窗口失败：" + e;
    return;
  }
  qqNativeTimer = setInterval(async () => {
    try {
      const s = await api("/api/qq/status");
      if (s.logged_in) {
        stopQqNativePoll();
        msg.textContent = "登录成功 ✓";
        refreshLoginState();
        setTimeout(() => $("qqlogin-modal").classList.add("hidden"), 900);
      }
    } catch (e) {}
  }, 1500);
  qqNativeTimeout = setTimeout(stopQqNativePoll, 300000);
});
$("qqlogin-close").addEventListener("click", () => {
  $("qqlogin-modal").classList.add("hidden");
  stopQqNativePoll();
});
$("qq-cookie-save").addEventListener("click", async () => {
  const raw = $("qq-cookie-input").value.trim();
  if (!raw) { $("qq-cookie-msg").textContent = "请粘贴 Cookie"; return; }
  $("qq-cookie-msg").textContent = "保存中…";
  try {
    const r = await fetch("/api/qq/manual", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ cookie: raw }),
    });
    const j = await r.json();
    if (j.ok || j.logged_in) {
      $("qq-cookie-msg").textContent = "登录成功";
      refreshLoginState();
      setTimeout(() => $("qqlogin-modal").classList.add("hidden"), 800);
    } else {
      $("qq-cookie-msg").textContent = j.error || "保存失败，Cookie 可能无效";
    }
  } catch (e) {
    $("qq-cookie-msg").textContent = "请求失败: " + e;
  }
});
$("qq-logout").addEventListener("click", async () => {
  try {
    await fetch("/api/qq/logout", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    $("qq-cookie-msg").textContent = "已退出登录";
    $("qq-logout").classList.add("hidden");
    refreshLoginState();
  } catch (e) {}
});

// ---------------- 哔哩哔哩登录 ----------------
let biliPollTimer = null;
$("btn-bililogin").addEventListener("click", () => {
  $("bililogin-modal").classList.remove("hidden");
  $("bili-cookie-msg").textContent = "";
  $("bili-logout").classList.toggle("hidden", !state.biliLoggedIn);
  if (state.biliLoggedIn) { $("bili-qr-mask").innerHTML = "已登录 ✓"; }
  else refreshBiliQR();
});
$("bililogin-close").addEventListener("click", () => {
  $("bililogin-modal").classList.add("hidden");
  stopBiliPoll();
});
document.querySelectorAll(".blt").forEach((t) => {
  t.addEventListener("click", () => {
    document.querySelectorAll(".blt").forEach((x) => x.classList.remove("active"));
    t.classList.add("active");
    $("bili-pane-qr").classList.toggle("hidden", t.dataset.tab !== "qr");
    $("bili-pane-cookie").classList.toggle("hidden", t.dataset.tab !== "cookie");
    if (t.dataset.tab === "qr") { stopBiliPoll(); refreshBiliQR(); } else stopBiliPoll();
  });
});
async function refreshBiliQR() {
  $("bili-qr-mask").innerHTML = "";
  $("bili-qr-tip").textContent = "用哔哩哔哩 App 扫码";
  $("bili-qr-img").src = withTok("/api/bili/qr?ts=" + Date.now());
  startBiliPoll();
}
$("bili-qr-refresh").addEventListener("click", refreshBiliQR);
function startBiliPoll() {
  stopBiliPoll();
  biliPollTimer = setInterval(async () => {
    try {
      const j = await api("/api/bili/poll");
      if (j.code === 0 && j.logged_in) {
        stopBiliPoll();
        $("bili-qr-mask").innerHTML = "登录成功 ✓";
        refreshLoginState();
        setTimeout(() => $("bililogin-modal").classList.add("hidden"), 900);
      } else if (j.code === 86038) {
        $("bili-qr-mask").innerHTML = "二维码已过期<br>点击刷新";
        stopBiliPoll();
      } else if (j.code === 86090) {
        $("bili-qr-tip").textContent = "已扫码，请在手机上确认";
      } else if (j.code === 86101) {
        $("bili-qr-tip").textContent = "等待扫码…";
      } else if (j.code === 0 && !j.logged_in) {
        stopBiliPoll();
        $("bili-qr-mask").innerHTML = "登录未完成";
        $("bili-qr-tip").textContent = j.message || "平台未返回登录凭证，请刷新二维码或改用 Cookie";
      } else if (j.code === -1 || j.error) {
        $("bili-qr-tip").textContent = "登录状态查询失败：" + (j.message || j.error || "请检查网络");
      }
    } catch (e) {
      $("bili-qr-tip").textContent = "登录状态查询失败，请检查网络后刷新二维码";
    }
  }, 2000);
}
function stopBiliPoll() { clearInterval(biliPollTimer); biliPollTimer = null; }
$("bili-cookie-save").addEventListener("click", async () => {
  const raw = $("bili-cookie-input").value.trim();
  if (!raw) { $("bili-cookie-msg").textContent = "请粘贴 Cookie"; return; }
  $("bili-cookie-msg").textContent = "保存中…";
  try {
    const r = await fetch("/api/bili/manual", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ cookie: raw }),
    });
    const j = await r.json();
    if (j.ok || j.logged_in) {
      $("bili-cookie-msg").textContent = "登录成功";
      refreshLoginState();
      setTimeout(() => $("bililogin-modal").classList.add("hidden"), 800);
    } else {
      $("bili-cookie-msg").textContent = j.error || "保存失败，Cookie 可能无效";
    }
  } catch (e) {
    $("bili-cookie-msg").textContent = "请求失败: " + e;
  }
});
$("bili-logout").addEventListener("click", async () => {
  try {
    await fetch("/api/bili/logout", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    $("bili-cookie-msg").textContent = "已退出登录";
    $("bili-logout").classList.add("hidden");
    refreshLoginState();
  } catch (e) {}
});

// ---------------- 抖音登录 ----------------
let douyinPollTimer = null;
let douyinNativeTimer = null;
let douyinQrSrc = "";
function stopDouyinPoll() { clearInterval(douyinPollTimer); douyinPollTimer = null; }
function stopDouyinNativePoll() { clearInterval(douyinNativeTimer); douyinNativeTimer = null; }
function douyinBridge() { return window.pywebview && window.pywebview.api ? window.pywebview.api : null; }
async function cancelDouyinQR() {
  stopDouyinPoll();
  const bridge = douyinBridge();
  if (bridge && bridge.douyin_qr_cancel) {
    try { await bridge.douyin_qr_cancel(); } catch (e) {}
  }
}
function showDouyinTab(tab) {
  document.querySelectorAll(".dlt").forEach((x) => x.classList.toggle("active", x.dataset.tab === tab));
  $("douyin-pane-qr").classList.toggle("hidden", tab !== "qr");
  $("douyin-pane-inapp").classList.toggle("hidden", tab !== "inapp");
  $("douyin-pane-cookie").classList.toggle("hidden", tab !== "cookie");
  if (tab === "qr") refreshDouyinQR(); else { stopDouyinPoll(); cancelDouyinQR(); }
}
async function refreshDouyinQR() {
  stopDouyinPoll();
  douyinQrSrc = "";
  $("douyin-qr-mask").textContent = "";
  $("douyin-qr-tip").textContent = "用抖音 App 扫码登录";
  $("douyin-qr-msg").textContent = "";
  $("douyin-qr-img").removeAttribute("src");
  const bridge = douyinBridge();
  if (!bridge || !bridge.douyin_qr_login || !bridge.douyin_qr_status) {
    $("douyin-qr-tip").textContent = "扫码登录需要桌面客户端";
    $("douyin-qr-msg").textContent = "浏览器模式下请使用「粘贴 Cookie」";
    return;
  }
  try {
    const s = await api("/api/douyin/status");
    if (s.logged_in) {
      $("douyin-qr-mask").textContent = "抖音已登录 ✓";
      refreshLoginState();
      return;
    }
  } catch (e) {}
  try {
    await bridge.douyin_qr_login();
  } catch (e) {
    $("douyin-qr-msg").textContent = "启动扫码登录失败：" + e;
    return;
  }
  let tries = 0;
  $("douyin-qr-tip").textContent = "正在打开抖音官方登录页…";
  douyinPollTimer = setInterval(async () => {
    tries++;
    try {
      const s = await bridge.douyin_qr_status();
      if (s.logged_in) {
        stopDouyinPoll();
        $("douyin-qr-mask").textContent = "登录成功 ✓";
        $("douyin-qr-msg").textContent = "";
        refreshLoginState();
        setTimeout(() => $("douyinlogin-modal").classList.add("hidden"), 900);
        return;
      }
      if (s.png) {
        const src = "data:image/png;base64," + s.png;
        if (src !== douyinQrSrc) {
          douyinQrSrc = src;
          $("douyin-qr-img").src = src;
          $("douyin-qr-tip").textContent = "用抖音 App 扫码，并在手机上确认";
          $("douyin-qr-msg").textContent = "";
        }
        return;
      }
      if (s.error) {
        $("douyin-qr-msg").textContent = s.error;
        if (!s.busy) stopDouyinPoll();
      } else {
        $("douyin-qr-tip").textContent = "正在拉取抖音官方登录二维码…";
      }
      if (!s.busy && tries > 8) stopDouyinPoll();
    } catch (e) {
      $("douyin-qr-msg").textContent = "登录状态查询失败：" + e;
      stopDouyinPoll();
    }
  }, 1500);
  setTimeout(stopDouyinPoll, 300000);
}
$("btn-douyinlogin").addEventListener("click", () => {
  $("douyinlogin-modal").classList.remove("hidden");
  $("douyin-cookie-msg").textContent = "";
  $("douyin-native-msg").textContent = "";
  $("douyin-logout").classList.toggle("hidden", !state.douyinLoggedIn);
  showDouyinTab("qr");
});
$("douyinlogin-close").addEventListener("click", () => {
  $("douyinlogin-modal").classList.add("hidden");
  stopDouyinPoll(); stopDouyinNativePoll(); cancelDouyinQR();
});
document.querySelectorAll(".dlt").forEach((t) => t.addEventListener("click", () => showDouyinTab(t.dataset.tab)));
$("douyin-qr-refresh").addEventListener("click", refreshDouyinQR);
$("douyin-native").addEventListener("click", async () => {
  const msg = $("douyin-native-msg"), bridge = window.pywebview && window.pywebview.api;
  if (!bridge || !bridge.douyin_login) { msg.textContent = "当前是浏览器模式，请在桌面客户端内使用"; return; }
  msg.textContent = "已打开登录窗口，登录完成后会自动写入…";
  cancelDouyinQR();
  try {
    const r = await bridge.douyin_login();
    if (r && r.started === false) { msg.textContent = r.message || "登录窗口已经打开了"; return; }
  } catch (e) { msg.textContent = "打开登录窗口失败：" + e; return; }
  stopDouyinNativePoll();
  douyinNativeTimer = setInterval(async () => {
    try {
      const s = await api("/api/douyin/status");
      if (s.logged_in) {
        stopDouyinNativePoll();
        msg.textContent = "登录成功 ✓";
        refreshLoginState();
        setTimeout(() => $("douyinlogin-modal").classList.add("hidden"), 900);
      }
    } catch (e) {}
  }, 1500);
  setTimeout(stopDouyinNativePoll, 300000);
});
$("douyin-cookie-save").addEventListener("click", async () => {
  const raw = $("douyin-cookie-input").value.trim();
  if (!raw) { $("douyin-cookie-msg").textContent = "请先粘贴 Cookie"; return; }
  try {
    const r = await fetch("/api/douyin/manual", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ cookie: raw }),
    });
    const j = await r.json();
    if (j.ok || j.logged_in) {
      $("douyin-cookie-msg").textContent = "登录成功";
      refreshLoginState();
      setTimeout(() => $("douyinlogin-modal").classList.add("hidden"), 800);
    } else {
      $("douyin-cookie-msg").textContent = j.error || "保存失败";
    }
  } catch (e) { $("douyin-cookie-msg").textContent = "请求失败: " + e; }
});
$("douyin-logout").addEventListener("click", async () => {
  try {
    await fetch("/api/douyin/logout", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    $("douyin-cookie-msg").textContent = "已清除 Cookie";
    $("douyin-logout").classList.add("hidden");
    refreshLoginState();
  } catch (e) {}
});

// ---------------- 斗鱼账号登录 ----------------
let douyuNativeTimer = null;
function stopDouyuNativePoll() {
  if (douyuNativeTimer) { clearInterval(douyuNativeTimer); douyuNativeTimer = null; }
}
$("btn-douyulogin")?.addEventListener("click", () => {
  $("douyulogin-modal").classList.remove("hidden");
  $("douyu-cookie-msg").textContent = "";
  $("douyu-native-msg").textContent = state.douyuLoggedIn && state.douyuUname ? ("当前已登录：" + state.douyuUname) : "";
  $("douyu-logout").classList.toggle("hidden", !state.douyuLoggedIn);
});
$("douyulogin-close")?.addEventListener("click", () => {
  $("douyulogin-modal").classList.add("hidden");
  stopDouyuNativePoll();
});
$("douyu-native")?.addEventListener("click", async () => {
  const msg = $("douyu-native-msg");
  const bridge = window.pywebview && window.pywebview.api;
  if (!bridge || !bridge.douyu_login) {
    msg.textContent = "当前是浏览器模式，请在桌面客户端内使用，或粘贴 Cookie 登录";
    return;
  }
  msg.textContent = "已打开斗鱼登录窗口，登录完成后会自动写入…";
  try {
    const r = await bridge.douyu_login();
    if (r && r.started === false) { msg.textContent = r.message || "登录窗口已经打开了"; return; }
  } catch (e) { msg.textContent = "打开登录窗口失败：" + e; return; }
  stopDouyuNativePoll();
  douyuNativeTimer = setInterval(async () => {
    try {
      const s = await api("/api/douyu/status");
      if (s.logged_in) {
        stopDouyuNativePoll();
        msg.textContent = "登录成功 ✓" + (s.uname ? " (" + s.uname + ")" : "");
        refreshLoginState();
        setTimeout(() => $("douyulogin-modal").classList.add("hidden"), 900);
      }
    } catch (e) {}
  }, 1500);
  setTimeout(stopDouyuNativePoll, 300000);
});
$("douyu-cookie-save")?.addEventListener("click", async () => {
  const raw = $("douyu-cookie-input").value.trim();
  if (!raw) { $("douyu-cookie-msg").textContent = "请先粘贴 Cookie"; return; }
  try {
    const r = await fetch("/api/douyu/manual", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ cookie: raw }),
    });
    const j = await r.json();
    if (j.ok || j.logged_in) {
      $("douyu-cookie-msg").textContent = "登录成功 ✓" + (j.uname ? " (" + j.uname + ")" : "");
      refreshLoginState();
      setTimeout(() => $("douyulogin-modal").classList.add("hidden"), 800);
    } else {
      $("douyu-cookie-msg").textContent = j.error || "保存失败";
    }
  } catch (e) { $("douyu-cookie-msg").textContent = "请求失败: " + e; }
});
$("douyu-logout")?.addEventListener("click", async () => {
  try {
    await fetch("/api/douyu/logout", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    $("douyu-cookie-msg").textContent = "已退出斗鱼登录";
    $("douyu-native-msg").textContent = "";
    $("douyu-logout").classList.add("hidden");
    refreshLoginState();
  } catch (e) {}
});

// ---------------- 自定义标题栏 ----------------
(function initTitlebar() {
  const bar = $("titlebar");
  if (!bar) return;
  const api = () => (window.pywebview && pywebview.api) ? pywebview.api : null;
  const maxBtn = $("tb-max");
  let winMaximized = false;
  const setMaxIcon = (maxed) => {
    winMaximized = !!maxed;
    if (!maxBtn) return;
    maxBtn.title = winMaximized ? "向下还原" : "最大化";
    maxBtn.innerHTML = winMaximized
      // 还原图标: 后框只画露出的顶边+右边, 前框只描边, 中间保持透明(不再用背景色填出一块白)
      ? '<svg width="10" height="10" viewBox="0 0 10 10" fill="none" stroke="currentColor" stroke-width="1.1" stroke-linecap="square"><path d="M3.4 1H9v5.6"/><rect x="1" y="3.4" width="5.6" height="5.6"/></svg>'
      : '<svg width="10" height="10" viewBox="0 0 10 10" fill="none"><rect x="1" y="1" width="8" height="8" stroke="currentColor" stroke-width="1.2"/></svg>';
  };
  const toggleMax = () => {
    const a = api();
    if (!a || !a.toggle_maximize) return;
    Promise.resolve(a.toggle_maximize()).then((r) => {
      if (r && typeof r.maximized === "boolean") setMaxIcon(r.maximized);
    }).catch(() => {});
  };
  $("tb-min").addEventListener("click", () => { const a = api(); if (a) a.minimize(); });
  if (maxBtn) maxBtn.addEventListener("click", toggleMax);
  $("tb-close").addEventListener("click", () => { const a = api(); if (a) a.close(); });

  // 拖拽: 鼠标交给 Windows UI 线程原生标题栏拖拽(零延迟跟手); 触控走平滑增量拖拽
  let touchDrag = null;
  bar.addEventListener("pointerdown", (e) => {
    if (e.target.closest(".tb-btns")) return;
    if (e.pointerType === "mouse") {
      if (e.button !== 0 || e.detail >= 2) return;
      const a = api();
      if (a && a.start_drag) {
        e.preventDefault();
        Promise.resolve(a.start_drag()).then((r) => {
          if (r && typeof r.maximized === "boolean") setMaxIcon(r.maximized);
        }).catch(() => {});
      }
      return;
    }
    // 触控拖拽: 跟随手指平滑平移窗口
    const a = api();
    if (!a || !a.drag) return;
    touchDrag = { id: e.pointerId, x: e.screenX, y: e.screenY };
    try { bar.setPointerCapture(e.pointerId); } catch (_) {}
  });
  bar.addEventListener("pointermove", (e) => {
    if (!touchDrag || e.pointerId !== touchDrag.id) return;
    const dx = e.screenX - touchDrag.x;
    const dy = e.screenY - touchDrag.y;
    if (Math.abs(dx) < 1 && Math.abs(dy) < 1) return;
    touchDrag.x = e.screenX;
    touchDrag.y = e.screenY;
    const a = api();
    if (a && a.drag) a.drag(dx, dy);
  });
  const endTouchDrag = (e) => {
    if (touchDrag && e.pointerId === touchDrag.id) touchDrag = null;
  };
  bar.addEventListener("pointerup", endTouchDrag);
  bar.addEventListener("pointercancel", endTouchDrag);

  // 双击标题栏: 最大化 / 还原窗口
  bar.addEventListener("dblclick", (e) => {
    if (e.target.closest(".tb-btns")) return;
    toggleMax();
  });
  window._mhSetWindowMaximized = setMaxIcon;
})();

// ---------------- 歌词/视频覆盖层 ----------------
let lyricOpen = false;
let lyricLines = [];      // [{t, text}]
let lyricActive = -1;
let lyricUserScroll = 0;  // 用户手动滚动后暂停自动跟随的时间戳

// ---------------- 桌面歌词 ----------------
// 桌面歌词由 Windows 原生置顶窗口绘制。前端只发送歌词快照和低频进度
// 心跳；原生窗口会在心跳之间按播放速率外推时间，因此主窗口缩到托盘后仍能跟随。
const desktopLyrics = {
  enabled: false,
  locked: false,
  available: null,
  color: "#ff69b4",
  key: "",
  lines: [],
  lineRevision: 0,
  sentLineRevision: -1,
  lastPush: 0,
  pushTimer: null,
  statePromise: null,
};

function desktopApi() {
  return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
}

function rgbHex(c) {
  if (typeof c === "string") return c;
  if (Array.isArray(c) && c.length === 3) {
    return "#" + c.map((x) => ("0" + (x & 255).toString(16)).slice(-2)).join("");
  }
  return "";
}

function setDesktopButton() {
  const b = $("btn-desktop-lyrics");
  if (!b) return;
  b.classList.toggle("active", desktopLyrics.enabled);
  b.classList.toggle("unavailable", desktopLyrics.available === false);
  b.setAttribute("aria-pressed", desktopLyrics.enabled ? "true" : "false");
  b.title = desktopLyrics.enabled ? "关闭桌面歌词" : "桌面歌词";
  const u = $("btn-desktop-unlock");
  if (u) {
    u.classList.toggle("hidden", !desktopLyrics.enabled);
    u.title = desktopLyrics.locked ? "解锁桌面歌词" : "锁定桌面歌词";
    u.setAttribute("aria-label", u.title);
    // 锁图标随状态切换: 锁定=开锁图标(点击解锁), 未锁定=上锁图标(点击锁定)
    const ic = u.querySelector(".ic-lock-closed");
    const io = u.querySelector(".ic-lock-open");
    if (ic && io) {
      ic.classList.toggle("hidden", desktopLyrics.locked);
      io.classList.toggle("hidden", !desktopLyrics.locked);
    }
  }
  const lc = $("btn-lyric-color");
  if (lc) {
    lc.classList.toggle("hidden", !desktopLyrics.enabled);
    const swatch = lc.querySelector("span");
    if (swatch && desktopLyrics.color) swatch.style.background = desktopLyrics.color;
  }
}

// 应用内桌面歌词取色器: 用圆角深色面板替代浏览器原生白底直角取色器
const colorPicker = { hue: 330, sat: 1, val: 1, hex: "#ff69b4", dragging: false };

function hexToHsv(hex) {
  const s = String(hex || "").replace("#", "");
  if (!/^[0-9a-fA-F]{6}$/.test(s)) return null;
  const r = parseInt(s.slice(0, 2), 16) / 255;
  const g = parseInt(s.slice(2, 4), 16) / 255;
  const b = parseInt(s.slice(4, 6), 16) / 255;
  const max = Math.max(r, g, b), min = Math.min(r, g, b), d = max - min;
  let h = 0;
  if (d) {
    if (max === r) h = 60 * (((g - b) / d) % 6);
    else if (max === g) h = 60 * ((b - r) / d + 2);
    else h = 60 * ((r - g) / d + 4);
  }
  if (h < 0) h += 360;
  return { h, s: max ? d / max : 0, v: max };
}
function hsvToHex(h, s, v) {
  const c = v * s, x = c * (1 - Math.abs((h / 60) % 2 - 1)), m = v - c;
  let rgb;
  if (h < 60) rgb = [c, x, 0];
  else if (h < 120) rgb = [x, c, 0];
  else if (h < 180) rgb = [0, c, x];
  else if (h < 240) rgb = [0, x, c];
  else if (h < 300) rgb = [x, 0, c];
  else rgb = [c, 0, x];
  return "#" + rgb.map((n) => ("0" + Math.round((n + m) * 255).toString(16)).slice(-2)).join("");
}
function renderColorPicker() {
  const { hue, sat, val } = colorPicker;
  const hex = hsvToHex(hue, sat, val);
  colorPicker.hex = hex;
  $("color-sv").style.background =
    "linear-gradient(to top, #000, transparent), linear-gradient(to right, #fff, hsl(" + hue + " 100% 50%))";
  $("color-sv-cursor").style.left = (sat * 100) + "%";
  $("color-sv-cursor").style.top = ((1 - val) * 100) + "%";
  $("color-hue").value = String(Math.round(hue));
  $("color-preview").style.background = hex;
  $("color-hex").textContent = hex;
}
function openColorPicker() {
  const hsv = hexToHsv(desktopLyrics.color || "#ff69b4") || { h: 330, s: 1, v: 1 };
  colorPicker.hue = hsv.h;
  colorPicker.sat = hsv.s;
  colorPicker.val = hsv.v;
  renderColorPicker();
  $("color-modal").classList.remove("hidden");
}
function closeColorPicker() {
  $("color-modal").classList.add("hidden");
}
function setColorFromPointer(e) {
  const r = $("color-sv").getBoundingClientRect();
  colorPicker.sat = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
  colorPicker.val = Math.min(1, Math.max(0, 1 - (e.clientY - r.top) / r.height));
  renderColorPicker();
}
function applyDesktopLyricsColor(hex) {
  desktopLyrics.color = hex;
  const swatch = $("btn-lyric-color").querySelector("span");
  if (swatch) swatch.style.background = hex;
  const api = desktopApi();
  if (api && typeof api.desktop_lyrics_color === "function") api.desktop_lyrics_color(hex);
}
function setupColorPicker() {
  const sv = $("color-sv");
  $("btn-lyric-color").addEventListener("click", openColorPicker);
  $("color-close").addEventListener("click", closeColorPicker);
  $("color-cancel").addEventListener("click", closeColorPicker);
  $("color-modal").addEventListener("click", (e) => { if (e.target.id === "color-modal") closeColorPicker(); });
  $("color-hue").addEventListener("input", (e) => { colorPicker.hue = Number(e.target.value); renderColorPicker(); });
  sv.addEventListener("pointerdown", (e) => {
    colorPicker.dragging = true;
    sv.setPointerCapture(e.pointerId);
    setColorFromPointer(e);
  });
  sv.addEventListener("pointermove", (e) => { if (colorPicker.dragging) setColorFromPointer(e); });
  sv.addEventListener("pointerup", () => { colorPicker.dragging = false; });
  sv.addEventListener("pointercancel", () => { colorPicker.dragging = false; });
  $("color-ok").addEventListener("click", () => {
    applyDesktopLyricsColor(colorPicker.hex);
    closeColorPicker();
  });
}
setupColorPicker();

function desktopStatusFor(s) {
  if (!s) return "idle";
  if (s.source === "bilibili") return "video";
  if (s.source === "local") return "none";
  return "loading";
}

function desktopBeginSong(s) {
  const key = songKey(s);
  if (desktopLyrics.key === key) return;
  desktopLyrics.key = key;
  desktopLyrics.lines = [];
  desktopLyrics.lineRevision++;
  desktopLyrics.sentLineRevision = -1;
  desktopLyrics.status = desktopStatusFor(s);
  desktopPush(true);
}

function desktopSetLines(s, lines, status) {
  if (!s || songKey(s) !== desktopLyrics.key) return;
  desktopLyrics.lines = Array.isArray(lines) ? lines.slice() : [];
  desktopLyrics.lineRevision++;
  desktopLyrics.status = status || (desktopLyrics.lines.length ? "ready" : "empty");
  desktopPush(true);
}

function desktopReset() {
  if (!desktopLyrics.enabled) return;
  desktopLyrics.key = "";
  desktopLyrics.lines = [];
  desktopLyrics.lineRevision++;
  desktopLyrics.sentLineRevision = -1;
  desktopLyrics.status = "idle";
  desktopPush(true);
}

function desktopPayload() {
  const s = curSong();
  const key = s ? songKey(s) : "";
  // 房间模式用权威时间轴, 避免成员端本地续播污染桌面歌词。
  const c = roomClock();
  const t = s ? curPos() : 0;
  const frozen = !!c && (c.buffered || c.status !== "playing");
  const p = {
    key: key,
    title: s ? (s.title || "") : "",
    artist: s ? (s.artist || "") : "",
    time: Number.isFinite(t) ? Math.max(0, t) : 0,
    duration: s ? ((c && c.duration) || (audio.duration && Number.isFinite(audio.duration) ? audio.duration : (s.duration || 0))) : 0,
    playing: c ? (c.status === "playing" && !c.buffered) : !!(s && audio.src && !audio.paused),
    rate: c ? c.rate : (Number.isFinite(audio.playbackRate) && audio.playbackRate > 0 ? audio.playbackRate : (settings.rate || 1)),
    status: frozen ? (c.status_text || "同步中") : (s ? (desktopLyrics.status || desktopStatusFor(s)) : "idle"),
  };
  if (desktopLyrics.sentLineRevision !== desktopLyrics.lineRevision) {
    p.lines = desktopLyrics.lines.map((l) => ({ t: Number(l.t) || 0, text: String(l.text || "") }));
  }
  return p;
}

function desktopPush(force) {
  if (!desktopLyrics.enabled) return;
  const api = desktopApi();
  if (!api || typeof api.desktop_lyrics_update !== "function") {
    desktopLyrics.available = false;
    setDesktopButton();
    return;
  }
  const now = Date.now();
  const minPush = roomActive() ? 120 : 220;
  if (!force && now - desktopLyrics.lastPush < minPush) {
    if (!desktopLyrics.pushTimer) {
      desktopLyrics.pushTimer = setTimeout(() => {
        desktopLyrics.pushTimer = null;
        desktopPush(false);
      }, Math.max(20, minPush - (now - desktopLyrics.lastPush)));
    }
    return;
  }
  if (desktopLyrics.inFlight) {
    desktopLyrics.pendingPush = true;
    desktopLyrics.pendingForce = !!(desktopLyrics.pendingForce || force);
    return;
  }
  const body = desktopPayload();
  const rev = desktopLyrics.lineRevision;
  desktopLyrics.lastPush = now;
  desktopLyrics.inFlight = true;
  Promise.resolve(api.desktop_lyrics_update(body)).then((r) => {
    if (r && r.available === false) {
      desktopLyrics.available = false;
      setDesktopButton();
      return;
    }
    desktopLyrics.available = true;
    if (desktopLyrics.lineRevision === rev) desktopLyrics.sentLineRevision = rev;
  }).catch(() => {
    desktopLyrics.available = false;
    setDesktopButton();
  }).finally(() => {
    desktopLyrics.inFlight = false;
    if (desktopLyrics.pendingPush) {
      const pf = desktopLyrics.pendingForce;
      desktopLyrics.pendingPush = false;
      desktopLyrics.pendingForce = false;
      desktopPush(pf);
    }
  });
}

function desktopReadState() {
  const api = desktopApi();
  if (!api || typeof api.desktop_lyrics_state !== "function") {
    desktopLyrics.available = false;
    setDesktopButton();
    return Promise.resolve(null);
  }
  if (desktopLyrics.statePromise) return desktopLyrics.statePromise;
  desktopLyrics.statePromise = Promise.resolve(api.desktop_lyrics_state()).then((st) => {
    if (!st || st.available === false) {
      desktopLyrics.available = false;
      setDesktopButton();
      return null;
    }
    desktopLyrics.available = true;
    desktopLyrics.enabled = !!st.enabled;
    desktopLyrics.locked = !!st.locked;
    if (st.color) desktopLyrics.color = rgbHex(st.color);
    desktopLyrics.sentLineRevision = -1;
    setDesktopButton();
    if (desktopLyrics.enabled) {
      const s = curSong();
      if (s) {
        if (desktopLyrics.key !== songKey(s)) desktopBeginSong(s);
        else desktopPush(true);
        loadLyrics(s);
      } else desktopPush(true);
    }
    return st;
  }).catch(() => {
    desktopLyrics.available = false;
    setDesktopButton();
    return null;
  }).finally(() => { desktopLyrics.statePromise = null; });
  return desktopLyrics.statePromise;
}

// 原生桌面歌词窗口的 ×/锁 与主界面联动: 仅在 enabled/locked 真的变化时
// 触发完整 desktopReadState, 避免轮询带来歌词重载和桌面窗口重绘。
async function desktopSyncState() {
  if (!desktopLyrics.enabled || document.visibilityState === "hidden") return;
  const api = desktopApi();
  if (!api || typeof api.desktop_lyrics_state !== "function") return;
  try {
    const st = await api.desktop_lyrics_state();
    if (!st || st.available === false) return;
    if (!!st.enabled === desktopLyrics.enabled && !!st.locked === desktopLyrics.locked) return;
    desktopReadState();
  } catch (e) {}
}

async function toggleDesktopLyrics() {
  const api = desktopApi();
  if (!api || typeof api.desktop_lyrics_enable !== "function") {
    toast("桌面歌词仅支持桌面版");
    desktopLyrics.available = false;
    setDesktopButton();
    return;
  }
  // The native window also has its own close control. Refresh the actual
  // native state first so clicking the player button reopens it immediately
  // after that control was used.
  let current = desktopLyrics.enabled;
  try {
    const actual = await api.desktop_lyrics_state();
    if (actual && actual.available !== false) {
      current = !!actual.enabled;
      desktopLyrics.enabled = current;
      desktopLyrics.locked = !!actual.locked;
      desktopLyrics.available = true;
      setDesktopButton();
    }
  } catch (e) {}
  const target = !current;
  try {
    const st = await api.desktop_lyrics_enable(target);
    if (!st || st.available === false || st.error) throw new Error((st && st.error) || "不可用");
    desktopLyrics.available = true;
    desktopLyrics.enabled = !!st.enabled;
    desktopLyrics.locked = !!st.locked;
    if (st.color) desktopLyrics.color = rgbHex(st.color);
    desktopLyrics.sentLineRevision = -1;
    setDesktopButton();
    if (desktopLyrics.enabled) {
      const s = curSong();
      if (s) {
        if (desktopLyrics.key !== songKey(s)) desktopBeginSong(s);
        else desktopPush(true);
        loadLyrics(s);
      } else desktopPush(true);
    }
  } catch (e) {
    desktopLyrics.available = false;
    setDesktopButton();
    toast("桌面歌词不可用");
  }
}

async function toggleDesktopLyricsLock() {
  const api = desktopApi();
  if (!api || typeof api.desktop_lyrics_lock !== "function") {
    toast("桌面歌词仅支持桌面版");
    return;
  }
  try {
    const st = await api.desktop_lyrics_lock();
    if (!st || st.available === false || st.error) throw new Error((st && st.error) || "不可用");
    desktopLyrics.available = true;
    desktopLyrics.locked = !!st.locked;
    setDesktopButton();
    toast(desktopLyrics.locked ? "桌面歌词已锁定" : "桌面歌词已解锁", 1200);
  } catch (e) {
    toast("桌面歌词锁定状态更新失败");
  }
}

function parseLRC(text) {
  const out = [];
  for (const rawLine of (text || "").split(/\r?\n/)) {
    const times = [];
    let rest = rawLine;
    const re = /\[(\d{1,2}):(\d{1,2})(?:[.:](\d{1,3}))?\]/g;
    let m;
    while ((m = re.exec(rawLine))) {
      const ms = m[3] ? parseInt(m[3].padEnd(3, "0").slice(0, 3), 10) : 0;
      times.push(parseInt(m[1], 10) * 60 + parseInt(m[2], 10) + ms / 1000);
    }
    if (!times.length) continue;
    rest = rawLine.replace(re, "").trim();
    if (!rest) continue;
    for (const t of times) out.push({ t, text: rest });
  }
  out.sort((a, b) => a.t - b.t);
  return out;
}

function renderLyric(lines) {
  const inner = $("lo-lyric-inner");
  lyricLines = lines;
  lyricActive = -1;
  if (!lines.length) {
    inner.innerHTML = '<div class="lo-empty">暂无歌词</div>';
    return;
  }
  inner.innerHTML = lines.map((l, i) =>
    '<div class="lo-line" data-i="' + i + '">' + esc(l.text) + '</div>').join("");
  inner.querySelectorAll(".lo-line").forEach((el) => {
    el.addEventListener("click", () => {
      const l = lyricLines[+el.dataset.i];
      if (!l) return;
      if (roomActive()) {
        roomIntent("seek", { time: l.t }, () => { if (audio.duration) audio.currentTime = l.t; });
      } else if (audio.duration) {
        audio.currentTime = l.t;
      }
    });
  });
  syncLyric(true);
}

function syncLyric(force) {
  if (!lyricOpen || !lyricLines.length) return;
  const c = roomClock();
  if (c && (c.buffered || c.status === "seeking" || c.status === "reconnecting" || c.status === "preparing") && !force) return;
  const t = c ? c.pos : audio.currentTime;
  let idx = -1;
  for (let i = 0; i < lyricLines.length; i++) {
    if (lyricLines[i].t <= t + 0.2) idx = i; else break;
  }
  if (idx === lyricActive && !force) return;
  lyricActive = idx;
  const inner = $("lo-lyric-inner");
  const els = inner.children;
  for (let i = 0; i < els.length; i++) {
    els[i].classList.toggle("active", i === idx);
    els[i].classList.toggle("past", i < idx);
  }
  // 用户 3 秒内未手动滚动才自动跟随
  if (Date.now() - lyricUserScroll > 3000 && els[idx]) {
    els[idx].scrollIntoView({ block: "center", behavior: "smooth" });
  }
}

// 歌词缓存: LRU 上限, 防止长时间使用后无限增长导致内存上涨
const lyricCache = new Map();
const LYRIC_CACHE_MAX = 120;

function lyricCacheSet(key, lines) {
  if (lyricCache.has(key)) lyricCache.delete(key);
  lyricCache.set(key, lines);
  while (lyricCache.size > LYRIC_CACHE_MAX) {
    const oldest = lyricCache.keys().next().value;
    lyricCache.delete(oldest);
  }
}
let lyricLoadSeq = 0;

async function loadLyrics(s) {
  const inner = $("lo-lyric-inner");
  const seq = ++lyricLoadSeq;
  const key = s ? songKey(s) : "";
  if (desktopLyrics.enabled && s && desktopLyrics.key !== key) desktopBeginSong(s);
  if (desktopLyrics.enabled && s && desktopLyrics.key === key) {
    desktopLyrics.status = desktopStatusFor(s);
    desktopPush(true);
  }
  if (!s || s.source === "local") {
    // 本地: 无平台歌词接口
    renderLyric([]);
    if (desktopLyrics.enabled && s) desktopSetLines(s, [], "none");
    return;
  }
  if (s.source === "bilibili") {
    // B站视频: 仅官方/AI 字幕, 无字幕显示「无字幕」
    loadVideoSubtitle(s, seq);
    return;
  }
  if (lyricCache.has(key)) {
    const cached = lyricCache.get(key) || [];
    if (seq !== lyricLoadSeq || curSong() !== s) return;
    renderLyric(cached);
    if (desktopLyrics.enabled) desktopSetLines(s, cached, cached.length ? "ready" : "empty");
    return;
  }
  inner.innerHTML = '<div class="lo-empty">歌词加载中…</div>';
  try {
    let j = null;
    if (window.WatchRoom && WatchRoom.isMember && WatchRoom.isMember()) {
      try {
        j = await (await fetch(WatchRoom.metadata("lyrics", s))).json();
        if (!j || j.error || !j.lyric) j = null;
      } catch (e) { j = null; }
    }
    if (!j) {
      const url = "/api/lyrics?source=" + encodeURIComponent(s.source) +
                  "&id=" + encodeURIComponent(s.id) +
                  "&extra=" + encodeURIComponent(JSON.stringify(s.extra || {}));
      j = await (await fetch(url)).json();
    }
    // 歌词请求是独立异步任务: 切歌后即使旧请求晚到也不能污染桌面窗口。
    if (seq !== lyricLoadSeq || curSong() !== s) return;
    const lines = j.error ? [] : parseLRC(j.lyric);
    lyricCacheSet(key, lines);
    renderLyric(lines);
    if (desktopLyrics.enabled) desktopSetLines(s, lines, lines.length ? "ready" : "empty");
  } catch (e) {
    if (seq !== lyricLoadSeq || curSong() !== s) return;
    lyricCacheSet(key, []);
    renderLyric([]);
    if (desktopLyrics.enabled) desktopSetLines(s, [], "empty");
  }
}

// ---------------- B站视频字幕: 仅官方/AI 字幕, 无字幕显示「无字幕」 ----------------
async function loadVideoSubtitle(s, seq) {
  const key = songKey(s);
  if (lyricCache.has(key)) {
    const cached = lyricCache.get(key) || [];
    if (seq !== lyricLoadSeq || curSong() !== s) return;
    renderLyric(cached);
    if (desktopLyrics.enabled) {
      desktopSetLines(s, cached.length ? cached : [{ t: 0, text: "无字幕" }],
                      cached.length ? "ready" : "empty");
    }
    return;
  }
  try {
    const extra = s.extra || {};
    const j = await api("/api/subtitle?source=bilibili&id=" + encodeURIComponent(s.id) +
                        "&cid=" + encodeURIComponent(extra.cid || ""));
    if (seq !== lyricLoadSeq || curSong() !== s || songKey(s) !== key) return;
    const lines = (j.lines || []).filter((l) => l && l.text);
    lyricCacheSet(key, lines);
    renderLyric(lines);
    if (desktopLyrics.enabled) {
      desktopSetLines(s, lines.length ? lines : [{ t: 0, text: "无字幕" }],
                      lines.length ? "ready" : "empty");
    }
  } catch (e) {
    if (seq !== lyricLoadSeq || curSong() !== s) return;
    lyricCacheSet(key, []);
    renderLyric([]);
    if (desktopLyrics.enabled) desktopSetLines(s, [{ t: 0, text: "无字幕" }], "empty");
  }
}

// Windows 系统媒体提示(SMTC): 用 Media Session 把当前播放内容推给系统
function mediaArtwork(s) {
  const c = coverSrc(s);
  if (!c) return [];
  const url = new URL(c, location.href).href;
  return [
    { src: url, sizes: "96x96", type: "image/jpeg" },
    { src: url, sizes: "256x256", type: "image/jpeg" },
  ];
}
function mediaUpdateMetadata(s) {
  if (!s) return;
  mediaInfo.title = s.title || "未知歌曲";
  mediaInfo.artist = s.artist || "—";
  mediaInfo.album = s.album || SRC_NAME[s.source] || s.source || "Galaxveil";
  mediaInfo.artwork = mediaArtwork(s).map((a) => a.src)[0] || "";
  mediaPush(true);
  if (!mediaSession || !window.MediaMetadata) return;
  try {
    mediaSession.metadata = new MediaMetadata({
      title: mediaInfo.title,
      artist: mediaInfo.artist,
      album: mediaInfo.album,
      artwork: mediaArtwork(s),
    });
  } catch (e) {}
}
function mediaUpdateState() {
  if (window.BiliLive?.isActive?.()) return;
  mediaState = audio.paused ? "paused" : "playing";
  mediaPush(true);
  if (!mediaSession) return;
  try { mediaSession.playbackState = mediaState; } catch (e) {}
}
function mediaUpdatePosition() {
  if (window.BiliLive?.isActive?.()) return;
  const c = roomClock();
  const d = Number(c ? c.duration : 0) || Number(audio.duration) || 0;
  const t = Number(c ? Math.min(c.pos, d || c.pos) : audio.currentTime) || 0;
  const rate = Number(audio.playbackRate) || 1;
  MediaPosition.duration = (d > 0 && Number.isFinite(d)) ? d : 0;
  MediaPosition.position = Math.max(0, Math.min(t, MediaPosition.duration || t));
  MediaPosition.rate = rate;
  mediaPush(false);
  if (!mediaSession || !("setPositionState" in mediaSession)) return;
  try {
    if (MediaPosition.duration > 0) {
      mediaSession.setPositionState({ duration: MediaPosition.duration,
                                      position: MediaPosition.position, playbackRate: rate });
    } else {
      mediaSession.setPositionState({ duration: 0, position: 0, playbackRate: rate });
    }
  } catch (e) {}
}
function mediaReset() {
  mediaInfo.title = "未在播放";
  mediaInfo.artist = "—";
  mediaInfo.album = "Galaxveil";
  mediaInfo.artwork = "";
  mediaState = "stopped";
  MediaPosition.duration = 0;
  MediaPosition.position = 0;
  MediaPosition.rate = 1;
  mediaPush(true);
  if (!mediaSession) return;
  try {
    mediaSession.metadata = null;
    mediaSession.playbackState = "none";
    if ("setPositionState" in mediaSession) mediaSession.setPositionState({ duration: 0, position: 0, playbackRate: 1 });
  } catch (e) {}
}
setupMediaActions();

function setupMediaActions() {
  if (!mediaSession) return;
  const bind = (action, fn) => {
    try { mediaSession.setActionHandler(action, fn); } catch (e) {}
  };
  bind("play", () => mediaAction("play"));
  bind("pause", () => mediaAction("pause"));
  bind("previoustrack", () => { prev(); });
  bind("nexttrack", () => { next(); });
  bind("stop", () => mediaAction("stop"));
  bind("seekto", (e) => {
    const t = Number(e.seekTime);
    if (!Number.isFinite(t)) return;
    if (roomActive() && typeof roomIntent === "function") roomIntent("seek", { time: t }, () => { audio.currentTime = t; });
    else audio.currentTime = t;
    mediaUpdatePosition();
  });
  bind("seekbackward", (e) => mediaAction("seekbackward", e));
  bind("seekforward", (e) => mediaAction("seekforward", e));
}
function mediaAction(action, detail) {
  if (!detail) detail = {};
  if (window.BiliLive?.isActive?.()) {
    if (action === "play") {
      if (!window.BiliLive.isPlaying?.()) window.BiliLive.togglePlay?.();
    } else if (action === "pause" || action === "stop") {
      if (window.BiliLive.isPlaying?.()) window.BiliLive.togglePlay?.();
    } else if (action === "prev") {
      prev();
    } else if (action === "next") {
      next();
    }
    return;
  }
  if (window.WatchRoom?.active) {
    if (action === "play") return roomIntent("play", {}, () => audio.play().catch(() => {}));
    if (action === "pause" || action === "stop") return roomIntent("pause", {}, () => audio.pause());
    if (action === "seekbackward" || action === "seekforward") {
      const clock = WatchRoom.clock();
      const offset = (Number(detail.seekOffset) || 10) * (action === "seekbackward" ? -1 : 1);
      const time = Math.max(0, Math.min(clock.pos + offset, clock.duration || Infinity));
      return roomIntent("seek", {time}, () => { audio.currentTime = time; });
    }
  }
  if (action === "play") audio.play().catch(() => {});
  else if (action === "pause" || action === "stop") audio.pause();
  else if (action === "prev") prev();
  else if (action === "next") next();
  else if (action === "seekbackward") audio.currentTime = Math.max(0, audio.currentTime - (Number(detail.seekOffset) || 10));
  else if (action === "seekforward") audio.currentTime = Math.min(audio.currentTime + (Number(detail.seekOffset) || 10), Number(audio.duration) || Infinity);
  mediaUpdatePosition();
}
function mediaSetLive(info, playing) {
  if (!info) return;
  const artUrl = info.artwork ? new URL(info.artwork, location.href).href : "";
  mediaInfo.title = info.title || "直播间";
  mediaInfo.artist = info.artist || "—";
  mediaInfo.album = info.album || "Galaxveil 直播";
  mediaInfo.artwork = artUrl;
  mediaState = playing ? "playing" : "paused";
  MediaPosition.duration = 0;
  MediaPosition.position = 0;
  MediaPosition.rate = 1;
  mediaPush(true);
  if (!mediaSession) return;
  try {
    if (window.MediaMetadata) {
      mediaSession.metadata = new MediaMetadata({
        title: mediaInfo.title,
        artist: mediaInfo.artist,
        album: mediaInfo.album,
        artwork: artUrl ? [
          { src: artUrl, sizes: "96x96", type: "image/jpeg" },
          { src: artUrl, sizes: "256x256", type: "image/jpeg" },
        ] : [],
      });
    }
    mediaSession.playbackState = mediaState;
    if ("setPositionState" in mediaSession) {
      mediaSession.setPositionState({ duration: 0, position: 0, playbackRate: 1 });
    }
  } catch (e) {}
}
function mediaClearLive() {
  const s = curSong();
  if (s && audio.src) {
    mediaUpdateMetadata(s);
    mediaUpdateState();
    mediaUpdatePosition();
  } else {
    mediaReset();
  }
}
window.MusicHubMedia = { action: mediaAction, push: mediaPush, setLive: mediaSetLive, clearLive: mediaClearLive };

// B站视频: 静音播放并跟随音频进度
let videoSyncTimer = null;
function setupVideo(s) {
  const box = $("lo-video");
  const vel = $("lo-video-el");
  const lyricEl = $("lo-lyric");
  const qSel = $("lo-quality");
  const partSel = $("lo-part");
  if (s && isLocalVideo(s)) {
    box.classList.remove("hidden");
    lyricEl.classList.add("hidden");
    $("lyric-overlay").classList.add("video-mode");
    resetCmtUI();
    stopDanmaku();
    qSel.classList.add("hidden");
    partSel.classList.add("hidden");
    setVideoSrc(s, null);
    startVideoSync();
  } else if (s && s.source === "bilibili") {
    box.classList.remove("hidden");
    lyricEl.classList.add("hidden");
    $("lyric-overlay").classList.add("video-mode");
    resetCmtUI();
    loadStats(s);
    loadQualities(s);
    loadParts(s);
    setVideoSrc(s, biliQn);
    startVideoSync();
    loadDanmaku(s);
  } else {
    resetCmtUI();
    stopVideoSync();
    stopDanmaku();
    box.classList.add("hidden");
    vel.removeAttribute("src");
    vel.dataset.key = "";
    $("lyric-overlay").classList.remove("video-mode");
    lyricEl.classList.remove("hidden");
    lyricEl.classList.add("solo");
    qSel.classList.add("hidden");
    partSel.classList.add("hidden");
    if (box.classList.contains("fs")) {
      box.classList.remove("fs");
      syncFsCtl(false);
      if (document.fullscreenElement && document.exitFullscreen)
        document.exitFullscreen().catch(() => {});
    }
  }
}

// 视频清晰度: biliQn 记录用户保存的目标档位; null 表示自动选择最高可用档位
let biliQn = null;
function setVideoSrc(s, qn) {
  const vel = $("lo-video-el");
  const resumeAt = audio.currentTime;
  const localVid = isLocalVideo(s);
  const watching = !localVid && window.WatchRoom && WatchRoom.active;
  let nextUrl = "";
  if (localVid) {
    nextUrl = withTok("/openfile?k=" + encodeURIComponent(s.extra.open_token));
  } else {
    let url = "/proxy?source=bilibili&id=" + encodeURIComponent(s.id) + "&kind=video";
    if (qn != null) url += "&qn=" + encodeURIComponent(qn);
    url += "&extra=" + encodeURIComponent(JSON.stringify(s.extra || {}));
    const sharedUrl = watching && WatchRoom.mediaUrl(s, "video", qn);
    nextUrl = sharedUrl || withTok(url);
  }
  const key = songKey(s);
  // 同源同清晰度去重, 避免 openLyric / loadQualities 重复打断正在缓冲的视频流
  if (vel.dataset.key === key && vel.getAttribute("src") === nextUrl) {
    if (watching && WatchRoom.updateVideoVisibility) WatchRoom.updateVideoVisibility(vel, true);
    return;
  }
  // 先停旧流并前置回收, 再赋值新 src, 避免新视频刚起播就被清空预缓冲
  try { vel.pause(); } catch (e) {}
  reclaimOnMedia();
  vel.dataset.key = key;
  vel.src = nextUrl;
  vel.muted = true;
  vel.load();
  vel.playbackRate = settings.rate || 1;
  syncNativeVideoActive();
  if (watching) {
    if (WatchRoom.updateVideoVisibility) WatchRoom.updateVideoVisibility(vel, true);
    return;
  }
  vel.addEventListener("loadedmetadata", function once() {
    vel.removeEventListener("loadedmetadata", once);
    vel.playbackRate = settings.rate || 1;
    try { vel.currentTime = resumeAt; } catch (e) {}
    if (audio.paused === false) vel.play().catch(() => {});
  });
}
async function loadQualities(s) {
  const qSel = $("lo-quality");
  qSel.innerHTML = "";
  qSel.classList.add("hidden");
  try {
    const url = window.WatchRoom && WatchRoom.isMember() ? WatchRoom.metadata("qualities", s) : "/api/bili/playinfo?id=" + encodeURIComponent(s.id) +
                "&extra=" + encodeURIComponent(JSON.stringify(s.extra || {}));
    const j = await (await fetch(url)).json();
    if (curSong() !== s) return;
    const qs = j.qualities || [];
    if (!qs.length) return;
    // 从高到低排序展示
    qs.sort((a, b) => b.qn - a.qn);
    // 保留用户保存的目标档位; 未指定时按上游实际返回的档位显示
    const picked = Number(j.picked) || 0;
    const chosen = biliQn == null
      ? (qs.find((q) => q.qn === picked) || qs[0])
      : (qs.find((q) => q.qn <= biliQn) || qs[qs.length - 1]);
    qSel.innerHTML = qs.map((q) =>
      '<option value="' + q.qn + '"' + (q.qn === chosen.qn ? " selected" : "") + '>' + esc(q.desc) + '</option>').join("");
    qSel.classList.remove("hidden");
    // 请求参数仍保留用户目标偏好; 但把当前视频实际请求改成回退后的档位，
    // 避免上游在目标档位不存在时自行返回一个高于目标的流。
    // 一起看模式下由房间状态统一控管清晰度, 不在起播途中擅自重载打断缓冲。
    if (!(window.WatchRoom && WatchRoom.active) && biliQn != null && chosen.qn !== biliQn) {
      setVideoSrc(s, chosen.qn);
    }
  } catch (e) { /* 拉取失败则不显示选择器 */ }
}

// 分P选择器: 拉取当前 BVID 的全部分P, 填充 #lo-part 下拉框
// 切换时以正确的 cid 重新调 playFeed, 使音频/视频均换到新分P
async function loadParts(s) {
  const partSel = $("lo-part");
  partSel.innerHTML = "";
  partSel.classList.add("hidden");
  try {
    const j = await api(window.WatchRoom && WatchRoom.isMember() ? WatchRoom.metadata("parts", s) : "/api/playlist?source=bilibili&ref=" + encodeURIComponent(s.id));
    const cur = curSong();
    if (!cur || cur.source !== "bilibili" || cur.id !== s.id) return;
    const parts = j.songs || [];
    if (parts.length <= 1) return;
    const curCid = (cur.extra || {}).cid;
    parts.forEach((p, i) => {
      const opt = document.createElement("option");
      const cid = (p.extra || {}).cid;
      opt.value = JSON.stringify(p.extra || {});
      opt.textContent = "P" + (i + 1) + " " + (p.title || "");
      if (cid && curCid && String(cid) === String(curCid)) opt.selected = true;
      partSel.appendChild(opt);
    });
    if (partSel.selectedIndex < 0 && partSel.options.length)
      partSel.options[0].selected = true;
    partSel.classList.remove("hidden");
  } catch (e) { /* 拉取失败不显示 */ }
}

$("lo-part").addEventListener("change", (e) => {
  const s = curSong();
  if (!s || s.source !== "bilibili" || state.index < 0) return;
  let extra;
  try { extra = JSON.parse(e.target.value); } catch (_) { return; }
  const newSong = Object.assign({}, s, { extra: extra });
  roomIntent("feed_part", { extra: extra, index: state.index }, () => {
    // 分P切换属于同一个 BVID 内换页: 直接替换 feed 当前项, 不新增队列项
    aq()[state.index] = newSong;
    playAt(state.index);
    roomRoomReloadVideo();
    renderQueue();
  });
});
function roomRoomReloadVideo() {
  if (!roomActive()) return;
  const s = curSong();
  if (!s || s.source !== "bilibili" || !lyricOpen || window.Listen.role !== "host") return;
  Listen.loadedVideoKey = "";
  setupVideo(s);
  Listen.loadedVideoKey = songKey(s) + "|" + (roomClock() ? roomClock().song_rev : 0) + "|" + (biliQn || 16);
}

// ---------------- B站弹幕 ----------------
let dmList = [];        // 已按 time 排序的弹幕
let dmPtr = 0;          // 下一个待发射的索引
let dmLastT = -1;       // 上帧时间, 用于检测 seek
let dmTimer = null;
let dmOn = true;         // 兼容: dmMode!=="off"
let dmMode = "full";     // full=全屏 / half=半屏(仅上半) / off=关闭
let dmScrollLanes = []; // 滚动轨道释放时间
let dmFixedLanes = {};  // 顶部/底部固定轨道
// 弹幕排版参数: 轨道行高与上下留白; 全屏模式铺满整个播放区(底部避开控件条)
const DM_LANE_H = 30;
const DM_TOP_PAD = 10;
const DM_BOTTOM_PAD = 76;
const DM_SPEED = 130;   // px/s
function stopDanmaku() {
  dmList = []; dmPtr = 0; dmLastT = -1;
  dmScrollLanes = []; dmFixedLanes = {};
  if (dmTimer) { clearInterval(dmTimer); dmTimer = null; }
  const c = $("lo-danmaku");
  if (c) c.innerHTML = "";
}
async function loadDanmaku(s) {
  stopDanmaku();
  try {
    const url = window.WatchRoom && WatchRoom.isMember() ? WatchRoom.metadata("danmaku", s) : "/api/bili/danmaku?id=" + encodeURIComponent(s.id) +
                "&extra=" + encodeURIComponent(JSON.stringify(s.extra || {}));
    const j = await (await fetch(url)).json();
    if (curSong() !== s) return;  // 已切到其他视频, 不覆盖新视频弹幕
    dmList = j.danmaku || [];
  } catch (e) {
    if (curSong() !== s) return;
    dmList = [];
  }
  applyDmMode();
  dmTimer = setInterval(danmakuTick, 120);
}
function dmLaneCount(H) {
  const hBox = (typeof H === "number" && H > 0) ? H : ($("lo-video")?.clientHeight || 0);
  const usable = Math.max(120, hBox - DM_TOP_PAD - DM_BOTTOM_PAD);
  const h = dmMode === "half" ? usable * 0.5 : usable;
  return Math.max(3, Math.floor(h / DM_LANE_H));
}
function ensureDmLanes(n) {
  if (dmScrollLanes.length === n) return;
  const next = new Array(n).fill(0);
  for (let i = 0; i < Math.min(n, dmScrollLanes.length); i++) next[i] = dmScrollLanes[i];
  dmScrollLanes = next;
}
function colorHex(n) {
  return "#" + ("000000" + (n >>> 0).toString(16)).slice(-6);
}
function spawnDanmaku(d, ctx) {
  const c = $("lo-danmaku");
  if (!c || !dmOn) return false;
  const maxCount = dmMode === "full" ? 60 : 32;
  const curCount = ctx ? ctx.activeCount : c.childElementCount;
  if (curCount >= maxCount) return false;
  const W = ctx ? ctx.W : ($("lo-video")?.clientWidth || 0);
  if (!W) return false;
  const now = ctx ? ctx.now : Date.now();
  const lanes = ctx ? ctx.lanes : dmLaneCount(ctx ? ctx.H : 0);
  ensureDmLanes(lanes);
  const target = ctx ? ctx.frag : c;
  // 行高 30px, 字号上限 24px, 避免大字号跨行压到相邻轨道
  const fs = Math.min(24, Math.max(16, (d.size || 25) * 0.8));
  const fixed = (d.mode === 4 || d.mode === 5);  // 4=底部, 5=顶部
  if (fixed) {
    const key = d.mode === 5 ? "top" : "bottom";
    const laneMap = dmFixedLanes[key] || (dmFixedLanes[key] = {});
    let lane = 0;
    while (lane < lanes && laneMap[lane] && laneMap[lane] > now) lane++;
    if (lane >= lanes || lane > 7) return false;  // 满则丢弃
    const until = now + 4200;
    laneMap[lane] = until;
    // 固定弹幕占用的水平带同步禁给滚动弹幕, 否则两者必然交叉重叠
    const idx = key === "top" ? lane : lanes - 1 - lane;
    if (idx >= 0 && idx < lanes) dmScrollLanes[idx] = Math.max(dmScrollLanes[idx], until);
    const el = document.createElement("div");
    el.className = "dm-item " + (key === "top" ? "dm-top" : "dm-bottom");
    el.textContent = d.text;
    el.style.color = (d.color && d.color !== 16777215) ? colorHex(d.color) : "#fff";
    el.style.fontSize = fs + "px";
    el.style.left = "0"; el.style.right = "0"; el.style.textAlign = "center";
    el.style.transform = "none";
    if (key === "top") el.style.top = (DM_TOP_PAD + lane * DM_LANE_H) + "px";
    else el.style.bottom = (46 + lane * DM_LANE_H) + "px";
    el.style.animationDuration = "4.2s";
    el.onanimationend = () => el.remove();
    target.appendChild(el);
    return true;
  }
  // 滚动弹幕: 只复用已释放的轨道, 没有空轨就丢弃(挤轨道必然重叠)
  let lane = -1;
  for (let i = 0; i < lanes; i++) {
    if (dmScrollLanes[i] <= now) { lane = i; break; }
  }
  if (lane < 0) return false;
  const w = measureDmWidth(d.text, fs);
  const dur = (W + w + 40) / DM_SPEED;
  // 占用到"整条弹幕完全进入画面"+间距为止: 同速前进, 之后不会追尾
  dmScrollLanes[lane] = now + ((w + 12) / DM_SPEED) * 1000;
  const el = document.createElement("div");
  el.className = "dm-item dm-scroll";
  el.textContent = d.text;
  el.style.color = (d.color && d.color !== 16777215) ? colorHex(d.color) : "#fff";
  el.style.fontSize = fs + "px";
  el.style.top = (DM_TOP_PAD + lane * DM_LANE_H) + "px";
  el.style.setProperty("--dm-travel", (W + w) + "px");
  el.style.animationDuration = dur.toFixed(2) + "s";
  el.onanimationend = () => el.remove();
  target.appendChild(el);
  return true;
}
function danmakuTick() {
  const c = $("lo-danmaku");
  if (c) c.classList.toggle("paused", audio.paused);
  if (!dmList.length || !c) return;
  const t = audio.currentTime;
  // seek 检测: 回退或大幅跳转会重置指针并清屏
  if (dmLastT < 0 || Math.abs(t - dmLastT) > 1.2) {
    dmPtr = 0;
    while (dmPtr < dmList.length && dmList[dmPtr].time < t) dmPtr++;
    dmScrollLanes = [];
    dmFixedLanes = {};
    c.innerHTML = "";
  }
  dmLastT = t;
  if (audio.paused || !dmOn || document.hidden) return;
  const box = $("lo-video");
  if (!box) return;
  const W = box.clientWidth;
  const H = box.clientHeight;
  if (!W || !H) return;
  const lanes = dmLaneCount(H);
  ensureDmLanes(lanes);
  const ctx = {
    W, H, lanes,
    now: Date.now(),
    frag: document.createDocumentFragment(),
    activeCount: c.childElementCount,
  };
  let guard = 0;
  while (dmPtr < dmList.length && dmList[dmPtr].time <= t && guard++ < 8) {
    if (spawnDanmaku(dmList[dmPtr], ctx)) ctx.activeCount++;
    dmPtr++;
  }
  if (ctx.frag.childNodes.length) c.appendChild(ctx.frag);
}
function applyDmMode() {
  dmOn = dmMode !== "off";
  const c = $("lo-danmaku");
  c.classList.toggle("off", dmMode === "off");
  c.classList.toggle("half", dmMode === "half");
  const btn = $("v-danmaku");
  btn.classList.toggle("on", dmOn);
  btn.classList.toggle("half", dmMode === "half");
  btn.title = "弹幕: " + (dmMode === "full" ? "全屏" : dmMode === "half" ? "半屏" : "关闭") + " (点击切换)";
  const badge = $("v-dm-badge");
  if (badge) {
    badge.textContent = dmMode === "full" ? "✓" : dmMode === "half" ? "半" : "✕";
    badge.classList.toggle("off", !dmOn);
  }
  const areaWrap = $("dm-pop-area");
  if (areaWrap) {
    areaWrap.querySelectorAll("[data-dm-area]").forEach((b) => {
      b.classList.toggle("active", b.dataset.dmArea === dmMode);
    });
  }
  if (!dmOn) c.innerHTML = "";
}
function closeDmSetPop() {
  const pop = $("dm-set-pop");
  if (pop) pop.classList.add("hidden");
  $("v-dm-set")?.setAttribute("aria-expanded", "false");
}
$("v-danmaku").addEventListener("click", (e) => {
  e.stopPropagation();
  dmMode = dmMode === "full" ? "half" : dmMode === "half" ? "off" : "full";
  applyDmMode();
  showVidCtl();
});
$("v-dm-set")?.addEventListener("click", (e) => {
  e.stopPropagation();
  const pop = $("dm-set-pop");
  if (!pop) return;
  const open = pop.classList.toggle("hidden") === false;
  $("v-dm-set").setAttribute("aria-expanded", String(open));
  showVidCtl();
});
$("dm-set-pop")?.addEventListener("click", (e) => {
  e.stopPropagation();
  const areaBtn = e.target.closest("[data-dm-area]");
  if (areaBtn) {
    dmMode = areaBtn.dataset.dmArea;
    applyDmMode();
    showVidCtl();
    return;
  }
  const modeBtn = e.target.closest("[data-dm-mode]");
  if (modeBtn) {
    $("dm-mode").value = modeBtn.dataset.dmMode;
    $("dm-pop-mode").querySelectorAll("[data-dm-mode]").forEach((b) => b.classList.toggle("active", b === modeBtn));
    showVidCtl();
    return;
  }
  const colorBtn = e.target.closest("[data-dm-color]");
  if (colorBtn) {
    $("dm-color").value = colorBtn.dataset.dmColor;
    $("dm-pop-color").querySelectorAll("[data-dm-color]").forEach((b) => b.classList.toggle("active", b === colorBtn));
    showVidCtl();
  }
});
document.addEventListener("pointerdown", (e) => {
  const pop = $("dm-set-pop");
  if (!pop || pop.classList.contains("hidden")) return;
  if (!pop.contains(e.target) && !$("v-dm-set")?.contains(e.target)) closeDmSetPop();
});
// 发送弹幕
async function sendDanmaku() {
  const s = curSong();
  if (!s || s.source !== "bilibili") return;
  const input = $("dm-input");
  const text = input.value.trim();
  if (!text) return;
  const mode = parseInt($("dm-mode").value, 10) || 1;
  const color = parseInt($("dm-color").value, 10) || 16777215;
  const btn = $("dm-btn");
  btn.disabled = true; btn.textContent = "…";
  try {
    const r = await fetch("/api/bili/send_dm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: s.id, extra: s.extra || {}, text: text,
        mode: mode, color: color, fontsize: 25,
        progress: audio.currentTime, length: Math.floor(audio.duration || 0),
      }),
    });
    const j = await r.json();
    if (j.ok) {
      input.value = "";
      // 本地立即上屏预览
      spawnDanmaku({ time: audio.currentTime, mode: mode, color: color, size: 25, text: text });
    } else {
      indicator('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="9"/><path d="M12 8v5M12 16v.5"/></svg>', j.error || "发送失败");
    }
  } catch (e) {
    indicator('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="9"/><path d="M12 8v5M12 16v.5"/></svg>', "网络错误");
  }
  btn.disabled = false; btn.textContent = "发送";
}
$("dm-btn").addEventListener("click", (e) => { e.stopPropagation(); sendDanmaku(); });
$("dm-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); sendDanmaku(); }
  e.stopPropagation();
});
$("dm-input").addEventListener("pointerdown", (e) => e.stopPropagation());
$("lo-quality").addEventListener("change", (e) => {
  const s = curSong();
  if (!s || s.source !== "bilibili") return;
  const qn = parseInt(e.target.value, 10) || null;
  biliQn = qn;
  settings.qn = biliQn;
  saveSettings();
  roomIntent("media_reload", { qn: qn || 16, reason: "quality_changed" }, () => setVideoSrc(s, qn));
});
// 倍速播放: 音频为主, 视频跟随
$("lo-speed").addEventListener("change", (e) => {
  const r = parseFloat(e.target.value) || 1;
  roomIntent("set_rate", { rate: r }, () => {
    settings.rate = r;
    audio.playbackRate = r;
    $("lo-video-el").playbackRate = r;
    saveSettings();
    showVidCtl();
  });
});

// 覆盖层进度条
const loSeek = { on: false };
// 拖动最多到第一秒/最后一秒, 避免拖到末尾触发切歌
function clampSeek(t, d) {
  if (!d) return 0;
  return Math.min(Math.max(t, 1), Math.max(d - 1, 0));
}
// seek 时长: 音频已加载用 audio.duration; 启动恢复未加载时回退歌单元数据
function seekDur() {
  const c = roomClock();
  if (c && c.duration) return c.duration;
  if (audio.duration) return audio.duration;
  const s = curSong();
  return (s && s.duration) || 0;
}
// 当前进度: 房间模式用权威时间轴, 否则音频未加载时用上次保存的进度
function curPos() {
  const c = roomClock();
  if (c) return c.pos;
  if (audio.src && audio.duration) return audio.currentTime;
  const s = curSong();
  if (s && settings.pos && settings.pos.key === songKey(s)) return settings.pos.time;
  return 0;
}
// 应用跳转: 音频未加载(启动恢复)时经 playAt 从目标进度加载并播放
function seekTo(ratio) {
  const d = seekDur();
  if (!d || state.index < 0) return;
  const t = clampSeek(ratio * d, d);
  roomIntent("seek", { time: t }, () => {
    if (!audio.src) {
      const s = curSong();
      settings.pos = { key: songKey(s), time: t };
      playAt(state.index);
    } else {
      audio.currentTime = t;
    }
  });
}
function bindSeekBar(barId, fillId, timeId) {
  const bar = $(barId);
  function ratioOf(e) {
    const r = bar.getBoundingClientRect();
    return Math.min(Math.max((e.clientX - r.left) / (r.width || 1), 0), 1);
  }
  function paint(r) {
    const d = seekDur();
    $(fillId).style.width = r * 100 + "%";
    $(timeId).textContent = fmt(clampSeek(r * d, d));
  }
  bar.addEventListener("pointerdown", (e) => {
    if (!seekDur()) return;
    loSeek.on = true;
    loSeek.ratio = ratioOf(e);
    bar.setPointerCapture(e.pointerId);
    bar.classList.add("dragging");
    paint(loSeek.ratio);
  });
  bar.addEventListener("pointermove", (e) => {
    if (!loSeek.on) return;
    loSeek.ratio = ratioOf(e);
    paint(loSeek.ratio);
  });
  function end() {
    if (!loSeek.on) return;
    loSeek.on = false;
    bar.classList.remove("dragging");
    seekTo(loSeek.ratio);
  }
  bar.addEventListener("pointerup", end);
  bar.addEventListener("pointercancel", end);
}
bindSeekBar("lo-seek-bar", "lo-seek-fill", "lo-t-cur");
bindSeekBar("v-seek-bar", "v-seek-fill", "v-t-cur");

function syncLoSeek() {
  if (!lyricOpen || loSeek.on) return;
  const c = roomClock();
  const d = c ? c.duration : (audio.duration || 0);
  const t = c ? c.pos : audio.currentTime;
  const pct = (d ? t / d * 100 : 0) + "%";
  $("lo-seek-fill").style.width = pct;
  $("v-seek-fill").style.width = pct;
  const cur = fmt(t), dur = fmt(d);
  $("lo-t-cur").textContent = cur;
  $("lo-t-dur").textContent = dur;
  $("v-t-cur").textContent = cur;
  $("v-t-dur").textContent = dur;
}
function startVideoSync() {
  const vel = $("lo-video-el");
  stopVideoSync();
  videoSyncTimer = setInterval(() => {
    if (!lyricOpen) return;
    const c = roomClock();
    // 房间模式: 只有房主本地可控视频跟随时间轴; 成员端远端流不可 seek, 只更新进度/歌词并明确降级。
    if (c) {
      syncLyric(); syncLoSeek();
      if (window.WatchRoom && WatchRoom.active) return;
      if (window.Listen.role === "host" && !vel.hasAttribute("src")) return;
      if (window.Listen.role === "host" && c.status === "playing" && !c.buffered) {
        if (vel.paused) vel.play().catch(() => {});
        if (Math.abs(vel.currentTime - c.pos) > 0.5 && vel.duration) {
          try { vel.currentTime = c.pos; } catch (e) {}
        }
      } else if (window.Listen.role === "host" && !vel.paused) vel.pause();
      return;
    }
    // 跟随音频播放状态与进度
    if (audio.paused) { if (!vel.paused) vel.pause(); }
    else { if (vel.paused) vel.play().catch(() => {}); }
    if (Math.abs(vel.currentTime - audio.currentTime) > 0.6 && vel.duration) {
      try { vel.currentTime = audio.currentTime; } catch (e) {}
    }
  }, 500);
}
function stopVideoSync() {
  if (videoSyncTimer) { clearInterval(videoSyncTimer); videoSyncTimer = null; }
}

// ---------------- B站视频触控交互 ----------------
// 亮度/音量/进度手势: 左右半屏分别绑定亮度/音量, 横向拖动统一 seek
let biliBrightness = 1;
const vidCtl = { hideTimer: null, lastTap: 0 };
function showVidCtl() {
  const box = $("lo-video");
  box.classList.add("show-ctl");
  clearTimeout(vidCtl.hideTimer);
  vidCtl.hideTimer = setTimeout(() => {
    const dmPopOpen = $("dm-set-pop") && !$("dm-set-pop").classList.contains("hidden");
    if (document.activeElement === $("dm-input") || dmPopOpen || box.querySelector(".set-select.open")) {
      showVidCtl();
      return;
    }
    box.classList.remove("show-ctl");  // 3 秒无移动/点击则隐藏所有按钮
  }, 3000);
}
$("lo-video").addEventListener("mouseenter", showVidCtl);
$("lo-video").addEventListener("mousemove", showVidCtl);
$("lo-video").addEventListener("touchstart", showVidCtl, { passive: true });
$("lo-video").addEventListener("focusin", showVidCtl);

// 清晰度选择器始终位于视频窗口内底栏, 无需随全屏移动
function syncFsCtl() {}

function indicator(icon, text, persist) {
  const el = $("lo-indicator");
  el.innerHTML = icon + "<span>" + text + "</span>";
  el.classList.add("on");
  clearTimeout(el._t);
  if (!persist) el._t = setTimeout(() => el.classList.remove("on"), 800);
}
function hideIndicator() {
  const el = $("lo-indicator");
  if (!el) return;
  clearTimeout(el._t);
  el.classList.remove("on");
}
const IC_BRIGHT = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>';
const IC_VOL = '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M3 9v6h4l5 5V4L7 9H3z"/><path d="M16 8a4 4 0 0 1 0 8" fill="none" stroke="currentColor" stroke-width="2"/></svg>';
const IC_FF = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M13 5l7 7-7 7M5 5l7 7-7 7"/></svg>';
const IC_RW = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M11 5L4 12l7 7M19 5l-7 7 7 7"/></svg>';

let deskHold3x = null;
function startDeskHold3x() {
  if (deskHold3x) return true;
  const vel = $("lo-video-el");
  const clockRate = window.WatchRoom?.active ? window.WatchRoom.clock()?.rate : 0;
  const prev = clockRate || settings.rate || audio.playbackRate || 1;
  if (window.WatchRoom?.active) {
    if (!window.WatchRoom.holdSpeed(true, prev)) return false;
    deskHold3x = { prev, roomManaged: true };
    indicator(IC_FF, "3.0× 倍速快进中", true);
    return true;
  }
  deskHold3x = { prev, roomManaged: false };
  audio.playbackRate = 3;
  if (vel) vel.playbackRate = 3;
  if (audio.paused) {
    audio.play().catch(() => {});
    if (vel && vel.src) vel.play().catch(() => {});
  }
  indicator(IC_FF, "3.0× 倍速快进中", true);
  return true;
}
function stopDeskHold3x() {
  if (!deskHold3x) return;
  const { prev, roomManaged } = deskHold3x;
  deskHold3x = null;
  if (roomManaged && window.WatchRoom?.active) {
    window.WatchRoom.holdSpeed(false);
  } else {
    const rate = prev || settings.rate || 1;
    audio.playbackRate = rate;
    const vel = $("lo-video-el");
    if (vel) vel.playbackRate = rate;
  }
  hideIndicator();
}
window.addEventListener("blur", () => {
  arrowRightHold.timer && clearTimeout(arrowRightHold.timer);
  arrowRightHold.timer = null;
  arrowRightHold.active = false;
  stopDeskHold3x();
  stopDyHold3x();
});

// 视频区域内活跃指针(供双指手势判断): pointerId -> {x0, y0, xc, yc}
const vidPts = new Map();
const videoGestureResetters = [];

function bindVideoGesture(el, side) {
  const st = { id: null, x0: 0, y0: 0, t0: 0, mode: null, base: 0, moved: false, holdTimer: null };
  function clearHoldTimer() {
    if (st.holdTimer) { clearTimeout(st.holdTimer); st.holdTimer = null; }
  }
  function cancelGesture() {
    clearHoldTimer();
    if (st.mode === "hold3x") stopDeskHold3x();
    if (st.mode === "seek") {
      loSeek.on = false;
      $("lo-seek-bar").classList.remove("dragging");
      syncLoSeek();
    }
    st.id = null; st.mode = null; st.moved = false; st.ratio = null;
    // 保留指针捕获到松手, 双指移出半屏后仍能收到结束事件
  }
  videoGestureResetters.push(cancelGesture);
  el.addEventListener("pointerdown", (e) => {
    if (deskVideoLocked) { showVidCtl(); return; }
    if (e.pointerType === "mouse" && e.button !== 0) return;
    try { el.setPointerCapture(e.pointerId); } catch (err) {}
    if (vidPts.size >= 2 || (st.id !== null && st.id !== e.pointerId)) {
      cancelGesture();
      return;
    }
    st.id = e.pointerId; st.x0 = e.clientX; st.y0 = e.clientY; st.ys = e.clientY; st.t0 = Date.now();
    st.mode = null; st.moved = false;
    const d = seekDur();
    st.base = d ? (curPos() / d) : 0;
    clearHoldTimer();
    const pid = e.pointerId;
    st.holdTimer = setTimeout(() => {
      st.holdTimer = null;
      if (st.id !== pid || st.moved || st.mode || vidPts.size >= 2 || deskVideoLocked) return;
      if (startDeskHold3x()) {
        st.mode = "hold3x";
        st.moved = true;
      }
    }, 350);
  });
  el.addEventListener("pointermove", (e) => {
    if (st.id !== e.pointerId) return;
    if (vidPts.size >= 2) { cancelGesture(); return; }
    if (st.mode === "hold3x") return;
    const dx = e.clientX - st.x0, dy = st.y0 - e.clientY;  // dy 向上为正
    if (!st.mode) {
      if (Math.abs(dx) < 10 && Math.abs(dy) < 10) return;
      clearHoldTimer();
      st.mode = Math.abs(dx) > Math.abs(dy) ? "seek" : "vert";
      st.moved = true;
    }
    if (st.mode === "seek") {
      const d = seekDur();
      if (!d) return;
      // 手势 seek 倍率: 降低灵敏度(约0.7倍), 全宽拖动约为 1.4 倍时长行程
      const ratio = Math.min(Math.max(st.base + dx * 0.7 / el.clientWidth, 0), 1);
      st.ratio = ratio;
      loSeek.on = true;
      $("lo-seek-fill").style.width = ratio * 100 + "%";
      $("v-seek-fill").style.width = ratio * 100 + "%";
      // 最多拖到第一秒/最后一秒, 避免拖到末尾触发切歌
      const target = clampSeek(ratio * d, d);
      $("lo-t-cur").textContent = fmt(target);
      $("v-t-cur").textContent = fmt(target);
      if (!(window.WatchRoom && WatchRoom.active) && audio.src && Math.abs(audio.currentTime - target) > 1.5) {
        audio.currentTime = target;
      }
      indicator(dx > 0 ? IC_FF : IC_RW, fmt(target));
    } else {
      const delta = dy / el.clientHeight;  // 上滑增大
      if (side === "left") {
        biliBrightness = Math.min(Math.max(0.2, biliBrightness + delta * 1.2), 1);
        $("lo-video-el").style.filter = "brightness(" + biliBrightness + ")";
        indicator(IC_BRIGHT, Math.round(biliBrightness * 100) + "%");
      } else {
        let v = Math.min(Math.max(audio.volume + delta * 1.2, 0), 1);
        audio.volume = v; audio.muted = false;
        $("vol-fill").style.height = v * 100 + "%";
        $("vol-val").textContent = Math.round(v * 100);
        settings.volume = v;
        indicator(IC_VOL, Math.round(v * 100) + "%");
      }
      st.y0 = e.clientY;  // 增量式, 避免跳变
    }
  });
  function end(e) {
    if (st.id !== e.pointerId) return;
    clearHoldTimer();
    if (e.type === "pointercancel" || vidPts.size >= 2) { cancelGesture(); return; }
    st.id = null;
    if (st.mode === "hold3x") {
      stopDeskHold3x();
    } else if (st.mode === "seek") {
      loSeek.on = false;
      $("lo-seek-bar").classList.remove("dragging");
      if (st.ratio != null && (!audio.src || (window.WatchRoom && WatchRoom.active))) seekTo(st.ratio);
    }
    else if (!st.moved) {
      // 无移动 = 单击: 双击暂停/播放, 单击显示控件
      const now = Date.now();
      if (now - vidCtl.lastTap < 320) {
        vidCtl.lastTap = 0;
        toggleAudioPlay();
      } else {
        vidCtl.lastTap = now;
        showVidCtl();
      }
    }
    st.mode = null; st.moved = false;
  }
  el.addEventListener("pointerup", end);
  el.addEventListener("pointercancel", end);
  el.addEventListener("lostpointercapture", (e) => {
    if (st.id === e.pointerId) cancelGesture();
  });
}
function toggleAudioPlay() {
  if (window.WatchRoom && WatchRoom.active && WatchRoom.toggle()) return;
  // 启动恢复后音频尚未加载(无 src): 走 playAt 加载并播放
  if (!audio.src) { if (aq().length) playAt(Math.max(0, state.index)); return; }
  roomIntent(audio.paused ? "play" : "pause", {}, () => {
    if (audio.paused) audio.play().catch(() => {}); else audio.pause();
  });
}
// 空格键: 暂停/播放; 左右方向键: 快退/快进 5 秒; 视频模式长按右方向键 3.0× 快进
let arrowRightHold = { timer: null, active: false };
document.addEventListener("keydown", (e) => {
  const t = e.target;
  if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable)) return;
  if (e.code === "Space" || e.key === " ") {
    e.preventDefault();
    toggleAudioPlay();
    return;
  }
  if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
    const d = seekDur();
    if (!d || state.index < 0) return;
    e.preventDefault();
    const inVideo = !$("lyric-overlay").classList.contains("hidden") && $("lyric-overlay").classList.contains("video-mode");
    if (e.key === "ArrowRight" && inVideo) {
      if (e.repeat) {
        if (!arrowRightHold.active) {
          clearTimeout(arrowRightHold.timer);
          arrowRightHold.timer = null;
          if (startDeskHold3x()) arrowRightHold.active = true;
        }
        return;
      }
      clearTimeout(arrowRightHold.timer);
      arrowRightHold.active = false;
      arrowRightHold.timer = setTimeout(() => {
        arrowRightHold.timer = null;
        if (startDeskHold3x()) arrowRightHold.active = true;
      }, 280);
      return;
    }
    const delta = e.key === "ArrowRight" ? 5 : -5;
    seekTo(clampSeek(curPos() + delta, d) / d);
    if (inVideo) showVidCtl();
  }
});
document.addEventListener("keyup", (e) => {
  if (e.key !== "ArrowRight") return;
  const wasTimer = !!arrowRightHold.timer;
  const wasActive = arrowRightHold.active;
  clearTimeout(arrowRightHold.timer);
  arrowRightHold.timer = null;
  arrowRightHold.active = false;
  if (wasActive) {
    stopDeskHold3x();
  } else if (wasTimer) {
    const d = seekDur();
    if (d && state.index >= 0) {
      seekTo(clampSeek(curPos() + 5, d) / d);
      if ($("lyric-overlay").classList.contains("video-mode")) showVidCtl();
    }
  }
});
bindVideoGesture($("lo-g-left"), "left");
bindVideoGesture($("lo-g-right"), "right");

// 双指滑动: 常规窗口双指左滑 -> 打开评论区; 小窗双指上滑 -> 全屏
(function bindTwoFinger() {
  const box = $("lo-video");
  let fired = false;
  box.addEventListener("pointerdown", (e) => {
    vidPts.set(e.pointerId, { x0: e.clientX, y0: e.clientY, xc: e.clientX, yc: e.clientY });
    if (vidPts.size >= 2) {
      fired = false;
      for (const reset of videoGestureResetters) reset();
    }
  });
  box.addEventListener("pointermove", (e) => {
    const p = vidPts.get(e.pointerId);
    if (p) { p.xc = e.clientX; p.yc = e.clientY; }
    if (vidPts.size < 2 || fired) return;
    let sumY = 0, sumX = 0;
    for (const q of vidPts.values()) { sumY += q.y0 - q.yc; sumX += q.xc - q.x0; }  // sumY 向上为正, sumX 向右为正
    const avgY = sumY / vidPts.size, avgX = sumX / vidPts.size;
    const cmtOpen = !$("lo-comments").classList.contains("hidden");
    // 小窗(评论区打开): 双指上滑 -> 全屏; 双指右滑 -> 关闭评论区
    if (box.classList.contains("mini")) {
      if (avgY > 60 && avgY > Math.abs(avgX)) {
        fired = true;
        $("mini-fs").click();
      } else if (cmtOpen && avgX > 60 && avgX > Math.abs(avgY)) {
        fired = true;
        swipeCloseComments();
      }
      return;
    }
    // 全屏: 双指右滑 -> 关闭评论区
    if (cmtOpen) {
      if (avgX > 60 && avgX > Math.abs(avgY)) {
        fired = true;
        swipeCloseComments();
      }
      return;
    }
    // 常规窗口: 双指左滑 -> 打开评论区
    if (avgX < -60 && Math.abs(avgX) > Math.abs(avgY)) {
      fired = true;
      openComments();
    }
  });
  function up(e) { vidPts.delete(e.pointerId); if (vidPts.size < 2) fired = false; }
  box.addEventListener("pointerup", up);
  box.addEventListener("pointercancel", up);
})();

// 评论区打开时: 双指右滑关闭评论区(与小窗/全屏内手势统一)
// 右滑与"收起"按钮共用的关闭逻辑
function swipeCloseComments() {
  closeComments();
  showVidCtl();
}
(function bindCmtSwipeClose() {
  const ov = $("lyric-overlay");
  const pts = new Map();
  let fired = false;
  ov.addEventListener("pointerdown", (e) => {
    if ($("lo-comments").classList.contains("hidden")) return;
    // 视频区域由 bindTwoFinger 单独处理(避免重复触发)
    if (e.target.closest("#lo-video")) return;
    // 按钮/输入框等交互元素上不起作用: setPointerCapture 会把 click 重定向到覆盖层, 导致按钮失效
    if (e.target.closest("button,select,input,a,.lo-cmt-item,.lo-rel-item")) return;
    pts.set(e.pointerId, { x0: e.clientX, y0: e.clientY, xc: e.clientX, yc: e.clientY });
    if (pts.size >= 2) fired = false;
    try { ov.setPointerCapture(e.pointerId); } catch (err) {}
  });
  ov.addEventListener("pointermove", (e) => {
    const p = pts.get(e.pointerId);
    if (p) { p.xc = e.clientX; p.yc = e.clientY; }
    if (pts.size < 2 || fired) return;
    let sumY = 0, sumX = 0;
    for (const q of pts.values()) { sumY += q.y0 - q.yc; sumX += q.xc - q.x0; }  // 向右为正
    const avgX = sumX / pts.size, avgY = sumY / pts.size;
    if (avgX > 60 && avgX > Math.abs(avgY)) {
      fired = true;
      swipeCloseComments();
    }
  });
  function up(e) { pts.delete(e.pointerId); if (pts.size < 2) fired = false; }
  ov.addEventListener("pointerup", up);
  ov.addEventListener("pointercancel", up);
})();

// ---------------- 点赞 / 投币 / 评论区 ----------------
function fmtCount(n) {
  n = n || 0;
  return n >= 10000 ? (n / 10000).toFixed(1).replace(/\.0$/, "") + "万" : String(n);
}
let biliStat = null;   // 当前视频统计 {like, coin, liked, coined}
function resetCmtUI() {
  closeComments();
  biliStat = null;
  $("v-like").classList.remove("liked");
  $("v-coin").classList.remove("coined");
  $("v-like-n").textContent = "0";
  $("v-coin-n").textContent = "0";
  $("v-cmt-n").textContent = "0";
  syncDeskUpHeader(curSong());
}
async function loadStats(s) {
  try {
    const url = window.WatchRoom && WatchRoom.isMember() ? WatchRoom.metadata("stats", s) : "/api/bili/stats?id=" + encodeURIComponent(s.id) +
                "&extra=" + encodeURIComponent(JSON.stringify(s.extra || {}));
    const j = await (await fetch(url)).json();
    if (curSong() !== s || j.error || !j.aid) return;
    biliStat = j;
    $("v-like-n").textContent = fmtCount(j.like);
    $("v-coin-n").textContent = fmtCount(j.coin);
    $("v-cmt-n").textContent = fmtCount(j.reply);
    $("v-like").classList.toggle("liked", !!j.liked);
    $("v-coin").classList.toggle("coined", !!j.coined);
    paintDeskUpFollow(!!j.following, !!j.is_self, true);
  } catch (e) { /* 静默失败 */ }
}
const DESK_LIKE_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round"><path d="M7 22V11l5-9c1.4.3 2.2 1.4 2.2 2.9L13.5 9H19c1.2 0 2.1 1.1 1.8 2.3l-1.6 8A2 2 0 0 1 17.2 21H7Z"/><path d="M7 11H4a1 1 0 0 0-1 1v9a1 1 0 0 0 1 1h3"/></svg>';
let deskLikeBusy = false;
$("v-like").addEventListener("click", async (e) => {
  e.stopPropagation();
  const s = curSong();
  if (!s || s.source !== "bilibili" || deskLikeBusy) return;
  const want = !(biliStat && biliStat.liked);
  deskLikeBusy = true;
  try {
    const r = await fetch("/api/bili/like", { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: s.id, extra: s.extra || {}, like: want ? 1 : 0 }) });
    const j = await r.json();
    if (curSong() !== s) return;  // 已切换视频: 迟到响应不得改写当前状态
    if (j.ok) {
      if (!biliStat) biliStat = { like: 0, coin: 0, liked: false, coined: 0 };
      biliStat.liked = want;
      biliStat.like = Math.max(0, Number(biliStat.like || 0) + (want ? 1 : -1));
      $("v-like").classList.toggle("liked", want);
      $("v-like-n").textContent = fmtCount(biliStat.like);
      indicator('<svg viewBox="0 0 24 24" fill="none" stroke="' + (want ? "#fb7299" : "#ffffff") + '" stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round"><path d="M7 22V11l5-9c1.4.3 2.2 1.4 2.2 2.9L13.5 9H19c1.2 0 2.1 1.1 1.8 2.3l-1.6 8A2 2 0 0 1 17.2 21H7Z"/><path d="M7 11H4a1 1 0 0 0-1 1v9a1 1 0 0 0 1 1h3"/></svg>', want ? "点赞成功" : "已取消点赞");
    } else toast(j.error || (want ? "点赞失败" : "取消点赞失败"));
  } catch (err) { toast("网络错误"); }
  finally { deskLikeBusy = false; }
  showVidCtl();
});
$("v-coin").addEventListener("click", (e) => {
  e.stopPropagation();
  const s = curSong();
  if (!s || s.source !== "bilibili") return;
  if (biliStat && Number(biliStat.coined) >= 2) { toast("已经投过 2 枚硬币啦"); return; }
  showCoinMenu(s);
  showVidCtl();
});
// 居中投币弹窗(与移动端共用界面: 现有硬币 / 1或2硬币 / 同时点赞内容 / 投币确认)
let deskCoinTarget = null;
let deskCoinSelected = 2;
let deskCoinBalance = null;
let deskCoinSending = false;
function paintDeskCoinBalance() {
  const el = $("coin-balance");
  if (!el) return;
  if (deskCoinBalance != null && Number.isFinite(Number(deskCoinBalance))) {
    el.innerHTML = "(现有硬币: <b>" + esc(String(deskCoinBalance)) + "</b>)";
  } else {
    el.textContent = "";
  }
}
function selectDeskCoinCount(n) {
  deskCoinSelected = n === 1 ? 1 : 2;
  document.querySelectorAll("#coin-panel .mh-coin-card").forEach((c) => {
    c.classList.toggle("active", Number(c.dataset.coinN) === deskCoinSelected);
  });
}
function closeCoinModal() {
  const mask = $("coin-mask");
  if (mask) mask.classList.add("hidden");
  deskCoinTarget = null;
}
async function showCoinMenu(s) {
  hideCtx();
  deskCoinTarget = s;
  const mask = $("coin-mask");
  if (!mask) return;
  const mount = document.fullscreenElement || document.body;
  if (mask.parentNode !== mount) mount.appendChild(mask);
  const already = Number(biliStat && biliStat.coined) || 0;
  const maxAdd = already >= 1 ? 1 : 2;
  const card2 = document.querySelector('#coin-panel .mh-coin-card[data-coin-n="2"]');
  if (card2) card2.disabled = maxAdd < 2;
  selectDeskCoinCount(maxAdd >= 2 ? 2 : 1);
  const likeBox = $("coin-like");
  if (likeBox) likeBox.checked = !(biliStat && biliStat.liked);
  const hint = $("coin-hint");
  if (hint) hint.textContent = already ? ("已投 " + already + " 枚，最多再投 1 枚") : "";
  paintDeskCoinBalance();
  mask.classList.remove("hidden");
  try {
    const st = await api("/api/bili/status");
    if (st && st.logged_in && st.money != null) {
      deskCoinBalance = st.money;
      paintDeskCoinBalance();
    }
  } catch (e) {}
}
async function doCoin(s, n, selectLike) {
  if (deskCoinSending) return;
  deskCoinSending = true;
  const btn = $("coin-submit");
  if (btn) { btn.disabled = true; btn.textContent = "投币中…"; }
  try {
    const r = await fetch("/api/bili/coin", { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: s.id, extra: s.extra || {}, multiply: n, select_like: selectLike ? 1 : 0 }) });
    const j = await r.json();
    if (curSong() !== s) { closeCoinModal(); return; }  // 已切换视频: 迟到响应不得改写当前状态
    if (j.ok) {
      if (biliStat) {
        biliStat.coined = Number(biliStat.coined || 0) + n;
        biliStat.coin = Number(biliStat.coin || 0) + n;
        if (selectLike && !biliStat.liked) {
          biliStat.liked = true;
          biliStat.like = Number(biliStat.like || 0) + 1;
          $("v-like").classList.add("liked");
          $("v-like-n").textContent = fmtCount(biliStat.like);
        }
      }
      if (deskCoinBalance != null && Number.isFinite(Number(deskCoinBalance))) {
        deskCoinBalance = Math.max(0, Number((Number(deskCoinBalance) - n).toFixed(1)));
      }
      $("v-coin").classList.add("coined");
      $("v-coin-n").textContent = fmtCount(biliStat ? biliStat.coin : 0);
      closeCoinModal();
      indicator('<svg viewBox="0 0 24 24" fill="none" stroke="#23ade5" stroke-width="1.7"><circle cx="12" cy="12" r="9"/><text x="12" y="16.2" text-anchor="middle" font-size="11.5" font-weight="700" fill="#23ade5" stroke="none">币</text></svg>', "投币成功 ×" + n + (selectLike ? "（已同时点赞）" : ""));
    } else toast(j.error || "投币失败");
  } catch (err) { toast("网络错误"); }
  finally {
    deskCoinSending = false;
    if (btn) { btn.disabled = false; btn.textContent = "投币"; }
  }
  showVidCtl();
}
$("coin-close")?.addEventListener("click", closeCoinModal);
$("coin-mask")?.addEventListener("click", (e) => {
  if (e.target === e.currentTarget) closeCoinModal();
});
$("coin-panel")?.addEventListener("click", (e) => {
  e.stopPropagation();
  const card = e.target.closest(".mh-coin-card");
  if (card && !card.disabled) selectDeskCoinCount(Number(card.dataset.coinN));
});
$("coin-submit")?.addEventListener("click", () => {
  const s = deskCoinTarget || curSong();
  if (!s || s.source !== "bilibili") { closeCoinModal(); return; }
  const selectLike = !!($("coin-like") && $("coin-like").checked);
  doCoin(s, deskCoinSelected, selectLike);
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && $("coin-mask") && !$("coin-mask").classList.contains("hidden")) {
    closeCoinModal();
  }
});

// 评论区
let cmtPage = 0, cmtEnd = false, cmtLoading = false, cmtSort = 2;
let cmtRequestId = 0;
function cmtTime(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000), now = new Date();
  const diff = (now - d) / 1000;
  if (diff < 3600) return Math.max(1, Math.floor(diff / 60)) + "分钟前";
  if (diff < 86400) return Math.floor(diff / 3600) + "小时前";
  if (diff < 86400 * 30) return Math.floor(diff / 86400) + "天前";
  return (d.getMonth() + 1) + "月" + d.getDate() + "日";
}
let cmtItems = [];      // 当前已加载的一级评论
let cmtAid = 0;         // 当前视频 aid
let cmtMyMid = "";      // 当前登录用户 mid(用于判断自己的评论)
let cmtReplyTo = null;  // {root, parent, name, isSub} 回复目标

function findCmtByRpid(rpid) {
  const key = String(rpid);
  for (const c of cmtItems) {
    if (String(c.rpid) === key) return { item: c, root: c, isSub: false };
    for (const sub of (c.sub_replies || [])) {
      if (String(sub.rpid) === key) return { item: sub, root: c, isSub: true };
    }
  }
  return null;
}

function renderSubReplyEl(sub, rootRpid) {
  const el = document.createElement("div");
  el.className = "lo-cmt-sub-item";
  el.dataset.rpid = sub.rpid;
  el.dataset.root = rootRpid;
  const mine = cmtMyMid && String(sub.mid) === cmtMyMid;
  el.innerHTML =
    '<img class="lo-cmt-sub-face" loading="lazy" referrerpolicy="no-referrer" src="' + esc(proxyImgUrl(sub.face || "")) + '" onerror="this.style.visibility=\'hidden\'">' +
    '<div class="lo-cmt-body"><div class="lo-cmt-name">' + esc(sub.name) + (mine ? ' <span class="lo-cmt-mine">我</span>' : "") + '</div>' +
    '<div class="lo-cmt-msg">' + esc(sub.msg) + '</div>' +
    '<div class="lo-cmt-meta"><span>' + cmtTime(sub.time) + '</span>' +
    '<button class="lo-cmt-like' + (sub.liked ? " on" : "") + '" data-act="like">' + DESK_LIKE_SVG + '<b>' + fmtCount(sub.like) + '</b></button>' +
    '<button class="lo-cmt-reply" data-act="reply">回复</button>' +
    (mine ? '<button class="lo-cmt-del" data-act="del">删除</button>' : "") +
    '</div></div>';
  return el;
}

function paintSubReplies(c, itemEl) {
  let box = itemEl.querySelector(".lo-cmt-subs");
  const subs = c.sub_replies || [];
  const total = Math.max(Number(c._subTotal || c.reply || 0), subs.length);
  if (!subs.length && !total) {
    if (box) box.remove();
    return;
  }
  if (!box) {
    box = document.createElement("div");
    box.className = "lo-cmt-subs";
    itemEl.querySelector(".lo-cmt-body").appendChild(box);
  }
  box.innerHTML = "";
  for (const sub of subs) box.appendChild(renderSubReplyEl(sub, c.rpid));
  const remain = total - subs.length;
  const hasMore = c._subPage ? !c._subEnd : (total > subs.length || (total > 0 && !subs.length));
  if (hasMore) {
    const moreBtn = document.createElement("button");
    moreBtn.type = "button";
    moreBtn.className = "lo-cmt-sub-more";
    moreBtn.dataset.act = "more-replies";
    moreBtn.textContent = c._subLoading
      ? "回复加载中…"
      : (c._subPage
          ? (remain > 0 ? "查看更多回复（剩余 " + fmtCount(remain) + " 条）" : "查看更多回复")
          : ("展开共 " + fmtCount(total) + " 条回复"));
    moreBtn.disabled = !!c._subLoading;
    box.appendChild(moreBtn);
  }
}

async function loadSubReplies(c, itemEl, reset) {
  const s = curSong();
  if (!s || s.source !== "bilibili" || !c || c._subLoading) return;
  const nextPage = reset ? 1 : ((c._subPage || 0) + 1);
  c._subLoading = true;
  paintSubReplies(c, itemEl);
  try {
    const base = window.WatchRoom && WatchRoom.isMember()
      ? WatchRoom.metadata("cmt_replies", s) + "&root=" + encodeURIComponent(c.rpid) + "&page=" + nextPage + "&size=10"
      : "/api/bili/cmt_replies?id=" + encodeURIComponent(s.id) +
        "&extra=" + encodeURIComponent(JSON.stringify(s.extra || {})) +
        "&root=" + encodeURIComponent(c.rpid) + "&page=" + nextPage + "&size=10";
    const j = await (await fetch(base)).json();
    if (curSong() !== s) return;
    if (j.error) throw new Error(j.error);
    if (j.my_mid) cmtMyMid = String(j.my_mid);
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
    const replyBtn = itemEl.querySelector(":scope > .lo-cmt-body > .lo-cmt-meta .lo-cmt-reply");
    if (replyBtn) replyBtn.textContent = "回复" + (c.reply ? " " + fmtCount(c.reply) : "");
  } catch (e) {
    toast("回复加载失败");
  } finally {
    c._subLoading = false;
    if (itemEl.isConnected) paintSubReplies(c, itemEl);
  }
}

function renderCmtItem(c) {
  c.sub_replies = Array.isArray(c.sub_replies) ? c.sub_replies : [];
  c._subPage = 0;
  c._subTotal = Number(c.reply || 0);
  c._subEnd = false;
  c._subLoading = false;
  const el = document.createElement("div");
  el.className = "lo-cmt-item";
  el.dataset.rpid = c.rpid;
  const mine = cmtMyMid && String(c.mid) === cmtMyMid;
  el.innerHTML =
    '<img class="lo-cmt-face" loading="lazy" referrerpolicy="no-referrer" src="' + esc(proxyImgUrl(c.face || "")) + '" onerror="this.style.visibility=\'hidden\'">' +
    '<div class="lo-cmt-body"><div class="lo-cmt-name">' + esc(c.name) + (mine ? ' <span class="lo-cmt-mine">我</span>' : "") + '</div>' +
    '<div class="lo-cmt-msg">' + esc(c.msg) + '</div>' +
    '<div class="lo-cmt-meta"><span>' + cmtTime(c.time) + '</span>' +
    '<button class="lo-cmt-like' + (c.liked ? " on" : "") + '" data-act="like">' + DESK_LIKE_SVG + '<b>' + fmtCount(c.like) + '</b></button>' +
    '<button class="lo-cmt-reply" data-act="reply">回复' + (c.reply ? " " + fmtCount(c.reply) : "") + '</button>' +
    (mine ? '<button class="lo-cmt-del" data-act="del">删除</button>' : "") +
    '</div></div>';
  paintSubReplies(c, el);
  return el;
}
let cmtNextCursor = 0;
let cmtSeenRpids = new Set();
async function loadComments(more) {
  const s = curSong();
  if (!s || s.source !== "bilibili" || cmtTab !== "c" || (more && (cmtLoading || cmtEnd))) return;
  const requestId = ++cmtRequestId, sort = cmtSort, page = more ? cmtPage + 1 : 1;
  const nextCur = more ? Number(cmtNextCursor || 0) : 0;
  const current = () => requestId === cmtRequestId && curSong() === s && cmtTab === "c" && cmtSort === sort;
  cmtLoading = true;
  const list = $("lo-cmt-list");
  if (!more) {
    list.innerHTML = '<div class="lo-cmt-empty">加载中…</div>';
    cmtPage = 0;
    cmtNextCursor = 0;
    cmtSeenRpids = new Set();
    cmtEnd = false;
  }
  try {
    const curParam = "&sort=" + sort + "&page=" + page + "&next=" + nextCur;
    const url = window.WatchRoom && WatchRoom.isMember() ? WatchRoom.metadata("comments", s) + curParam : "/api/bili/comments?id=" + encodeURIComponent(s.id) +
                "&extra=" + encodeURIComponent(JSON.stringify(s.extra || {})) +
                curParam;
    const j = await (await fetch(url)).json();
    if (!current()) return;
    if (j.error) throw new Error(j.error);
    cmtPage = page;
    cmtNextCursor = Number(j.next || 0);
    cmtAid = j.aid || cmtAid;
    cmtMyMid = String(j.my_mid || cmtMyMid || "");
    const items = j.comments || [];
    if (!more) { list.innerHTML = ""; cmtItems = []; cmtSeenRpids = new Set(); }
    let added = 0;
    for (const c of items) {
      const k = String(c.rpid);
      if (cmtSeenRpids.has(k)) continue;
      cmtSeenRpids.add(k);
      added++;
      cmtItems.push(c);
      list.appendChild(renderCmtItem(c));
    }
    if (!cmtItems.length && !more) list.innerHTML = '<div class="lo-cmt-empty">暂无评论</div>';
    cmtEnd = !!(j.is_end || j.cursor) || (more && added === 0) || (more && !cmtNextCursor);
  } catch (e) {
    if (current() && !more) list.innerHTML = '<div class="lo-cmt-empty">评论加载失败</div>';
  } finally {
    if (requestId === cmtRequestId) cmtLoading = false;
  }
}
// 评论与楼中楼回复操作(展开回复 / 回复 / 点赞 / 删除)
$("lo-cmt-list").addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-act]");
  if (!btn) return;
  e.stopPropagation();
  const rootEl = btn.closest(".lo-cmt-item");
  if (!rootEl) return;
  const s = curSong();
  if (!s) return;
  if (btn.dataset.act === "more-replies") {
    const rootCmt = cmtItems.find((x) => String(x.rpid) === rootEl.dataset.rpid);
    if (rootCmt) loadSubReplies(rootCmt, rootEl, false);
    return;
  }
  const subEl = btn.closest(".lo-cmt-sub-item");
  const targetEl = subEl || rootEl;
  const found = findCmtByRpid(targetEl.dataset.rpid);
  if (!found) return;
  const { item: c, root, isSub } = found;
  if (btn.dataset.act === "reply") {
    cmtReplyTo = { root: root.rpid, parent: c.rpid, name: c.name, isSub };
    const tip = $("cmt-reply-tip");
    tip.innerHTML = '回复 <b>@' + esc(c.name) + '</b> <button id="cmt-reply-x" title="取消回复">✕</button>';
    tip.classList.remove("hidden");
    $("cmt-text").focus();
    return;
  }
  if (btn.dataset.act === "del") {
    if (!await showConfirm("确定删除这条评论？")) return;
    btn.disabled = true;
    try {
      const j = await postJSON("/api/bili/cmt_del", {
        id: s.id, extra: s.extra || {}, rpid: c.rpid });
      if (j.ok) {
        toast("已删除");
        if (isSub) {
          root.sub_replies = (root.sub_replies || []).filter((x) => String(x.rpid) !== String(c.rpid));
          root.reply = Math.max(0, Number(root.reply || 0) - 1);
          root._subTotal = Math.max(root.sub_replies.length, Number(root._subTotal || 0) - 1);
          paintSubReplies(root, rootEl);
        } else {
          rootEl.remove();
          cmtItems = cmtItems.filter((x) => String(x.rpid) !== String(c.rpid));
        }
      } else {
        toast(j.error || "删除失败");
        btn.disabled = false;
      }
    } catch (err) { toast("删除失败"); btn.disabled = false; }
    return;
  }
  // 点赞
  const want = !c.liked;
  btn.disabled = true;
  try {
    const j = await postJSON("/api/bili/cmt_like", {
      id: s.id, extra: s.extra || {}, rpid: c.rpid, like: want ? 1 : 0 });
    if (j.ok) {
      c.liked = want;
      c.like = Math.max(0, Number(c.like || 0) + (want ? 1 : -1));
      btn.classList.toggle("on", c.liked);
      btn.querySelector("b").textContent = fmtCount(c.like);
    } else {
      toast(j.error || "点赞失败");
    }
  } catch (err) { toast("点赞失败"); }
  btn.disabled = false;
});
// 取消回复目标
$("cmt-reply-tip").addEventListener("click", (e) => {
  if (e.target.id === "cmt-reply-x") {
    cmtReplyTo = null;
    e.currentTarget.classList.add("hidden");
  }
});
// 发表评论 / 回复(支持回复一级评论与回复楼中楼子评论)
let cmtSending = false;
async function sendComment() {
  const s = curSong();
  if (!s || s.source !== "bilibili") return;
  const inp = $("cmt-text");
  let text = inp.value.trim();
  if (!text || cmtSending) return;
  const replyCtx = cmtReplyTo ? Object.assign({}, cmtReplyTo) : null;
  if (replyCtx && replyCtx.isSub && replyCtx.name && !text.startsWith("回复 @")) {
    text = "回复 @" + replyCtx.name + " :" + text;
  }
  cmtSending = true;
  $("cmt-send").disabled = true;
  try {
    const j = await postJSON("/api/bili/cmt_post", {
      id: s.id, extra: s.extra || {}, text,
      root: replyCtx ? replyCtx.root : 0,
      parent: replyCtx ? replyCtx.parent : 0 });
    if (j.ok) {
      inp.value = "";
      cmtReplyTo = null;
      $("cmt-reply-tip").classList.add("hidden");
      toast("发送成功");
      if (replyCtx && replyCtx.root) {
        const rootCmt = cmtItems.find((x) => String(x.rpid) === String(replyCtx.root));
        const rootEl = $("lo-cmt-list").querySelector('.lo-cmt-item[data-rpid="' + replyCtx.root + '"]');
        if (rootCmt && rootEl) {
          rootCmt.reply = Number(rootCmt.reply || 0) + 1;
          rootCmt._subTotal = Math.max(Number(rootCmt._subTotal || 0) + 1, rootCmt.reply);
          loadSubReplies(rootCmt, rootEl, true);
        } else {
          loadComments(false);
        }
      } else {
        loadComments(false);
      }
    } else {
      toast(j.error || "发送失败");
    }
  } catch (e) { toast("发送失败"); }
  cmtSending = false;
  $("cmt-send").disabled = false;
}
$("cmt-send").addEventListener("click", (e) => { e.stopPropagation(); sendComment(); });
$("cmt-text").addEventListener("keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); sendComment(); }
  e.stopPropagation();
});
$("cmt-text").addEventListener("pointerdown", (e) => e.stopPropagation());
function openComments() {
  const box = $("lo-video");
  const panel = $("lo-comments");
  // 全屏时只有全屏元素的子孙会被渲染, 需把评论面板移入视频元素内(视频保持全屏, 面板右侧覆盖)
  if (box.classList.contains("fs")) {
    if (panel.parentElement !== box) box.appendChild(panel);
  } else {
    if (panel.parentElement !== $("lo-video").parentElement) {
      $("lo-video").parentElement.appendChild(panel);
    }
    // 小窗与评论区顶部对齐到视频窗口当前顶部
    const top = Math.round(box.getBoundingClientRect().top);
    document.documentElement.style.setProperty("--cmt-top", top + "px");
    box.classList.add("mini");
  }
  panel.classList.remove("hidden");
  $("lyric-overlay").classList.add("cmt-open");
  switchCmtTab("c");
  showVidCtl();
}
// 评论区/相关推荐 标签切换
let cmtTab = "c";
function switchCmtTab(t) {
  cmtRequestId++;
  cmtLoading = false;
  relatedLoadedFor = null;
  cmtTab = t;
  $("cmt-tab-c").classList.toggle("active", t === "c");
  $("cmt-tab-r").classList.toggle("active", t === "r");
  $("cmt-sort").classList.toggle("hidden", t !== "c");
  if (t === "c") loadComments(false);
  else loadRelated();
}
$("cmt-tab-c").addEventListener("click", (e) => { e.stopPropagation(); switchCmtTab("c"); });
$("cmt-tab-r").addEventListener("click", (e) => { e.stopPropagation(); loadRelated(true); });
// 评论排序: 最热/最新
$("cmt-sort").addEventListener("click", (e) => {
  const b = e.target.closest(".cs-btn");
  if (!b) return;
  e.stopPropagation();
  const v = parseInt(b.dataset.sort, 10);
  if (v === cmtSort) return;
  cmtSort = v;
  for (const x of $("cmt-sort").querySelectorAll(".cs-btn")) x.classList.toggle("active", x === b);
  loadComments(false);
});
let relatedLoadedFor = null;
async function loadRelated(toggle) {
  const s = curSong();
  if (!s || s.source !== "bilibili") return;
  if (cmtTab !== "r") { switchCmtTab("r"); return; }
  if (toggle && relatedLoadedFor === s) return;
  const requestId = ++cmtRequestId;
  const current = () => requestId === cmtRequestId && curSong() === s && cmtTab === "r";
  cmtLoading = false;
  const list = $("lo-cmt-list");
  list.innerHTML = '<div class="lo-cmt-empty">推荐加载中…</div>';
  try {
    const j = await api("/api/bili/recommend?bvid=" + encodeURIComponent(s.id) + "&limit=30");
    if (!current()) return;
    if (j.error) throw new Error(j.error);
    const songs = j.songs || [];
    relatedLoadedFor = s;
    if (!songs.length) { list.innerHTML = '<div class="lo-cmt-empty">暂无相关推荐</div>'; return; }
    list.innerHTML = "";
    for (const r of songs) {
      const el = document.createElement("div");
      el.className = "lo-rel-item";
      el.innerHTML =
        '<img class="lo-rel-cover" loading="lazy" src="' + esc(coverSrc(r)) + '" onerror="this.style.visibility=\'hidden\'">' +
        '<div class="lo-rel-meta"><div class="lo-rel-title">' + esc(r.title) + "</div>" +
        '<div class="lo-rel-sub">' + esc(r.artist || "") +
        (r.duration ? " · " + fmt(r.duration) : "") + "</div></div>";
      el.addEventListener("click", () => playFeed(r, songs));
      list.appendChild(el);
    }
  } catch (e) {
    if (current()) list.innerHTML = '<div class="lo-cmt-empty">推荐加载失败</div>';
  }
}
function closeComments() {
  cmtRequestId++;
  cmtLoading = false;
  relatedLoadedFor = null;
  const panel = $("lo-comments");
  panel.classList.add("hidden");
  // 若评论面板曾移入全屏视频元素, 归还到覆盖层原位置
  const body = panel.closest(".lo-video") ? panel.closest(".lo-body") : null;
  if (body && panel.parentElement !== body) body.appendChild(panel);
  $("lyric-overlay").classList.remove("cmt-open");
  $("lo-video").classList.remove("mini");
}
// 收起按钮复用右滑关闭逻辑
$("lo-cmt-close").addEventListener("click", (e) => { e.stopPropagation(); swipeCloseComments(); });
$("v-cmt").addEventListener("click", (e) => {
  e.stopPropagation();
  // 收起时复用右滑关闭逻辑, 与小窗/收起按钮行为一致
  if (!$("lo-comments").classList.contains("hidden")) swipeCloseComments();
  else openComments();
  showVidCtl();
});
// 小窗全屏按钮: 复用底栏全屏按钮逻辑, 保证全屏内容完整(弹幕等)
$("mini-fs").addEventListener("click", (e) => {
  e.stopPropagation();
  closeComments();
  $("lo-fs-btn").click();
});
bindBottomLoadMore($("lo-cmt-list"), () => {
  if (cmtTab !== "c") return;
  loadComments(true);
}, { threshold: 80 });

let deskVideoLocked = false;
function setDeskVideoLocked(locked) {
  deskVideoLocked = !!locked;
  const box = $("lo-video");
  if (box) box.classList.toggle("v-locked", deskVideoLocked);
  const btn = $("v-lock");
  if (btn) {
    btn.setAttribute("aria-pressed", String(deskVideoLocked));
    btn.title = deskVideoLocked ? "解除锁定" : "锁定屏幕";
  }
  if (deskVideoLocked) {
    hideCtx();
    closeDmSetPop();
    closeCoinModal();
    closeComments();
    if (window.MusicHubUI?.closeSelect) window.MusicHubUI.closeSelect();
    toast("屏幕已锁定，点击左侧锁图标解锁");
  }
  showVidCtl();
}
function fallbackDeskShareUrl(s) {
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
let deskShareBusy = false;
async function shareDeskVideo() {
  const s = curSong();
  if (!s || deskShareBusy) return;
  const title = s.title || "视频分享";
  let url = fallbackDeskShareUrl(s);
  if (s.source === "bilibili") {
    deskShareBusy = true;
    try {
      const j = await postJSON("/api/bili/share", { id: s.id, extra: s.extra || {} });
      if (j && j.ok && j.url) url = j.url;
    } catch (e) {} finally {
      deskShareBusy = false;
    }
  }
  const sharePayload = url || title;
  if (navigator.share) {
    navigator.share({ title, url: url || undefined, text: url ? undefined : title }).catch(() => {});
    return;
  }
  const copyFallback = () => {
    try {
      const ta = document.createElement("textarea");
      ta.value = sharePayload;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
      toast("已复制分享链接：" + sharePayload);
    } catch (e) {
      toast("分享链接：" + sharePayload);
    }
  };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(sharePayload).then(() => toast("已复制分享链接：" + sharePayload)).catch(copyFallback);
  } else {
    copyFallback();
  }
}
$("v-share")?.addEventListener("click", (e) => {
  e.stopPropagation();
  shareDeskVideo();
  showVidCtl();
});

// ---------------- 桌面端: 关注 UP 主 / 查看 UP 主主页 ----------------
const deskUpSpace = {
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
let deskCurUpFollowBusy = false;

function paintDeskUpFollow(following, isSelf, isBili) {
  const btn = $("lo-up-follow");
  if (!btn) return;
  btn.classList.toggle("hidden", !isBili || !!isSelf);
  btn.classList.toggle("following", !!following);
  btn.textContent = following ? "已关注" : "+ 关注";
}

function syncDeskUpHeader(s) {
  const art = $("lo-artist");
  const isBili = !!(s && s.source === "bilibili");
  if (art) {
    art.textContent = s ? ((s.artist || "—") + " · " + (SRC_NAME[s.source] || s.source)) : "—";
    art.classList.toggle("clickable", isBili);
    art.title = isBili ? "点击查看 UP 主主页" : "";
  }
  $("lo-up-space")?.classList.toggle("hidden", !isBili);
  $("v-up")?.classList.toggle("hidden", !isBili);
  const sameStat = isBili && biliStat && biliStat.up_mid;
  paintDeskUpFollow(sameStat ? !!biliStat.following : false, sameStat ? !!biliStat.is_self : false, isBili);
}

function paintDeskUpModalFollow(following, isSelf) {
  const btn = $("up-modal-follow");
  if (!btn) return;
  btn.classList.toggle("hidden", !!isSelf);
  btn.classList.toggle("following", !!following);
  btn.textContent = following ? "已关注" : "+ 关注";
}

function syncDeskFollowState(mid, following) {
  const m = String(mid || "").trim();
  const s = curSong();
  if (s && s.source === "bilibili") {
    const curMid = String((biliStat && biliStat.up_mid) || (s.extra && s.extra.mid) || "").trim();
    if (!m || !curMid || curMid === m) {
      if (biliStat) biliStat.following = !!following;
      paintDeskUpFollow(!!following, !!(biliStat && biliStat.is_self), true);
    }
  }
  if (deskUpSpace.profile && (!m || String(deskUpSpace.profile.mid) === m)) {
    deskUpSpace.profile.following = !!following;
    paintDeskUpModalFollow(!!following, !!deskUpSpace.profile.is_self);
  }
}

async function toggleDeskFollowUp({ mid, bvid, currentFollowing, onBusy }) {
  const want = !currentFollowing;
  if (onBusy) onBusy(true);
  try {
    const j = await postJSON("/api/bili/follow", {
      mid: mid || "",
      bvid: bvid || "",
      follow: want ? 1 : 0,
    });
    if (j.ok) {
      syncDeskFollowState(j.mid || mid, !!j.following);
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

async function toggleDeskFollowCurrentUp() {
  const s = curSong();
  if (!s || s.source !== "bilibili" || deskCurUpFollowBusy) return;
  const mid = (biliStat && biliStat.up_mid) || (s.extra && s.extra.mid) || "";
  const curFollowing = !!(biliStat && biliStat.following);
  const btn = $("lo-up-follow");
  await toggleDeskFollowUp({
    mid,
    bvid: s.id,
    currentFollowing: curFollowing,
    onBusy: (b) => {
      deskCurUpFollowBusy = b;
      if (btn) btn.disabled = b;
    },
  });
}

function paintDeskUpModalHero(p) {
  const name = (p && p.name) || deskUpSpace.name || "UP主";
  const av = $("up-modal-avatar");
  if (av) {
    const fallback = (name.trim().slice(0, 1) || "U").toUpperCase();
    if (p && p.face) {
      const src = withTok("/imgproxy?url=" + encodeURIComponent(p.face));
      av.innerHTML = '<img src="' + esc(src) + '" alt="" onerror="this.remove()">';
      if (!av.firstChild) av.textContent = fallback;
    } else {
      av.textContent = fallback;
    }
  }
  if ($("up-modal-name")) $("up-modal-name").textContent = name;
  const lvEl = $("up-modal-lv");
  if (lvEl) {
    const lv = p && p.level ? Number(p.level) : 0;
    lvEl.textContent = lv > 0 ? ("LV" + lv) : "";
    lvEl.classList.toggle("hidden", lv <= 0);
  }
  const offEl = $("up-modal-official");
  if (offEl) {
    const off = (p && p.official) || "";
    offEl.textContent = off;
    offEl.classList.toggle("hidden", !off);
  }
  const signEl = $("up-modal-sign");
  if (signEl) {
    const sign = (p && p.sign) || "";
    signEl.textContent = sign;
    signEl.classList.toggle("hidden", !sign);
  }
  const statsEl = $("up-modal-stats");
  if (statsEl) {
    if (p && !p.error) {
      const parts = [];
      parts.push("<span><b>" + esc(fmtCount(p.fans || 0)) + "</b>粉丝</span>");
      parts.push("<span><b>" + esc(fmtCount(p.attention || 0)) + "</b>关注</span>");
      if (p.like_num) parts.push("<span><b>" + esc(fmtCount(p.like_num)) + "</b>获赞</span>");
      if (p.archive_count) parts.push("<span><b>" + esc(fmtCount(p.archive_count)) + "</b>投稿</span>");
      statsEl.innerHTML = parts.join("");
    } else {
      statsEl.innerHTML = "";
    }
  }
  paintDeskUpModalFollow(!!(p && p.following), !!(p && p.is_self));
  if (p && p.mid) {
    deskUpSpace.mid = String(p.mid);
    syncDeskFollowState(p.mid, !!p.following);
  }
}

function playFromDeskUpSpace(idx) {
  if (!deskUpSpace.songs.length) return;
  const i = Math.max(0, Math.min(idx || 0, deskUpSpace.songs.length - 1));
  const target = deskUpSpace.songs[i];
  const list = deskUpSpace.songs.slice();
  closeUpSpace();
  if (window.WatchRoom?.beforePlay(target, list, true)) return;
  playFeed(target, list, true);
  if (!lyricOpen) openLyric();
}

function renderDeskUpVideos(append, items) {
  const grid = $("up-modal-grid");
  if (!grid) return;
  if (!append) grid.innerHTML = "";
  const startIdx = deskUpSpace.songs.length - items.length;
  for (let i = 0; i < items.length; i++) {
    const r = items[i];
    const qIdx = startIdx + i;
    const card = document.createElement("div");
    card.className = "up-card";
    const cover = coverSrc(r);
    const viewText = r.extra && r.extra.view != null ? ("播放 " + fmtCount(r.extra.view)) : "";
    card.innerHTML =
      '<div class="up-card-cover">' +
      (cover ? '<img loading="lazy" src="' + esc(cover) + '" onerror="this.style.visibility=\'hidden\'">' : "") +
      (r.duration ? '<span class="up-card-dur">' + esc(fmt(r.duration)) + "</span>" : "") +
      "</div>" +
      '<div class="up-card-body">' +
      '<div class="up-card-title">' + esc(r.title || "") + "</div>" +
      '<div class="up-card-sub">' + esc(viewText) + "</div>" +
      "</div>";
    card.addEventListener("click", () => playFromDeskUpSpace(qIdx));
    grid.appendChild(card);
  }
  $("up-modal-playall")?.classList.toggle("hidden", !deskUpSpace.songs.length);
}

async function loadDeskUpVideos(append) {
  if (deskUpSpace.loading) return;
  if (append && !deskUpSpace.hasMore) return;
  const seq = deskUpSpace.seq;
  const nextPage = append ? (deskUpSpace.page + 1) : 1;
  deskUpSpace.loading = true;
  const foot = $("up-modal-foot");
  if (!append) {
    deskUpSpace.songs = [];
    deskUpSpace.page = 0;
    deskUpSpace.hasMore = false;
    if ($("up-modal-grid")) $("up-modal-grid").innerHTML = "";
    if (foot) foot.textContent = "加载投稿中…";
  } else if (foot) {
    foot.textContent = "加载更多中…";
  }
  try {
    const q = new URLSearchParams({
      page: String(nextPage),
      size: "24",
      order: deskUpSpace.order || "pubdate",
    });
    if (deskUpSpace.mid) q.set("mid", deskUpSpace.mid);
    else if (deskUpSpace.bvid) q.set("bvid", deskUpSpace.bvid);
    const j = await api("/api/bili/up_videos?" + q.toString());
    if (seq !== deskUpSpace.seq) return;
    if (j.error && !(j.songs && j.songs.length)) {
      if (foot) foot.textContent = j.error;
      deskUpSpace.hasMore = false;
      return;
    }
    if (j.mid && !deskUpSpace.mid) deskUpSpace.mid = String(j.mid);
    const seen = new Set(deskUpSpace.songs.map((x) => x.id));
    const added = (j.songs || []).filter((x) => {
      if (!x || !x.id || seen.has(x.id)) return false;
      seen.add(x.id);
      return true;
    });
    deskUpSpace.songs = deskUpSpace.songs.concat(added);
    deskUpSpace.page = nextPage;
    deskUpSpace.total = Number(j.total || deskUpSpace.songs.length);
    deskUpSpace.hasMore = !!j.has_more && added.length > 0;
    if ($("up-modal-total")) {
      $("up-modal-total").textContent = deskUpSpace.total ? ("(" + deskUpSpace.total + ")") : "";
    }
    renderDeskUpVideos(append, added);
    if (foot) {
      if (!deskUpSpace.songs.length) foot.textContent = "暂无公开投稿";
      else foot.textContent = deskUpSpace.hasMore ? "下滑加载更多" : "已加载全部投稿";
    }
  } catch (e) {
    if (seq === deskUpSpace.seq && foot) foot.textContent = "加载失败，点击重试";
  } finally {
    if (seq === deskUpSpace.seq) deskUpSpace.loading = false;
  }
}

async function openUpSpace(opts) {
  const mid = String((opts && opts.mid) || "").trim();
  const bvid = String((opts && opts.bvid) || "").trim();
  const name = String((opts && opts.name) || "").trim();
  if (!mid && !bvid) {
    toast("无法识别 UP 主");
    return;
  }
  if (document.fullscreenElement) {
    try { await document.exitFullscreen(); } catch (e) {}
  }
  const seq = ++deskUpSpace.seq;
  deskUpSpace.open = true;
  deskUpSpace.mid = mid;
  deskUpSpace.bvid = bvid;
  deskUpSpace.name = name || "UP主";
  deskUpSpace.order = "pubdate";
  deskUpSpace.profile = null;
  deskUpSpace.loading = false;
  deskUpSpace.songs = [];
  deskUpSpace.total = 0;
  deskUpSpace.hasMore = false;
  $("up-modal-sort")?.querySelectorAll(".cs-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.order === "pubdate");
  });
  if ($("up-modal-total")) $("up-modal-total").textContent = "";
  $("up-modal-playall")?.classList.add("hidden");
  paintDeskUpModalHero({ name: deskUpSpace.name, face: "" });
  $("up-space-modal").classList.remove("hidden");
  if ($("up-modal-scroll")) $("up-modal-scroll").scrollTop = 0;
  const pq = new URLSearchParams();
  if (mid) pq.set("mid", mid);
  else pq.set("bvid", bvid);
  api("/api/bili/up_profile?" + pq.toString()).then((p) => {
    if (seq !== deskUpSpace.seq) return;
    if (p && !p.error) {
      deskUpSpace.profile = p;
      paintDeskUpModalHero(p);
    } else if (p && p.error && !deskUpSpace.profile) {
      toast(p.error);
    }
  }).catch(() => {});
  loadDeskUpVideos(false);
}

function closeUpSpace() {
  const el = $("up-space-modal");
  if (!el || el.classList.contains("hidden")) return;
  deskUpSpace.open = false;
  deskUpSpace.seq++;
  el.classList.add("hidden");
}

function openCurrentDeskUpSpace(e) {
  if (e) e.stopPropagation();
  const s = curSong();
  if (!s || s.source !== "bilibili") return;
  openUpSpace({ bvid: s.id, mid: (biliStat && biliStat.up_mid) || (s.extra && s.extra.mid), name: s.artist });
}
$("lo-up-space")?.addEventListener("click", openCurrentDeskUpSpace);
$("lo-artist")?.addEventListener("click", openCurrentDeskUpSpace);
$("v-up")?.addEventListener("click", (e) => {
  openCurrentDeskUpSpace(e);
  showVidCtl();
});
$("lo-up-follow")?.addEventListener("click", (e) => {
  e.stopPropagation();
  toggleDeskFollowCurrentUp();
});
$("up-modal-close")?.addEventListener("click", closeUpSpace);
$("up-space-modal")?.addEventListener("pointerdown", (e) => {
  if (e.target === $("up-space-modal")) closeUpSpace();
});
$("up-modal-playall")?.addEventListener("click", () => playFromDeskUpSpace(0));
$("up-modal-follow")?.addEventListener("click", async () => {
  if (deskUpSpace.followBusy) return;
  const p = deskUpSpace.profile;
  const btn = $("up-modal-follow");
  await toggleDeskFollowUp({
    mid: (p && p.mid) || deskUpSpace.mid,
    bvid: deskUpSpace.bvid,
    currentFollowing: !!(p && p.following),
    onBusy: (b) => {
      deskUpSpace.followBusy = b;
      if (btn) btn.disabled = b;
    },
  });
});
$("up-modal-sort")?.addEventListener("click", (e) => {
  const b = e.target.closest("[data-order]");
  if (!b) return;
  const ord = b.dataset.order || "pubdate";
  if (ord === deskUpSpace.order) return;
  deskUpSpace.order = ord;
  $("up-modal-sort").querySelectorAll(".cs-btn").forEach((x) => {
    x.classList.toggle("active", x.dataset.order === ord);
  });
  loadDeskUpVideos(false);
});
$("up-modal-foot")?.addEventListener("click", () => {
  if (!deskUpSpace.loading && deskUpSpace.hasMore) loadDeskUpVideos(true);
});
bindBottomLoadMore($("up-modal-scroll"), () => {
  if (deskUpSpace.open && !deskUpSpace.loading && deskUpSpace.hasMore) loadDeskUpVideos(true);
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && deskUpSpace.open) {
    e.preventDefault();
    closeUpSpace();
  }
});
$("v-lock")?.addEventListener("click", (e) => {
  e.stopPropagation();
  setDeskVideoLocked(!deskVideoLocked);
});

// 视频暂停态显示中央播放图标
(function bindVidPauseUI() {
  const box = $("lo-video"), vel = $("lo-video-el");
  const sync = () => box.classList.toggle("paused", audio.paused);
  audio.addEventListener("play", sync);
  audio.addEventListener("pause", sync);
  $("lo-pp").addEventListener("pointerdown", (e) => { e.stopPropagation(); if (!deskVideoLocked) toggleAudioPlay(); });
  // 视频底栏: 播放/上一首/下一首
  $("v-play").addEventListener("click", (e) => { e.stopPropagation(); toggleAudioPlay(); showVidCtl(); });
  $("v-prev").addEventListener("click", (e) => { e.stopPropagation(); roomIntent("prev", {}, prev); showVidCtl(); });
  $("v-next").addEventListener("click", (e) => { e.stopPropagation(); roomIntent("next", {}, next); showVidCtl(); });
  // 全屏按钮: 进入全屏前先收起评论区(复用上方小窗全屏的完整逻辑)
  $("lo-fs-btn").addEventListener("click", (e) => {
    e.stopPropagation();
    const on = !box.classList.contains("fs");
    if (on) closeComments();
    else if (deskVideoLocked) setDeskVideoLocked(false);
    box.classList.toggle("fs", on);
    syncFsCtl(on);
    $("lo-fs-btn").title = on ? "退出全屏" : "全屏";
    if (on && box.requestFullscreen) box.requestFullscreen().catch(() => {});
    else if (!on && document.fullscreenElement && document.exitFullscreen) document.exitFullscreen().catch(() => {});
    showVidCtl();
  });
  document.addEventListener("fullscreenchange", () => {
    if (!document.fullscreenElement && box.classList.contains("fs")) {
      if (deskVideoLocked) setDeskVideoLocked(false);
      box.classList.remove("fs");
      syncFsCtl(false);
      // 退出全屏时若评论区仍打开, 关闭并归还面板位置
      if (!$("lo-comments").classList.contains("hidden")) closeComments();
      // 退出全屏: 共享菜单若还挂在全屏元素内, 归还 body, 否则普通菜单将不可见
      const m = $("ctx-menu");
      if (m.parentElement !== document.body) document.body.appendChild(m);
    }
  });
})();

function openLyric() {
  if (window.BiliLive && window.BiliLive.isActive && window.BiliLive.isActive()) {
    window.BiliLive.expand();
    return;
  }
  const s = curSong();
  if (!s) { toast("当前没有播放中的歌曲"); return; }
  // 抖音播放器属于全屏覆盖层: 点封面/歌词入口时回到抖音视频播放器, 而不是歌词页
  if (s.source === "douyin") { dyPlOpen(s); return; }
  const vel = $("lo-video-el");
  const alreadyShowingSame = lyricOpen && (s.source === "bilibili" || isLocalVideo(s)) &&
    vel.dataset.key === songKey(s) && vel.hasAttribute("src");
  if (!alreadyShowingSame) reclaimOnMedia();
  lyricOpen = true;
  document.body.classList.add("lo-open");
  syncNativeVideoActive();
  const ov = $("lyric-overlay");
  ov.classList.remove("hidden");
  $("lo-title").textContent = s.title;
  syncDeskUpHeader(s);
  $("lo-bg").style.backgroundImage = coverSrc(s) ? 'url("' + esc(coverSrc(s)) + '")' : "";
  if (!alreadyShowingSame) {
    setupVideo(s);
    loadLyrics(s);
  }
  setPlayIcon(!audio.paused, true);  // 按当前播放状态初始化视频底栏播放按钮
  // 打开即同步一次时间; 音频尚未加载(启动恢复未播放)时用歌单元信息兜底
  if (audio.duration) {
    syncLoSeek();
  } else if (s.duration) {
    const t = (settings.pos && settings.pos.key === songKey(s)) ? settings.pos.time : 0;
    const pct = (t ? Math.min(t / s.duration, 1) * 100 : 0) + "%";
    $("lo-seek-fill").style.width = pct; $("v-seek-fill").style.width = pct;
    $("lo-t-cur").textContent = fmt(t); $("v-t-cur").textContent = fmt(t);
    $("lo-t-dur").textContent = fmt(s.duration); $("v-t-dur").textContent = fmt(s.duration);
  }
}
function closeLyric() {
  closeSelect();
  stopDeskHold3x();
  lyricOpen = false;
  document.body.classList.remove("lo-open");
  syncNativeVideoActive();
  hideCtx();   // 关闭覆盖层时收起共享菜单并归还挂载位置
  for (const reset of videoGestureResetters) reset();
  vidPts.clear();
  loSeek.on = false;
  $("lo-seek-bar").classList.remove("dragging");
  $("v-seek-bar").classList.remove("dragging");
  closeComments();
  $("lyric-overlay").classList.add("hidden");
  stopVideoSync();
  stopDanmaku();
  const vel = $("lo-video-el");
  if (window.WatchRoom && WatchRoom.active && WatchRoom.updateVideoVisibility) {
    WatchRoom.updateVideoVisibility(vel, false);
  }
  vel.pause();
  vel.removeAttribute("src");
  vel.dataset.key = "";
}

$("pb-cover").addEventListener("click", () => {
  if (window.BiliLive && window.BiliLive.isActive && window.BiliLive.isActive()) {
    window.BiliLive.expand();
    return;
  }
  if (state.index >= 0) openLyric();
});
document.querySelector("#playerbar .pb-meta")?.addEventListener("click", () => {
  if (window.BiliLive && window.BiliLive.isActive && window.BiliLive.isActive()) {
    window.BiliLive.expand();
  }
});
$("btn-desktop-lyrics").addEventListener("click", toggleDesktopLyrics);
$("btn-desktop-unlock").addEventListener("click", toggleDesktopLyricsLock);
$("lo-close").addEventListener("click", closeLyric);
$("lo-prev").addEventListener("click", () => roomIntent("prev", {}, prev));
$("lo-next").addEventListener("click", () => roomIntent("next", {}, next));
$("lo-lyric").addEventListener("wheel", () => { lyricUserScroll = Date.now(); }, { passive: true });
$("lo-lyric").addEventListener("touchmove", () => { lyricUserScroll = Date.now(); }, { passive: true });

// ---------------- 启动 ----------------
async function boot() {
  // pywebview 注入原生 API 后恢复桌面歌词开关；普通浏览器会安全跳过。
  desktopReadState();
  if (window.desktopStateSyncTimer) clearInterval(window.desktopStateSyncTimer);
  window.desktopStateSyncTimer = setInterval(desktopSyncState, 3000);
  // 加载本地设置(音量 + 播放进度); 响应迟到时不覆盖用户已修改的设置
  try {
    const st = await api("/api/settings");
    bootSettings = JSON.parse(JSON.stringify(st));
    if (st && !userTouchedSettings) {
      if (typeof st.volume === "number") settings.volume = Math.min(Math.max(st.volume, 0), 1);
      if (st.pos && st.pos.key) settings.pos = st.pos;
      if (typeof st.rate === "number" && st.rate >= 0.5 && st.rate <= 2) settings.rate = st.rate;
      if (typeof st.qn === "number" && st.qn >= 16) biliQn = st.qn;
      if (st.proxy && typeof st.proxy === "object") settings.proxy = Object.assign({}, DEFAULT_PROXY, st.proxy);
      if (st.githubAccel && typeof st.githubAccel === "object") settings.githubAccel = Object.assign({}, DEFAULT_GITHUB_ACCEL, st.githubAccel);
      if (st.font && typeof st.font === "object") settings.font = Object.assign({}, DEFAULT_FONT, st.font);
      if (st.skin && typeof st.skin === "object") settings.skin = normalizeSkin(st.skin);
      if (st.windowSize && typeof st.windowSize === "object") settings.windowSize = normalizeWindowSize(st.windowSize);
      settings.appearance = normalizeAppearance(st.appearance);
      settings.audioQuality = normalizeAudioQuality(st.audioQuality);
      syncAudioQualityButton();
      settings.biliAnonymous = !!st.biliAnonymous;
      applyFontSettings();
      audio.volume = settings.volume;
      audio.playbackRate = settings.rate || 1;
      $("lo-speed").value = String(settings.rate || 1);
      refreshSelects();
      $("vol-fill").style.height = settings.volume * 100 + "%";
      $("vol-val").textContent = Math.round(settings.volume * 100);
    }
  } catch (e) {}
  applyDesktopAppearance(settings.appearance);
  applySkinSettings(settings.skin);
  syncSearchHistory();
  $("btn-mode").innerHTML = MODES[state.mode].icon;
  syncAudioQualityButton();
  renderQueue();
  loadVersion();
  refreshLoginState();
  // 未登录时后台预加载网易云官方登录卡片, 打开弹窗时即可秒开
  // 扫码卡片是默认页签, 越早开始加载越好(首屏内容加载完即启动)
  setTimeout(() => { if (!state.loggedIn) preloadNeteaseLogin(); }, 600);
  showMusicHome(state.source);
  try {
    const q = await api("/api/queue");
    // 只在队列仍属于未修改的启动上下文时应用旧快照:
    // 用户已加歌/播放/进入 feed 时, 不得覆盖当前队列, 也不得用主队列下标污染 feed 下标
    if (!userTouchedQueue && !state.feedMode && !roomActive() && q.songs && q.songs.length) {
      state.queue = q.songs;
      state.index = Math.min(q.index ?? -1, q.songs.length - 1);
      renderQueue();
      if (state.index >= 0) {
        const s = state.queue[state.index];
        $("pb-title").textContent = s.title;
        $("pb-artist").textContent = (s.artist || "—") + " · " + (SRC_NAME[s.source] || s.source) + "（已恢复，点▶播放）";
        $("pb-cover").innerHTML = coverSrc(s) ? '<img src="' + esc(coverSrc(s)) + '">' : "♪";
        mediaUpdateMetadata(s);
        mediaUpdateState();
        mediaUpdatePosition();
        // 预置恢复信息, 用户点▶播放时 playAt 会读取 settings.pos
        audio.dataset.key = songKey(s);
        if (settings.pos && settings.pos.key === songKey(s) && settings.pos.time > 3) {
          audio.dataset.resume = String(settings.pos.time);
          // 启动即显示时长与上次进度(音频尚未加载, 用歌单元信息)
          if (s.duration) {
            $("t-dur").textContent = fmt(s.duration);
            const r = Math.min(settings.pos.time / s.duration, 1);
            $("seek-fill").style.width = r * 100 + "%";
            $("t-cur").textContent = fmt(settings.pos.time);
          }
        } else if (s.duration) {
          $("t-dur").textContent = fmt(s.duration);
        }
        if (desktopLyrics.enabled) {
          desktopLyrics.key = "";
          desktopBeginSong(s);
          loadLyrics(s);
        }
      }
    }
  } catch (e) {}
}
async function consumePendingOpenFiles() {
  try {
    const j = await api("/api/local/pending");
    const items = (j && Array.isArray(j.songs)) ? j.songs : [];
    if (!items.length) return false;
    playNow(items[0], items);
    if (isLocalVideo(items[0])) openLyric();
    return true;
  } catch (e) {
    return false;
  }
}
window.MusicHubOpenFiles = { consume: consumePendingOpenFiles };
window.addEventListener("pywebviewready", () => {
  applyDesktopAppearance(desktopAppearance);
  desktopReadState();
  mediaPush(true);
});
boot().then(() => { consumePendingOpenFiles(); });

// ---------------- 退出/切后台前统一 flush (新增路径, 绕过防抖等待) ----------------
// pagehide: 卸载阶段用 keepalive fetch 发出尚未保存的队列/设置; 不用同步 XHR(Chromium 卸载阶段已禁用)
window.addEventListener("pagehide", flushPendingSaves);
// 切到后台(visibilityState=hidden)时同样立即 flush, 避免防抖窗口内的修改因页面挂起而丢失
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "hidden") flushPendingSaves();
});

// ---------------- 主动内存回收 ----------------
// 长时间使用(尤其无限下拉推荐流 + 大量封面)会让 JS 堆持续上涨。
// 按绝对占用分级回收(不能用 ratio: V8 堆上限约 4GB, 比例阈值永远触发不了)。
const MEM_SOFT_MB = 160;   // JS 堆超过 160MB: 温和回收
const MEM_HARD_MB = 280;   // 超过 280MB: 强制回收

function memUsage() {
  const m = performance.memory;
  if (!m || !m.jsHeapSizeLimit) return null;
  return {
    used: m.usedJSHeapSize,
    limit: m.jsHeapSizeLimit,
    usedMB: m.usedJSHeapSize / 1048576,
    limitMB: m.jsHeapSizeLimit / 1048576,
  };
}

function isVideoPlaybackActive() {
  // 一起看或直播活跃期间即使窗口收进托盘/切后台, 媒体时钟仍在运行, 绝不触发 critical 强回收破坏 seek
  if (window.WatchRoom && WatchRoom.active) return true;
  if (window.BiliLive && typeof window.BiliLive.isActive === "function" && window.BiliLive.isActive()) return true;
  if (document.visibilityState === "hidden") return false;
  const s = curSong();
  if (!s) return false;
  if (lyricOpen && (s.source === "bilibili" || isLocalVideo(s)) && !audio.paused) return true;
  if (dyPl.open && s.source === "douyin" && !audio.paused) return true;
  return false;
}

function syncNativeVideoActive() {
  const api = window.pywebview && window.pywebview.api;
  if (api && api.set_video_active) {
    try { Promise.resolve(api.set_video_active(isVideoPlaybackActive())).catch(() => {}); } catch (e) {}
  }
}

function memReclaim(force, hard) {
  const u = memUsage();
  const now = Date.now();
  const highHeap = !!(u && u.usedMB >= MEM_SOFT_MB);
  // 1) 歌词/字幕缓存: 强制或超软水位时清一半
  if (force || highHeap) {
    const keep = (force || highHeap) ? Math.floor(LYRIC_CACHE_MAX / 2) : LYRIC_CACHE_MAX;
    while (lyricCache.size > keep) lyricCache.delete(lyricCache.keys().next().value);
  }
  // 2) 清理过期的推荐流缓存与热搜缓存, 防止长驻内存堆积
  for (const mode of Object.keys(biliFeedCache)) {
    const c = biliFeedCache[mode];
    const isCurMode = state.view && state.view.type === "bili_rec" && state.view.mode === mode;
    if (!c || (now - (c.at || 0)) >= BILI_FEED_CACHE_TTL || ((hard || highHeap) && !isCurMode)) {
      delete biliFeedCache[mode];
    }
  }
  for (const src of Object.keys(hotSearchCache)) {
    const c = hotSearchCache[src];
    if (!c || (now - (c.at || 0)) >= 5 * 60 * 1000 || hard || highHeap) {
      delete hotSearchCache[src];
    }
  }
  // 3) 推荐流 / 视频播放列表裁剪
  if (force) {
    trimDyFeed();
    trimFeedQueue(DY_FEED_MAX);
  }
  // 4) 触发 V8 堆回收(WebView2 已用 --js-flags=--expose-gc 暴露 window.gc)
  const videoActive = isVideoPlaybackActive();
  if (videoActive && window.WatchRoom && WatchRoom.grantBufferGrace) {
    WatchRoom.grantBufferGrace(4000);
  }
  if (force && typeof window.gc === "function") {
    try { window.gc(); } catch (e) {}
  }
  // 5) 通知原生层做回收; 前台视频/一起看活跃时走 gentle 模式(分级防堆积),
  //    隐藏到托盘/空闲/暂停时走完整强回收(Low + critical + EmptyWorkingSet)
  const api = window.pywebview && window.pywebview.api;
  if (api && api.set_video_active) {
    try { Promise.resolve(api.set_video_active(videoActive)).catch(() => {}); } catch (e) {}
  }
  if (api && api.reclaim_memory) {
    try { Promise.resolve(api.reclaim_memory(!!hard, videoActive)).catch(() => {}); } catch (e) {}
  }
}

// ---------------- 切换/打开媒体后的强回收(每 60 秒窗口 10 次) ----------------
// 切视频、切歌、点封面/图标打开播放器都触发回收(清缓存 + V8 gc + Python gc)。
// 窗口严格跟随 60 秒定时器: 到点由定时器清空计数并独立执行一次自动回收。
const SWITCH_RECLAIM_WINDOW = 60 * 1000;
const SWITCH_RECLAIM_MAX = 10;
const switchReclaim = { count: 0, lastAt: 0 };

function reclaimOnMedia() {
  const now = Date.now();
  // 一次操作会连锁触发 playAt + setupVideo + loadQualities, 1 秒内只算一次
  if (now - switchReclaim.lastAt < 1000) return;
  switchReclaim.lastAt = now;
  if (switchReclaim.count >= SWITCH_RECLAIM_MAX) return;
  switchReclaim.count += 1;
  memReclaim(true, true);
}

// 每 60 秒主动释放一次(与原生层定时回收同步): 回收独立执行, 不占操作配额;
// 到点同时清空操作计数, 作为下一个窗口的起点。
setInterval(() => {
  switchReclaim.count = 0;
  memReclaim(true);
}, SWITCH_RECLAIM_WINDOW);

// 收进托盘/窗口隐藏时用户看不到界面, 是最安全的完整强回收时机
document.addEventListener("visibilitychange", () => {
  syncNativeVideoActive();
  if (document.visibilityState === "hidden") {
    memReclaim(true, true);
  } else if (document.visibilityState === "visible") {
    if (desktopLyrics.enabled) desktopSyncState();
    if (state.view && state.view.type === "downloads") renderDownloads();
    if (!$("settings-modal").classList.contains("hidden")) {
      refreshMemStats();
      refreshFileAssocUI();
    }
  }
});
audio.addEventListener("play", syncNativeVideoActive);
audio.addEventListener("pause", syncNativeVideoActive);
window.MusicHubMem = { reclaim: memReclaim, usage: memUsage };



/* ---------- 移动端(Android WebView)抽屉交互 ---------- */
(function bindMobileNav() {
  const navBtn = $("btn-nav");
  const mask = $("nav-mask");
  const sidebar = $("sidebar");
  if (!navBtn || !mask || !sidebar) return;
  const isNarrow = () => window.matchMedia("(max-width: 760px)").matches;
  const closeNav = () => {
    sidebar.classList.remove("open");
    mask.classList.remove("show");
  };
  navBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    const open = sidebar.classList.toggle("open");
    mask.classList.toggle("show", open);
  });
  mask.addEventListener("click", closeNav);
  // 点左栏任意按钮后自动收起抽屉
  sidebar.addEventListener("click", (e) => {
    if (e.target.closest("button")) closeNav();
  });
  // 窄屏: 点播放列表面板以外区域收起队列抽屉
  document.addEventListener("click", (e) => {
    if (!isNarrow() || !document.body.classList.contains("show-queue")) return;
    if (e.target.closest("#playlist-panel") || e.target.closest("#btn-queue")) return;
    document.body.classList.remove("show-queue");
    const q = $("btn-queue");
    if (q) q.classList.remove("active");
  });
})();
