/* 一起看连接层：媒体由内置播放器播放。 */
"use strict";
(function () {
  const $ = (id) => document.getElementById(id);
  const player = window.MusicHubPlayer;
  const audio = player.audio;
  const media = window.WatchRoomMedia || {
    song: curSong,
    queue: aq,
    isOpen: () => lyricOpen || dyPl.open,
    video() {
      const song = curSong();
      return song ? $(song.source === "bilibili" ? "lo-video-el" : "dy-video") : null;
    },
    restoreHost: true,
    save: () => ({
      feedMode: !!player.state.feedMode,
      feedQueue: player.state.feedMode ? player.state.feedQueue.slice() : [],
      feedLocked: !!player.state.feedLocked,
      mainIndex: player.state.mainIndex,
      plView: player.state.plView,
      index: player.state.index,
      time: audio.currentTime || 0,
      duration: (Number.isFinite(audio.duration) && audio.duration > 0) ? audio.duration : (Number(curSong()?.duration) || 0),
      rate: settings.rate || 1,
      qn: biliQn,
    }),
    apply(snapshot, showPlayer) {
      this.close();
      player.reset();
      player.apply(snapshot);
      if (showPlayer) openLyric();
    },
    close() {
      if (lyricOpen) closeLyric();
      if (dyPl.open) dyPlClose();
    },
    clear(hadSong) {
      this.close();
      if (hadSong) {
        player.state.feedMode = true;
        player.state.feedQueue = [];
        player.state.feedLocked = true;
        player.state.index = -1;
        player.state.plView = "feed";
        player.reset();
        if (player.clearPlayerBar) player.clearPlayerBar("尚未点播");
        else { audio.pause(); audio.removeAttribute("src"); audio.load(); }
        player.renderLists();
      } else {
        audio.pause();
      }
    },
    restore(saved) {
      this.close();
      audio.pause();
      audio.removeAttribute("src");
      audio.load();
      const s = (saved && typeof saved === "object") ? saved : {index: saved};
      player.state.feedMode = !!s.feedMode;
      player.state.feedQueue = Array.isArray(s.feedQueue) ? s.feedQueue : [];
      player.state.feedLocked = !!s.feedLocked;
      if (Number.isFinite(s.mainIndex)) player.state.mainIndex = s.mainIndex;
      player.state.plView = s.plView || "feed";
      player.state.index = Number.isFinite(s.index) ? s.index : -1;
      if (Number.isFinite(s.rate) && s.rate > 0) {
        settings.rate = s.rate;
        audio.playbackRate = s.rate;
        const spd = $("lo-speed");
        if (spd) spd.value = String(s.rate);
        window.MusicHubControls?.refreshSelects();
      }
      if (s.qn !== undefined) biliQn = s.qn;
      player.reset();
      player.restorePlayerBar(s);
      player.renderLists();
    },
    select(song, list, qn, showPlayer) {
      settings.pos = null;
      biliQn = qn;
      if (song.source !== "douyin" && dyPl.open) dyPlClose();
      const alreadyOpen = lyricOpen && song.source !== "douyin";
      playFeed(song, list, true);
      if (showPlayer && !alreadyOpen) openLyric();
    },
    step: (amount) => amount > 0 ? next() : prev(),
    rate(value) {
      audio.playbackRate = value;
      const v = media.video?.();
      if (v) v.playbackRate = value;
      if (applySpeedSelect(value)) {
        settings.rate = value;
        window.MusicHubControls?.refreshSelects();
      }
    },
    quality(qn) {
      biliQn = qn;
      const song = curSong();
      if (lyricOpen && song?.source === "bilibili") setVideoSrc(song, qn);
    },
  };
  const W = {room: null, applying: false, notice: "", view: "lobby", roomView: "active",
    playerChat: false, selectedRoom: null};
  const playerPageOpen = () => !!(media.isOpen?.() || window.BiliLive?.isOpen?.());
  const directory = {lan: [], server: [], pending: false, serverError: "", timer: null};
  const emotes = {packages: null, byText: null, byId: new Map(), resolving: new Set(), missing: new Set(), pending: null, selected: 0, retryAt: 0};
  const chatRows = new WeakMap();
  const legacyNicknameKey = "mh-watch-nickname";
  let nicknameReady;
  const liveSong = (song) => !!(song && (
    song.source === "bilibili_live" ||
    song.source === "douyu_live" ||
    song.source === "douyu" ||
    (song.source === "bilibili" && (song.extra?.live === true || String(song.id || "").startsWith("live:") || String(song.id || "").startsWith("douyu_live:")))
  ));
  const videoSong = (song) => song && !liveSong(song) && (song.source === "bilibili" || song.source === "douyin");
  const shareableSong = (song) => song && ["netease", "qq", "migu", "bilibili", "bilibili_live", "douyu_live", "douyu", "douyin"].includes(song.source);
  function liveSeedFromSong(song) {
    const ex = (song && song.extra) || {};
    const sid = String(song.id || "");
    const platform = ex.platform || (song.source === "douyu_live" || song.source === "douyu" || sid.startsWith("douyu_live:") ? "douyu" : "bilibili");
    const rawId = String(ex.room_id || sid).replace(/^(?:douyu_live|live):/, "");
    return {
      platform,
      room_id: Number(rawId || 0),
      uid: Number(ex.uid || 0),
      title: song.title || ("直播间 " + rawId),
      uname: song.artist || "",
      face: ex.face || "",
      cover: song.cover || "",
      area_name: ex.area_name || song.album || "",
      online: Number(ex.online || 0),
      live_status: 1,
    };
  }
  function liveSongFromRoom(r) {
    const plat = (r && r.platform === "douyu") ? "douyu" : "bilibili";
    const rid = Number(r && (r.room_id || r.roomid) || 0);
    // 沿用 source="bilibili" + id="(douyu_)live:<rid>" + extra.platform, 无需重部署远端 watch_relay.py 即可兼容白名单
    return {
      source: "bilibili",
      id: (plat === "douyu" ? "douyu_live:" : "live:") + rid,
      title: (r && r.title) || ("直播间 " + rid),
      artist: (r && r.uname) || (plat === "douyu" ? "斗鱼直播" : "哔哩哔哩直播"),
      album: (r && r.area_name) || (plat === "douyu" ? "斗鱼直播" : "哔哩哔哩直播"),
      duration: 0,
      cover: (r && r.cover) || "",
      extra: {
        live: true,
        platform: plat,
        room_id: rid,
        uid: Number((r && r.uid) || 0),
        face: (r && r.face) || "",
        area_name: (r && r.area_name) || "",
        online: Number((r && r.online) || 0),
      },
    };
  }
  const isMember = () => !!W.room && (W.room.role === "member" || !!W.room.persistent);
  const canManageRoom = () => !!W.room && (W.room.role === "host" || (!!W.room.persistent && !!W.room.isOwner));
  const canControl = () => !!W.room && (canManageRoom() || W.room.allowControl);
  const ready = (media) => !media.seeking && (media.readyState >= 3 ||
    (media.readyState >= 2 && media.duration - media.currentTime <= 0.15));
  const clampRate = (rate) => Math.max(0.25, Math.min(4, rate));
  const currentVideo = () => {
    const video = videoSong(media.song()) && media.video();
    return video && video.hasAttribute("src") ? video : null;
  };
  function peerUrl(base, path) {
    if (!base) return path;
    const url = new URL(path, "http://watch.local");
    const type = url.pathname === "/proxy" ? "proxy" : url.pathname.split("/").pop();
    url.searchParams.set("host", base);
    const token = document.querySelector('meta[name="mh-token"]');
    if (token) url.searchParams.set("t", token.content);
    return "/api/watch/peer/" + type + "?" + url.searchParams;
  }

  async function request(path, body, base = "", signal) {
    const url = peerUrl(base, path);
    const send = media.fetch || fetch;
    const isLongPoll = path.startsWith("/api/watch/events");
    const started = isLongPoll ? 0 : performance.now();
    const response = await send(url, {
      method: body === undefined ? "GET" : "POST",
      headers: body === undefined ? undefined : {"Content-Type": "application/json"},
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
    });
    const out = await response.json();
    if (!response.ok || out.error || out.ok === false) {
      throw Object.assign(new Error(out.error || "连接失败"), {code: out.code, status: response.status});
    }
    if (!isLongPoll && W.room && base) {
      const sample = Math.max(0, Math.min(2000, performance.now() - started));
      W.room.rttMs = W.room.rttMs ? W.room.rttMs * 0.7 + sample * 0.3 : sample;
    }
    return out;
  }
  function query(path, params, base, signal) {
    return request(path + "?" + new URLSearchParams(params), undefined, base, signal);
  }
  async function saveNickname(nickname, signal) {
    const profile = await request("/api/watch/nickname", {nickname}, "", signal);
    $("watch-room-nickname").value = profile.nickname;
    try { localStorage.removeItem(legacyNicknameKey); } catch (error) {}
    return profile.nickname;
  }
  async function loadNickname() {
    const input = $("watch-room-nickname");
    const profile = await request("/api/watch/nickname");
    if (input.value) return;
    if (profile.nickname) {
      input.value = profile.nickname;
      return;
    }
    let legacy = "";
    try { legacy = (localStorage.getItem(legacyNicknameKey) || "").trim().slice(0, 20); } catch (error) {}
    if (legacy) await saveNickname(legacy);
  }
  function clean(song) {
    const copy = JSON.parse(JSON.stringify(song));
    ["headers", "cookie", "authorization", "sourceUrl", "source_url", "audio_url", "video_url",
      "stream_url", "signed_url", "play_url", "playurl"].forEach((key) => {
      delete copy[key];
      if (copy.extra) delete copy.extra[key];
    });
    return copy;
  }
  function sharedQueue(queue, song) {
    const key = player.songKey(song);
    const index = queue.findIndex((item) => player.songKey(item) === key);
    const start = index < 100 ? 0 : Math.min(index - 49, queue.length - 100);
    return queue.slice(start, start + 100).map(clean);
  }
  function canAdvance(state) {
    return state && state.song && state.hostOnline !== false && state.hostStatus !== "reconnecting" &&
      state.isPlaying && !state.hostBuffering;
  }
  function targetTime(room) {
    if (!room.state) return 0;
    const state = room.state;
    const elapsed = canAdvance(state) ? Math.max(0, performance.now() - room.anchor) / 1000 : 0;
    const target = state.currentTime + elapsed * state.playbackRate;
    return state.duration ? Math.min(state.duration, target) : target;
  }

  function play(room, media) {
    if (!media.paused || media.error || room.playing.has(media) || room.blocked.has(media)) return;
    room.playing.add(media);
    media.play().catch((error) => {
      if (error.name === "NotAllowedError") room.blocked.add(media);
    }).finally(() => room.playing.delete(media));
  }
  function setPlaybackRateSafe(el, rate) {
    if (!el) return;
    const clamped = clampRate(rate);
    if (Math.abs((el.playbackRate || 1) - clamped) > 0.004) {
      el.playbackRate = clamped;
    }
  }
  function applySpeedSelect(rate) {
    const sel = $("lo-speed");
    if (!sel) return false;
    const val = String(rate);
    if (!Array.from(sel.options || []).some((opt) => opt.value === val)) return false;
    sel.value = val;
    return true;
  }
  function seek(media, target) {
    if (media.seeking || media.readyState < 1) return false;
    if (Number.isFinite(media.duration)) target = Math.min(target, media.duration);
    if (Math.abs(media.currentTime - target) > 0.04) media.currentTime = target;
    return true;
  }
  function followVideo(room, video, target, advancing, rate, baseRate) {
    if (!video) return;
    if (!advancing) video.pause();
    if (Number.isFinite(video.duration)) target = Math.min(target, video.duration);
    const drift = target - video.currentTime;
    const now = performance.now();
    // 播放中提高硬 seek 阈值(1.4s), 优先用平滑倍速追帧; 暂停/缓冲时也避免 80ms 级无意义硬 seek
    const seekThreshold = advancing ? 1.4 : 0.5;
    if (Math.abs(drift) > seekThreshold && now >= room.videoSeekAfter &&
        (ready(video) || !advancing) && seek(video, target)) {
      room.videoSeekAfter = now + 2200;
      room.videoDriftDir = 0;
      // 视频自主纠偏 seek 期间给 2.8s 宽限, 避免反手把正在播放的音频暂停
      if (advancing) room.videoGraceUntil = Math.max(room.videoGraceUntil || 0, now + 2800);
    }
    const anchorRate = Number.isFinite(baseRate) ? baseRate : rate;
    // 采用滞回阈值 + 固定离散档位(±0.04), 避免每 250ms 连续写入不同浮点倍速引起音画管线抖动
    if (!advancing || !ready(video)) {
      room.videoDriftDir = 0;
    } else {
      const absDrift = Math.abs(drift);
      const curDir = room.videoDriftDir || 0;
      if (curDir === 0) {
        if (absDrift > 0.35) room.videoDriftDir = Math.sign(drift);
      } else if (absDrift < 0.12 || Math.sign(drift) !== curDir) {
        room.videoDriftDir = absDrift > 0.35 ? Math.sign(drift) : 0;
      }
    }
    const adj = advancing ? (room.videoDriftDir || 0) * 0.04 : 0;
    const desired = Math.max(anchorRate - 0.08, Math.min(anchorRate + 0.08, anchorRate + adj));
    setPlaybackRateSafe(video, desired);
    if (advancing) play(room, video);
  }
  function stalled(room, media, now, held = false) {
    if (!media.src || room.blocked.has(media) || media.ended) return false;
    // 浏览器遇到断网、解码错误时也会自动暂停。不能每次轮询都清零失败时长。
    if (media.error || media.networkState === 3) return true;
    const last = room.progress.get(media);
    const playable = ready(media);
    if (!last || last.url !== media.src || (media.paused && held)) {
      room.progress.set(media, {
        url: media.src, pos: media.currentTime, at: now, playable,
        unreadySince: playable ? 0 : now,
      });
      return false;
    }
    if (!playable) {
      const since = last.unreadySince || now;
      room.progress.set(media, {
        url: media.src, pos: media.currentTime, at: last.at, playable: false, unreadySince: since,
      });
      // 对瞬时 seeking / readyState===2 增加防抖(视频 1800ms / 音频 1000ms), 避免短时补帧打断音频与全房暂停
      const isVideo = media !== audio;
      const debounce = media.readyState < 1 ? 800 : (isVideo ? 1800 : 1000);
      return !media.ended && now - since >= debounce;
    }
    if (Math.abs(media.currentTime - last.pos) > 0.04 || !last.playable) {
      room.progress.set(media, {
        url: media.src, pos: media.currentTime, at: now, playable: true, unreadySince: 0,
      });
      return false;
    }
    return !media.ended && now - last.at >= 2000;
  }
  function hostPosition(room) {
    const retry = room.retries.get(audio);
    return retry?.resumeAt != null && retry.url === audio.src ? retry.resumeAt : audio.currentTime;
  }
  function restoreReload(room, element) {
    const retry = room.retries.get(element);
    if (retry?.resumeAt == null || retry.url !== element.src || element.readyState < 1 || element.error) return;
    const host = room.role === "host";
    const position = !host ? targetTime(room) : element === audio ? retry.resumeAt : hostPosition(room);
    if (!seek(element, position)) return;
    retry.resumeAt = null;
    if (host && element === audio && element.seeking) room.recoverySeek = element.currentTime;
  }
  function retryMedia(room, media, blocked, now, targetPos) {
    if (!media.src || room.blocked.has(media)) return;
    let retry = room.retries.get(media);
    if (!retry || retry.url !== media.src) {
      retry = {url: media.src, since: now, nudgedAt: 0, attempts: 0};
      room.retries.set(media, retry);
    }
    if (!blocked) {
      retry.immediate = false;
      retry.failedSince = null;
      if (ready(media) && !media.paused && !media.seeking && now - retry.lastLoad > 5000) {
        retry.attempts = 0;
      }
      retry.since = now;
      retry.nudgedAt = 0;
      return;
    }
    const elapsed = now - retry.since;
    const failed = !!media.error || media.networkState === 3;
    if (failed) retry.failedSince ??= now;
    else retry.failedSince = null;
    const desired = Number.isFinite(targetPos) ? targetPos : media.currentTime;
    // 第一阶段(卡住 4.5s): 轻推一次 seek 打破 WebView2 seeking 卡死, 不销毁已有缓冲
    if (!failed && !retry.immediate && elapsed >= 4500 && !retry.nudgedAt && media.readyState >= 1) {
      retry.nudgedAt = now;
      const dur = Number.isFinite(media.duration) ? media.duration : desired;
      const nudged = Math.max(0, Math.min(dur, desired + (desired > 0.05 ? -0.02 : 0.02)));
      try {
        media.currentTime = nudged;
        if (media === audio && room.role === "host") room.recoverySeek = media.currentTime;
      } catch (e) {}
      return;
    }
    // 已明确失败的媒体不再等待卡顿超时。保留房主进度，成员按最新房间时钟恢复。
    const due = failed ? now - retry.failedSince >= playbackRetryDelay(retry.attempts + 1) : elapsed >= 9500;
    if (retry.immediate || due) {
      retry.immediate = false;
      retry.since = now;
      retry.nudgedAt = 0;
      retry.lastLoad = now;
      retry.attempts++;
      retry.failedSince = now;
      retry.resumeAt = Math.max(0, desired || 0);
      const url = new URL(media.src, location.href);
      if (url.origin === location.origin && ["/proxy", "/api/watch/peer/proxy"].includes(url.pathname)) {
        url.searchParams.set("watch_retry", Date.now());
        media.src = url.href;
        retry.url = media.src;
      } else media.load();
      room.progress.delete(media);
      room.videoSeekAfter = 0;
      room.videoGraceUntil = Math.max(room.videoGraceUntil || 0, now + 3500);
      if (media === audio && isMember()) room.pendingSeek = true;
    }
  }

  function syncHostSeek(room, target, now) {
    room.videoSeekAfter = 0;
    room.videoDriftDir = 0;
    room.videoGraceUntil = Math.max(room.videoGraceUntil || 0, now + 4000);
    room.progress.delete(audio);
    room.retries.delete(audio);
    const video = currentVideo();
    if (video) {
      room.progress.delete(video);
      room.retries.delete(video);
      if (video.readyState >= 1) {
        const dur = Number.isFinite(video.duration) ? video.duration : target;
        const clamped = Math.max(0, Math.min(target, dur));
        if (Math.abs(video.currentTime - clamped) > 0.15) {
          try { video.currentTime = clamped; } catch (e) {}
        }
      }
    }
  }

  function syncMember(room, now) {
    const state = room.state;
    if (!state || !state.song) return;
    if (liveSong(state.song)) {
      audio.pause();
      room.buffering = false;
      window.BiliLive?.setWatchPlaying?.(canAdvance(state));
      return;
    }
    const video = currentVideo();
    const canPlay = canAdvance(state);
    const sync = room.rateSync;
    if (sync?.settling && (now >= sync.settling.until || state.playbackRate === sync.settling.rate)) {
      sync.settling = null;
    }
    const settlingActive = !!(sync?.settling && now < sync.settling.until);
    const effectiveRate = room.holdRate
      ? room.holdRate.rate
      : (sync && sync.desired != null ? sync.desired : (settlingActive ? sync.settling.rate : state.playbackRate));
    const effectivePlay = canPlay || (!!room.holdRate && !!sync && (sync.playDesired || now < sync.holdPlayUntil));
    const holdRateConfirmed = !room.holdRate || Math.abs((state.playbackRate || 1) - room.holdRate.rate) < 0.01;
    const target = targetTime(room);
    restoreReload(room, audio);
    if (video) restoreReload(room, video);
    if (room.pendingSeek && seek(audio, target)) room.pendingSeek = false;
    if (!effectivePlay) {
      audio.pause();
      setPlaybackRateSafe(audio, effectiveRate);
      followVideo(room, video, target, false, effectiveRate, effectiveRate);
      room.buffering = false;
      return;
    }
    const audioStalled = stalled(room, audio, now, room.holdingAudio);
    const videoStalled = video && stalled(room, video, now, audioStalled);
    const waitingForVideo = videoStalled && now >= (room.videoGraceUntil || 0);
    room.holdingAudio = !!waitingForVideo && !audioStalled;
    const drift = target - audio.currentTime;
    room.buffering = !!(audioStalled || waitingForVideo);
    // 音频始终锁定房间基准倍速(长按快进时同步切换为目标倍速), 禁止微调 audio.playbackRate 以避免 Chromium WSOLA 重采样产生电流声/杂音
    setPlaybackRateSafe(audio, effectiveRate);
    if (!audioStalled && !waitingForVideo && !room.pendingSeek && holdRateConfirmed && !settlingActive) {
      if (Math.abs(drift) > 2.2 && now >= room.audioSeekAfter && seek(audio, target)) {
        room.audioSeekAfter = now + 2500;
      }
    }
    if (room.holdingAudio) audio.pause();
    else play(room, audio);
    const videoTarget = room.pendingSeek ? target : audio.currentTime;
    followVideo(room, video, videoTarget, (!audioStalled && !audio.paused) || !!videoStalled,
      effectiveRate, effectiveRate);
    retryMedia(room, audio, audioStalled, now, target);
    if (video) retryMedia(room, video, videoStalled, now, videoTarget);
  }

  function applyState(room, state) {
    if (!state || room !== W.room) return;
    const previous = room.state;
    if (previous && state.seq < previous.seq) return;
    const changed = !previous || previous.mediaRevision !== state.mediaRevision;
    const explicitSeek = !changed && previous.seekRevision !== state.seekRevision;
    const modeChanged = !changed && (
      previous.isPlaying !== state.isPlaying ||
      previous.playbackRate !== state.playbackRate ||
      previous.hostBuffering !== state.hostBuffering ||
      canAdvance(previous) !== canAdvance(state)
    );
    const now = performance.now();
    // 估算半程网络延迟做锚点补偿, 并对无显著偏差的 2s 心跳避免反复重锚引起时间抖动
    const halfRttSec = Math.min(0.6, (room.rttMs || 0) / 2000);
    const incomingPos = canAdvance(state)
      ? Math.min(state.duration || Infinity, state.currentTime + halfRttSec * (state.playbackRate || 1))
      : state.currentTime;
    const prevProjected = previous ? targetTime(room) : incomingPos;
    const posJump = Math.abs(incomingPos - prevProjected);
    const shouldReanchor = changed || explicitSeek || modeChanged || posJump >= 0.35;
    room.state = shouldReanchor ? Object.assign({}, state, {currentTime: incomingPos}) : Object.assign({}, state, {
      currentTime: prevProjected,
    });
    if (room.rateSync?.settling && state.playbackRate === room.rateSync.settling.rate) {
      room.rateSync.settling = null;
    }
    if (shouldReanchor) room.anchor = now;
    else room.anchor = now;
    // 直播的清晰度/线路以房主为准: 成员只在本机重取流, 弹幕仍走各自的账号
    const lp = state.liveParams;
    if (lp && isMember() && liveSong(state.song) && window.BiliLive?.isActive?.()) {
      const sig = JSON.stringify([lp.qn, lp.cdn, lp.line]);
      if (room.liveParamsSig !== sig) {
        const applied = window.BiliLive.applyWatchParams?.(lp);
        if (applied !== false) room.liveParamsSig = sig;
      }
    }
    if (changed || explicitSeek) {
      room.pendingSeek = true;
      room.audioSeekAfter = 0;
      room.videoSeekAfter = 0;
      room.videoDriftDir = 0;
      room.videoGraceUntil = Math.max(room.videoGraceUntil || 0, now + 3000);
      room.holdingAudio = false;
    } else if (canAdvance(previous) && !canAdvance(state) && Math.abs(incomingPos - audio.currentTime) > 1.2) {
      // 仅在暂停且偏差超过 1.2s 时才校准音频, 避免房主瞬时缓冲触发成员全轨硬 seek
      room.pendingSeek = true;
    }
    if (changed) {
      // 先记录本机页面，再关闭旧播放器。远端选片、连播和重连不应打断本机浏览。
      const requested = room.requestedView;
      room.requestedView = null;
      const showPlayer = playerPageOpen() || (!previous && room.resumeView) || !!(requested && state.song &&
        Date.now() < requested.until && requested.key === player.songKey(state.song));
      room.progress.clear();
      room.retries.clear();
      W.applying = true;
      try {
        if (!state.song) {
          if (window.BiliLive?.isActive?.()) window.BiliLive.closeRoom(true);
          media.clear(true);
        } else if (liveSong(state.song)) {
          media.close?.();
          audio.pause();
          // 成员端: 房间号+清晰度+线路取自房主, 流由本机用自己的账号解析
          const lp = state.liveParams || {};
          window.BiliLive?.openRoom?.(liveSeedFromSong(state.song), {
            fromWatchRoom: true,
            minimized: !showPlayer,
            wantPlay: canAdvance(state),
            // 任何房间都把会话带过去: 本机取流时优先用房主账号(弹幕仍用自己账号)
            watchRoomSession: room.session || "",
            qn: lp.qn,
            cdn: lp.cdn,
            line: lp.line,
            onClose: (fromExternal) => {
              if (!fromExternal && W.room === room && room.persistent && canControl()) {
                submitCommand("pause");
              }
            },
          });
          room.liveParamsSig = (lp.qn != null || lp.cdn != null || lp.line != null)
            ? JSON.stringify([lp.qn, lp.cdn, lp.line]) : "";
        } else {
          if (window.BiliLive?.isActive?.()) window.BiliLive.closeRoom(true);
          const index = state.queue.findIndex((song) => player.songKey(song) === player.songKey(state.song));
          media.apply({
            song: state.song, feedQueue: index < 0 ? [state.song] : state.queue,
            index: Math.max(index, 0), feedMode: true, feedLocked: true,
            playing: false, time: state.currentTime, duration: state.duration,
            rate: state.playbackRate, qn: state.currentQn, song_rev: state.mediaRevision,
            state_seq: state.seq, anchor_wall_ms: Date.now(),
          }, showPlayer);
        }
      } finally {
        W.applying = false;
      }
    } else if (previous.playbackRate !== state.playbackRate && !room.holdRate && room.rateSync?.desired == null) {
      if (applySpeedSelect(state.playbackRate)) {
        window.MusicHubControls?.refreshSelects();
      }
    }
    if (changed) window.MusicHubControls?.refreshSelects();
    syncMember(room, performance.now());
    player.tick();
    if (changed) render();
  }

  function normalizeMediaMode(mode) {
    const s = String(mode || "all").trim().toLowerCase();
    return (s === "music" || s === "video") ? s : "all";
  }
  function mediaModeLabel(mode) {
    const m = normalizeMediaMode(mode);
    return m === "music" ? "仅音乐" : m === "video" ? "仅视频" : "都可以";
  }
  function isVideoMedia(song) {
    if (!song || typeof song !== "object") return false;
    const src = String(song.source || "").toLowerCase();
    if (["bilibili", "bilibili_live", "douyin", "douyu", "douyu_live"].includes(src)) return true;
    const ex = song.extra && typeof song.extra === "object" ? song.extra : {};
    return !!(ex.is_live || ex.is_video);
  }
  function mediaAllowedInRoom(song, mode) {
    const m = normalizeMediaMode(mode);
    if (m === "all") return true;
    const isVid = isVideoMedia(song);
    return m === "music" ? !isVid : isVid;
  }

  function applyPermissions(room, state) {
    if (!state || Number(state.controlEpoch || 0) < room.controlEpoch) return;
    const allowed = state.allowMemberControl === true;
    const epoch = Number(state.controlEpoch || 0);
    const mode = state.mediaMode !== undefined ? normalizeMediaMode(state.mediaMode) : normalizeMediaMode(room.mediaMode);
    if (room.allowControl === allowed && room.controlEpoch === epoch && room.mediaMode === mode) return;
    room.allowControl = allowed;
    room.controlEpoch = epoch;
    room.mediaMode = mode;
    if (W.room === room) render();
  }

  async function submitCommand(action, details, openPlayer = false) {
    const room = W.room;
    if (!canControl()) { toast("房主已限制成员操作"); return; }
    // 仅本机主动点开的视频卡片可以在选片应答到达时展开播放器。
    const view = openPlayer && !playerPageOpen()
      ? {key: player.songKey(details.song), until: Date.now() + 12000} : null;
    if (action === "select") room.requestedView = view;
    try {
      const out = await request("/api/watch/command", Object.assign({
        session: room.session, action, mediaRevision: Number(room.state?.mediaRevision || 0),
      }, details), room.base, room.abort.signal);
      if (W.room === room && room.persistent && out?.state) applyState(room, out.state);
    } catch (error) {
      if (room.requestedView === view) room.requestedView = null;
      if (W.room === room) toast(error.message);
    }
  }

  function receiveCommand(command) {
    const room = W.room;
    if (!room.allowControl || room.permissionPending || command.controlEpoch !== room.controlEpoch) return;
    const action = command.action;
    if (action === "select") window.WatchRoom.beforePlay(command.song, command.queue);
    else if (action === "play" || action === "pause") {
      window.WatchRoom.intent(action, {}, () => {
        if (room.liveSong) {
          window.BiliLive?.setWatchPlaying?.(action === "play");
        } else if (action === "play") play(room, audio);
        else audio.pause();
      });
    } else if (action === "prev" || action === "next") {
      if (room.sharing && media.step) media.step(action === "next" ? 1 : -1);
    } else if (action === "seek" && room.sharing) {
      const duration = Number.isFinite(audio.duration) ? audio.duration : command.value;
      const target = Math.max(0, Math.min(command.value, duration));
      audio.currentTime = target;
      syncHostSeek(room, target, performance.now());
      room.explicitSeek = room.dirty = true;
    } else if (action === "set_rate" && room.sharing) {
      media.rate(command.value);
      room.dirty = true;
      wakeHost();
    } else if (action === "media_reload" && room.sharing && !room.liveSong && media.song()?.source === "bilibili") {
      room.qn = command.value;
      media.quality(room.qn);
      room.dirty = true;
    }
  }

  async function savePermissions(allowed, mediaMode = undefined) {
    const room = W.room;
    if (!room || !canManageRoom() || room.permissionPending) return;
    room.permissionPending = true;
    render();
    try {
      const payload = {session: room.session, allowMemberControl: allowed};
      if (room.persistent && mediaMode !== undefined) payload.mediaMode = normalizeMediaMode(mediaMode);
      const out = await request("/api/watch/permissions", payload, room.base);
      if (W.room === room) applyPermissions(room, out);
    } catch (error) {
      if (W.room === room) toast(error.message);
    } finally {
      room.permissionPending = false;
      if (W.room === room) render();
    }
  }

  function hostSnapshot(room, full) {
    if (room.sharing && room.liveSong) {
      const live = clean(room.liveSong);
      const state = {
        currentTime: 0,
        duration: 0,
        isPlaying: !!room.wantsPlay,
        playbackRate: 1,
        currentQn: room.qn,
        hostBuffering: false,
        liveParams: room.liveParams || null,
      };
      if (full) {
        state.song = live;
        state.queue = [live];
        state.index = 0;
      }
      return state;
    }
    const song = room.sharing && shareableSong(media.song()) ? media.song() : null;
    const state = {
      currentTime: song ? hostPosition(room) : 0,
      duration: song ? (Number.isFinite(audio.duration) ? audio.duration : Number(song.duration) || 0) : 0,
      isPlaying: !!song && room.wantsPlay, playbackRate: audio.playbackRate,
      currentQn: room.qn, hostBuffering: room.buffering,
    };
    if (full) {
      state.song = song ? clean(song) : null;
      state.queue = song ? sharedQueue(media.queue().filter(shareableSong), song) : [];
      state.index = state.song
        ? state.queue.findIndex((item) => player.songKey(item) === player.songKey(state.song)) : -1;
    }
    return state;
  }
  async function sendHost(room, now) {
    if (room.writing || now < room.retryAfter) return;
    const full = room.dirty;
    if (!full && now < room.heartbeatAt && room.buffering === room.sentBuffering) return;
    const state = hostSnapshot(room, full);
    const explicitSeek = room.explicitSeek;
    room.dirty = room.explicitSeek = false;
    room.writing = true;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 4500);
    try {
      const session = room.session;
      const out = full
        ? await request("/api/watch/state", {session, state, seek: explicitSeek}, "", controller.signal)
        : await request("/api/watch/heartbeat", {
            session, seq: room.state.seq, currentTime: state.currentTime, isPlaying: state.isPlaying,
            playbackRate: state.playbackRate, hostBuffering: state.hostBuffering,
          }, "", controller.signal);
      if (out.resync) room.dirty = true;
      if (out.state) {
        room.state = out.state;
        if (W.room === room) render();
      }
      room.writeError = "";
      room.writeAttempts = 0;
      room.heartbeatAt = performance.now() + 5000;
      room.sentBuffering = state.hostBuffering;
    } catch (error) {
      room.dirty = room.dirty || full;
      room.explicitSeek = room.explicitSeek || explicitSeek;
      room.retryAfter = performance.now() + playbackRetryDelay(++room.writeAttempts);
      room.writeError = controller.signal.aborted ? "房主同步超时，正在重试…" : error.message;
    } finally {
      clearTimeout(timeout);
      room.writing = false;
    }
  }

  function syncHost(room, now) {
    if (room.sharing && room.liveSong) {
      const key = player.songKey(room.liveSong);
      if (key !== room.songKey) {
        room.songKey = key;
        room.dirty = true;
      }
      room.buffering = false;
      room.holdingAudio = false;
      audio.pause();
      window.BiliLive?.setWatchPlaying?.(!!room.wantsPlay);
      sendHost(room, now);
      return;
    }
    const song = room.sharing && shareableSong(media.song()) ? media.song() : null;
    const key = song ? player.songKey(song) : "";
    if (key !== room.songKey) {
      room.songKey = key;
      room.dirty = true;
      room.progress.clear();
      room.retries.clear();
      room.recoverySeek = null;
      room.videoGraceUntil = Math.max(room.videoGraceUntil || 0, now + 3000);
    }
    const video = song ? currentVideo() : null;
    if (song) restoreReload(room, audio);
    if (video) restoreReload(room, video);
    const requested = !!song && room.wantsPlay && !audio.ended;
    const audioStalled = requested && (room.blocked.has(audio) || stalled(room, audio, now, room.holdingAudio));
    const videoStalled = requested && video && stalled(room, video, now, audioStalled);
    const waitingForVideo = videoStalled && now >= (room.videoGraceUntil || 0);
    room.buffering = !!(audioStalled || waitingForVideo);
    room.holdingAudio = !!waitingForVideo;
    if (room.holdingAudio) audio.pause();
    else if (requested) play(room, audio);
    if (song) {
      followVideo(room, video, hostPosition(room), requested && (!audioStalled || !!videoStalled),
        audio.playbackRate, audio.playbackRate);
    }
    // 房主重载期间保持原有进度，避免把临时的 0 秒同步给全房。
    if (requested) {
      retryMedia(room, audio, audioStalled, now, hostPosition(room));
      if (video) retryMedia(room, video, videoStalled, now, hostPosition(room));
    }
    sendHost(room, now);
  }

  async function poll(room, wait = 20) {
    if (W.room !== room) return;
    clearTimeout(room.pollTimer);
    room.pollAbort?.abort();
    room.pollStartedAt = Date.now();
    const {session, base, abort} = room;
    let delay = 30;
    // 客户端兜底超时(28s): 防止移动网络/锁屏后半开 TCP 僵尸连接把长轮询永久卡死
    const reqCtrl = new AbortController();
    const onRoomAbort = () => reqCtrl.abort();
    abort.signal.addEventListener("abort", onRoomAbort, {once: true});
    const pollTimeout = setTimeout(() => reqCtrl.abort(), 28000);
    room.pollAbort = reqCtrl;
    try {
      const out = await query("/api/watch/events", {session, since: room.eventSeq, wait}, base, reqCtrl.signal);
      if (W.room !== room || room.pollAbort !== reqCtrl) return;
      const reconnected = !!room.pollError;
      room.pollError = "";
      room.pollAttempts = 0;
      room.eventSeq = out.seq;
      applyPermissions(room, out.state);
      updateMembers(room, out);
      const messages = (out.events || []).filter((event) => event.type === "chat");
      if (messages.length) {
        room.chat = room.chat.concat(messages.map((event) => event.payload)).slice(-100);
        renderChat();
      }
      if (room.persistent) {
        if (typeof out.roomName === "string" && out.roomName && out.roomName !== room.roomName) {
          room.roomName = out.roomName;
          render();
        }
        if (typeof out.hasCookie === "boolean" && out.hasCookie !== room.hasCookie) {
          room.hasCookie = out.hasCookie;
          render();
        }
        const migrated = (out.events || []).find((event) => event.type === "room-migrated" && event.payload?.newBase);
        if (migrated) {
          followRoomMigration(room, migrated.payload);
          return;
        }
        const ckUpdated = (out.events || []).some((event) => event.type === "cookie-updated");
        if (ckUpdated && room.key) {
          request("/api/watch/kook/cookie-refresh", {
            base: room.base, session: room.session, mediaKey: room.key, roomId: room.roomId,
          }).then((res) => {
            if (W.room === room && typeof res.hasCookie === "boolean") {
              room.hasCookie = res.hasCookie;
              render();
            }
          }).catch(() => {});
        }
      }
      if (isMember()) applyState(room, out.state);
      else for (const event of out.events || []) {
        if (event.type === "watch-command") receiveCommand(event.payload);
      }
      if (reconnected) wakeMedia(room);
    } catch (error) {
      if (W.room !== room || room.pollAbort !== reqCtrl) return;
      if (error.code === "watch-session-expired" && room.role !== "host") {
        W.pending = connectionInfo(room);
        W.pending.resumeView = playerPageOpen();
        if (!room.persistent) W.pending.chat = room.chat;
        leave(true);
        resumePendingRoom();
        return;
      }
      if (error.code === "watch-session-ended" || error.status === 410) {
        leave();
        setNotice(error.message);
        toast(error.message);
        return;
      }
      room.pollError = reqCtrl.signal.aborted && !abort.signal.aborted
        ? "轮询超时，正在重连…"
        : ("连接中断，正在重试：" + error.message);
      delay = playbackRetryDelay(++room.pollAttempts);
    } finally {
      clearTimeout(pollTimeout);
      abort.signal.removeEventListener("abort", onRoomAbort);
      if (room.pollAbort === reqCtrl) {
        room.pollAbort = null;
        if (W.room === room) room.pollTimer = setTimeout(() => poll(room), delay);
      }
    }
  }
  function start(room) {
    const initialChat = Array.isArray(room.chat) ? room.chat.slice(-100) : [];
    Object.assign(room, {
      abort: new AbortController(), playing: new Set(), blocked: new Set(),
      progress: new Map(), retries: new Map(), chat: initialChat, anchor: performance.now(),
      audioSeekAfter: 0, videoSeekAfter: 0, videoDriftDir: 0, heartbeatAt: 0, retryAfter: 0,
      writeAttempts: 0, pollAttempts: 0,
      videoGraceUntil: performance.now() + 3000, rttMs: 0,
      holdRate: null,
      rateSync: { desired: null, playDesired: false, lastSent: null, holdPlayUntil: 0, settling: null, running: false },
    });
    W.room = room;
    try { window.pywebview?.api?.set_video_active?.(true); } catch (e) {}
    try {
      // 后台保活不接收历史事件、不推进前台的 eventSeq。
      const params = new URLSearchParams({session: room.session, since: Number.MAX_SAFE_INTEGER, wait: 0, keepalive: 1});
      if (!room.base) {
        params.set("t", document.querySelector('meta[name="mh-token"]')?.content || "");
      }
      const heartbeat = peerUrl(room.base, "/api/watch/events?" + params);
      window.MHNative?.setWatchRoomActive?.(true, heartbeat);
    } catch (e) {}
    if (room.role === "host") syncHost(room, performance.now());
    room.timer = setInterval(() => {
      const v = currentVideo();
      if (document.hidden && !room.state?.isPlaying && audio.paused && (!v || v.paused)) return;
      const now = performance.now();
      if (room.role === "host") syncHost(room, now);
      else syncMember(room, now);
      player.tick();
      updateStatus(room);
    }, 250);
    poll(room);
    render();
  }
  function updateStatus(room) {
    const state = room.state;
    let status = "";
    if (!room.persistent && room.role === "member" && state && state.hostOnline === false) status = "房主已断开，请让房主打开播放器。";
    else if (!room.persistent && room.role === "member" && state && state.hostStatus === "reconnecting") status = "等待房主恢复连接，播放已暂停。";
    else if (room.blocked.has(audio) || room.blocked.has(currentVideo())) status = "请点击播放按钮，允许浏览器播放。";
    else if (!room.persistent && room.role === "member" && state && state.hostBuffering) status = "房主缓冲中，房间进度已暂停。";
    else if (room.buffering) {
      status = room.persistent
        ? "本机缓冲中，恢复后自动同步进度。"
        : (room.role === "host" ? "缓冲中，房间进度已暂停。" : "本机缓冲中，恢复后自动追赶房主。");
    }
    const notice = room.pollError || room.writeError || W.notice || status;
    if ($("watch-room-notice").textContent !== notice) {
      $("watch-room-notice").textContent = notice;
    }
  }
  function setNotice(text) {
    W.notice = text || "";
    if (W.room) updateStatus(W.room);
    else $("watch-room-notice").textContent = W.notice;
  }
  function renderChat() {
    const messages = W.room ? W.room.chat : [];
    const log = $("watch-room-chat");
    const follow = log.scrollHeight - log.clientHeight - log.scrollTop < 36;
    const rows = messages.map((item) => {
      let entry = chatRows.get(item);
      if (!entry) {
        const row = document.createElement("div");
        const sender = document.createElement("b");
        const text = document.createElement("span");
        row.className = "room-msg";
        sender.textContent = item.name;
        text.textContent = item.text;
        row.append(sender, text);
        entry = {row, text, hasSticker: false};
        chatRows.set(item, entry);
      }
      const sticker = (item.emoteId && emotes.byId.get(item.emoteId)) ||
        (item.image ? item : null) ||
        emotes.byText?.get(item.text);
      if (sticker && !entry.hasSticker) {
        const image = stickerImage(sticker, () => { entry.text.hidden = false; });
        if (image) {
          entry.hasSticker = true;
          entry.text.hidden = true;
          entry.row.append(image);
        }
      }
      return entry.row;
    });
    for (const row of [...log.children]) {
      if (!rows.includes(row)) row.remove();
    }
    if (rows.length) {
      if (!log.childElementCount) log.textContent = "";
      for (const row of rows) {
        if (row.parentNode !== log) log.append(row);
      }
    } else log.textContent = "还没有消息";
    if (follow) log.scrollTop = log.scrollHeight;
    if (W.roomView === "chat" && !$("watch-room-panel").classList.contains("hidden")) {
      const missingIds = [...new Set(messages.map((item) => item.emoteId)
        .filter((id) => id && !emotes.byId.has(id) && !emotes.resolving.has(id) && !emotes.missing.has(id)))];
      if (missingIds.length) {
        resolveEmoteIds(missingIds);
      } else if (!emotes.byText && !emotes.pending && Date.now() >= emotes.retryAt &&
          messages.some((item) => !item.image && !item.emoteId && /^\[[^\[\]]{1,78}\]$/.test(item.text))) {
        loadEmotes().catch(() => {});
      }
    }
  }
  function stickerImage(item, onError) {
    if (typeof item.image !== "string" ||
        !/^https:\/\/i[0-9]+\.hdslb\.com\/bfs\/(?:emote|garb)\/[A-Za-z0-9._/-]+$/.test(item.image) ||
        item.image.split("/").some((part) => part === "." || part === "..")) return null;
    const image = document.createElement("img");
    image.className = "watch-sticker";
    image.alt = item.text || "表情";
    image.loading = "lazy";
    const proxyUrl = (address) => withTok("/imgproxy?url=" + encodeURIComponent(address));
    image.onerror = () => {
      image.onerror = () => { image.remove(); onError(); };
      image.src = proxyUrl(item.image + "@96w_96h.webp");
    };
    image.src = proxyUrl(item.image);
    return image;
  }
  function updateMembers(room, data) {
    if (!Array.isArray(data.members)) return;
    const fingerprint = JSON.stringify([data.onlineCount, data.memberCount, data.memberLimit, data.members]);
    if (room.membersFingerprint === fingerprint) return;
    room.membersFingerprint = fingerprint;
    room.members = data.members;
    room.onlineCount = data.onlineCount;
    room.memberCount = data.memberCount;
    room.memberLimit = data.memberLimit;
    renderMembers();
  }
  function renderMembers() {
    const room = W.room;
    const members = room?.members;
    let count = "";
    if (room?.persistent && members) {
      const online = Number(room.onlineCount ?? members.filter((m) => m.online !== false).length);
      const total = Number(room.memberCount ?? members.length);
      const limit = Number(room.memberLimit || 20);
      count = online + "/" + total + "/" + limit;
    } else if (members) {
      count = members.length + "/" + (room.memberLimit || 20);
    }
    const membersBtn = $("watch-room-show-members");
    membersBtn.textContent = "房间成员" + (count ? " · " + count : "");
    membersBtn.title = room?.persistent && count ? "在线人数 / 房间成员数 / 房间人数上限" : "";
    $("watch-room-rename").classList.toggle("hidden", !members);
    const self = members?.find((member) => member.self);
    $("watch-room-new-name").placeholder = self ? self.name : "新昵称";
    const list = $("watch-room-members");
    if (!members) {
      list.textContent = room ? "等待房主同步成员列表" : "";
      return;
    }
    list.replaceChildren(...members.map((member) => {
      const row = document.createElement("li");
      const offline = room.persistent && member.online === false;
      if (offline) row.className = "member-offline";
      const label = document.createElement("span");
      const hostTag = member.host ? (room.persistent ? " · 创建者" : " · 房主") : "";
      const stateTag = room.persistent ? (offline ? " · 离线" : " · 在线") : "";
      label.textContent = member.name + hostTag + (member.self ? " · 你" : "") + stateTag;
      row.append(label);
      if (canManageRoom() && !member.host) {
        const kick = document.createElement("button");
        kick.type = "button";
        kick.className = "go-btn ghost";
        kick.textContent = "移出";
        kick.setAttribute("aria-label", "移出 " + member.name);
        kick.onclick = async () => {
          const tip = room.persistent
            ? "将 " + member.name + " 移出持久房间？（移出后需重新输入密码加入）"
            : "将 " + member.name + " 移出房间？";
          const ok = await window.MusicHubControls.confirm(tip, {title: "移出成员", okText: "移出"});
          if (ok) {
            kick.disabled = true;
            membershipCommand({action: "kick", memberId: member.id}).finally(() => kick.disabled = false);
          }
        };
        row.append(kick);
      }
      return row;
    }));
  }
  async function membershipCommand(body) {
    const room = W.room;
    if (!room) return false;
    setNotice("");
    try {
      await request("/api/watch/command", {session: room.session, ...body}, room.base, room.abort.signal);
      return W.room === room;
    } catch (error) {
      if (W.room === room) setNotice(error.message);
      return false;
    }
  }
  function render() {
    const room = W.room;
    renderLobby();
    const roleLabel = !room
      ? "未连接"
      : (room.persistent ? (room.isOwner ? "持久房间 · 创建者" : "持久房间") : (room.role === "host" ? "房主" : "观众"));
    $("watch-room-role").textContent = roleLabel;
    $("watch-room-policy").classList.toggle("hidden", !canManageRoom());
    $("watch-room-restrict").checked = !!room && !room.allowControl;
    $("watch-room-restrict").disabled = !!room && !!room.permissionPending;
    const permBase = room?.allowControl
      ? "所有成员可操作播放"
      : (room?.persistent ? "仅创建者可操作播放" : "仅房主可操作播放");
    $("watch-room-permission-label").textContent = room?.persistent
      ? (permBase + " · 类型：" + mediaModeLabel(room.mediaMode))
      : permBase;
    const mediaModeBox = $("watch-room-media-mode-box");
    if (mediaModeBox) {
      const canSetMode = !!(room?.persistent && canManageRoom());
      mediaModeBox.classList.toggle("hidden", !canSetMode);
      const modeSel = $("watch-room-active-media-mode");
      if (canSetMode && modeSel) {
        const mv = normalizeMediaMode(room.mediaMode);
        if (modeSel.value !== mv) {
          modeSel.value = mv;
          window.MusicHubControls?.syncSelect?.(modeSel);
        }
        modeSel.disabled = !!room.permissionPending;
      }
    }
    const cookieStatus = $("watch-room-cookie-status");
    if (cookieStatus) {
      cookieStatus.classList.toggle("hidden", !room?.persistent);
      cookieStatus.textContent = room?.persistent
        ? (room.hasCookie ? "服务器已加密保存房间 Cookie · 无需房主在线即可直连播放" : "暂未配置房间 Cookie · 点击下方可加密同步本机账号 Cookie")
        : "";
    }
    const kookActions = $("watch-room-kook-actions");
    if (kookActions) kookActions.classList.toggle("hidden", !room?.persistent);
    const syncCookieBtn = $("watch-room-sync-cookie");
    if (syncCookieBtn) syncCookieBtn.disabled = !room?.persistent || !canControl() || !!room?.syncingCookie;
    const dissolveBtn = $("watch-room-dissolve");
    if (dissolveBtn) dissolveBtn.classList.toggle("hidden", !(room?.persistent && room.isOwner));
    const renameRoomForm = $("watch-room-rename-room");
    if (renameRoomForm) {
      const canRenameRoom = !!(room?.persistent && room.isOwner);
      renameRoomForm.classList.toggle("hidden", !canRenameRoom);
      const nameInput = $("watch-room-name-input");
      if (canRenameRoom && nameInput && document.activeElement !== nameInput) {
        nameInput.value = room.roomName || "";
      }
    }
    const nodeSwitchRow = $("watch-room-node-switch");
    if (nodeSwitchRow) {
      const canSwitchNode = !!(room?.persistent && room.isOwner);
      nodeSwitchRow.classList.toggle("hidden", !canSwitchNode);
      if (canSwitchNode) {
        if (!relayState.nodes.length && !relayState.probing) refreshRelaysStatus(false);
        populateNodeSelects(parseNodeIdFromBase(room.base));
        const btn = $("watch-room-switch-node-btn");
        if (btn) btn.disabled = !!room.switchingNode;
      }
    }
    $("watch-room-share-code").value = room?.roomId || "";
    $("watch-room-copy").disabled = !room?.roomId;
    const activeSong = room && (room.liveSong || (room.state && room.state.song));
    const titleEl = $("watch-room-title");
    titleEl.textContent = (activeSong && activeSong.title) || "尚未点播";
    const isActiveLive = liveSong(activeSong);
    titleEl.style.cursor = isActiveLive ? "pointer" : "";
    titleEl.title = isActiveLive ? "点击回到直播间" : "";
    titleEl.onclick = isActiveLive ? () => {
      setPanel(false);
      window.BiliLive?.openRoom?.(liveSeedFromSong(activeSong), {
        fromWatchRoom: true,
        watchRoomSession: room.session || "",
      });
    } : null;
    $("btn-watch").textContent = room ? (room.persistent ? "一起看 · 持久房" : "一起看 · 已连接") : "一起看";
    $("watch-room-open").classList.toggle("hidden", !room);
    $("watch-room-open-dy")?.classList.toggle("hidden", !room);
    $("watch-room-open-karaoke")?.classList.toggle("hidden", !room);
    $("watch-room-open-live")?.classList.toggle("hidden", !room);
    $("watch-room-open-live-fs")?.classList.toggle("hidden", !room);
    $("blive-close")?.classList.toggle("hidden", !!room);
    $("videopage")?.classList.toggle("has-room-chat", !!room);
    renderMembers();
    renderChat();
  }
  function renderLobby() {
    const view = W.room ? W.roomView : W.view;
    const headings = {lobby: "一起看", create: "创建房间", list: "房间列表", join: "加入房间",
      active: (W.room?.persistent && W.room.roomName) ? W.room.roomName : "一起看",
      chat: "房间聊天", members: "房间成员"};
    $("watch-room-heading").textContent = headings[view];
    $("watch-room-role").classList.toggle("hidden", view !== "active");
    for (const [name, id] of Object.entries({
      lobby: "watch-room-lobby", create: "watch-room-create-menu",
      list: "watch-room-list-menu", join: "watch-room-join-menu",
      active: "watch-room-active", chat: "watch-room-chat-view", members: "watch-room-members-view",
    })) $(id).classList.toggle("hidden", view !== name);
    $("watch-room-lobby-extras")?.classList.toggle("hidden", view !== "lobby");
    $("watch-room-leave").classList.toggle("hidden", view !== "active");
    $("watch-room-chat-details").classList.toggle("hidden", view !== "chat");
    const hasNickname = view === "create" || view === "join";
    $("watch-room-nickname-field").classList.toggle("hidden", !hasNickname);
    $("watch-room-nickname").setAttribute("form", hasNickname ? "watch-room-" + view + "-menu" : "");
    const close = $("watch-room-close");
    const canGoBack = view !== "lobby" && view !== "active" && view !== "chat";
    close.querySelector("svg").classList.toggle("hidden", canGoBack);
    close.querySelector("span").classList.toggle("hidden", !canGoBack);
    close.title = canGoBack ? "返回" : "收起";
    close.setAttribute("aria-label", close.title);
  }
  function updateCreateScopeUI() {
    const scope = $("watch-room-scope")?.value || "lan";
    const isKook = scope === "kook";
    const usesRelay = scope === "server" || isKook;
    const nameField = $("watch-room-name-field");
    if (nameField) nameField.classList.toggle("hidden", !isKook);
    const modeRow = $("watch-room-media-mode-row");
    if (modeRow) modeRow.classList.toggle("hidden", !isKook);
    const nodeField = $("watch-room-node-field");
    if (nodeField) {
      nodeField.classList.toggle("hidden", !usesRelay);
      if (usesRelay) {
        if (!relayState.nodes.length && !relayState.probing) refreshRelaysStatus(true);
        else populateNodeSelects();
      }
    }
    const limitHint = $("watch-room-limit-hint");
    if (limitHint) {
      limitHint.textContent = isKook
        ? "0 为自适应，最多 20 人同时在线（无需房主在线）"
        : "0 为自适应，最多 20 人（含房主）";
    }
  }
  function setLobbyView(view) {
    window.MusicHubControls?.closeSelect();
    W.view = view;
    if (view !== "join") W.selectedRoom = null;
    setNotice("");
    if (view === "create") updateCreateScopeUI();
    renderLobby();
    clearInterval(directory.timer);
    if (view === "list") {
      renderDirectory();
      refreshDirectory();
      directory.timer = setInterval(refreshDirectory, 10000);
    }
  }
  function roomLabel(room) {
    const baseName = room.name || (room.persistent ? "持久房间" : "房主");
    return baseName + " · " + room.roomId + (room.title ? " · " + room.title : "");
  }
  function createLockIcon() {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-label", "需要密码");
    svg.setAttribute("class", "room-lock-icon");
    const rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
    rect.setAttribute("x", "5");
    rect.setAttribute("y", "11");
    rect.setAttribute("width", "14");
    rect.setAttribute("height", "10");
    rect.setAttribute("rx", "2");
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", "M8 11V7a4 4 0 0 1 8 0v4");
    svg.append(rect, path);
    return svg;
  }
  function createMyRoomIcon() {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "currentColor");
    svg.setAttribute("aria-label", "我的房间");
    svg.setAttribute("class", "room-mine-icon");
    const title = document.createElementNS("http://www.w3.org/2000/svg", "title");
    title.textContent = "我的房间";
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", "M12 2.5l2.9 5.88 6.5.95-4.7 4.58 1.11 6.48L12 17.33l-5.81 3.06 1.11-6.48-4.7-4.58 6.5-.95L12 2.5z");
    svg.append(title, path);
    return svg;
  }
  function setRoomLabelContent(el, room) {
    el.textContent = "";
    if (room.savedAccess) el.appendChild(createMyRoomIcon());
    else if (room.hasPassword) el.appendChild(createLockIcon());
    el.appendChild(document.createTextNode(roomLabel(room)));
  }
  function renderDirectory() {
    const list = $("watch-room-directory");
    const keyword = $("watch-room-room-query").value.trim().toLowerCase();
    const matched = [...directory.lan, ...directory.server].filter((room) => {
      const label = (room.savedAccess ? "我的房间 " : "") +
        (room.source === "lan" ? "局域网" : (room.persistent ? "持久 KOOK 服务器" : "即时 服务器"));
      return (label + " " + roomLabel(room)).toLowerCase().includes(keyword);
    });
    // 已加入/创建的房间置顶显示在其他房间上方
    directory.visible = [
      ...matched.filter((room) => !!room.savedAccess),
      ...matched.filter((room) => !room.savedAccess),
    ];
    const fragment = document.createDocumentFragment();
    for (const [index, room] of directory.visible.entries()) {
      const item = document.createElement("button");
      const badge = document.createElement("span");
      const name = document.createElement("span");
      item.type = "button";
      item.className = "watch-directory-row" + (room.savedAccess ? " is-mine" : "");
      item.dataset.roomIndex = index;
      item.disabled = !!W.connecting;
      badge.className = "room-badge";
      if (room.source === "lan") {
        badge.textContent = "局域网";
      } else if (room.persistent) {
        const online = Number(room.onlineCount || 0);
        const total = Number(room.memberCount ?? online);
        const limit = Number(room.memberLimit || 20);
        const modePrefix = room.mediaMode && room.mediaMode !== "all" ? (mediaModeLabel(room.mediaMode) + " · ") : "";
        badge.textContent = modePrefix + online + "/" + total + "/" + limit;
        badge.title = "在线 " + online + " / 成员 " + total + " / 上限 " + limit + " · 类型：" + mediaModeLabel(room.mediaMode);
      } else {
        badge.textContent = "即时";
      }
      name.className = "room-label";
      setRoomLabelContent(name, room);
      item.append(badge, name);
      fragment.appendChild(item);
    }
    if (!directory.visible.length) {
      const empty = document.createElement("div");
      empty.className = "room-empty";
      empty.textContent = directory.pending ? "正在查找房间…" : "没有找到房间";
      fragment.appendChild(empty);
    }
    list.replaceChildren(fragment);
    $("watch-room-directory-status").textContent = directory.serverError;
  }
  function setRefreshBtnSpin(btn, on, startedAt) {
    if (!btn) return;
    if (btn._spinTimer) { clearTimeout(btn._spinTimer); btn._spinTimer = null; }
    if (on) {
      btn.disabled = true;
      btn.classList.add("is-spinning");
      return;
    }
    const remain = startedAt ? Math.max(0, 420 - (Date.now() - startedAt)) : 0;
    const stop = () => {
      btn._spinTimer = null;
      btn.disabled = false;
      btn.classList.remove("is-spinning");
    };
    if (remain > 0) btn._spinTimer = setTimeout(stop, remain);
    else stop();
  }
  async function refreshDirectory() {
    if (document.hidden || W.room || W.view !== "list" || directory.pending || $("watch-room-panel").classList.contains("hidden")) return;
    directory.pending = true;
    const btn = $("watch-room-refresh");
    const startedAt = Date.now();
    setRefreshBtnSpin(btn, true);
    renderDirectory();
    try {
      await Promise.all(["lan", "server"].map(async (source) => {
        try {
          const out = await query("/api/watch/rooms", {source});
          directory[source] = out.rooms || [];
          if (source === "server") directory.serverError = "";
        } catch (error) {
          directory[source] = [];
          if (source === "server") directory.serverError = "房间服务器暂时不可用，可尝试加入局域网房间。";
        }
        renderDirectory();
      }));
    } finally {
      directory.pending = false;
      renderDirectory();
      setRefreshBtnSpin(btn, false, startedAt);
    }
  }
  function connectionInfo(room) {
    return {session: room.session, base: room.base, roomId: room.roomId, name: room.roomName,
      persistent: room.persistent};
  }
  let savingRoom = Promise.resolve();
  function rememberRoom(info) {
    savingRoom = savingRoom.then(() => request("/api/watch/last-room", info || {})).catch(() => {});
  }
  async function resumePendingRoom() {
    const saved = W.pending;
    if (!saved || W.room || W.connecting || W.resuming) return;
    if (!saved.persistent && (document.hidden || W.appHidden)) return;
    clearTimeout(W.resumeTimer);
    W.resuming = true;
    try {
      if (!saved.persistent && !saved.confirmed) {
        const ok = await window.MusicHubControls.confirm(
          "是否重新连接上次的一起看房间「" + (saved.name || saved.roomId) + "」？",
          {title: "一起看连接已断开", okText: "重新连接", cancelText: "退出房间", danger: false});
        if (W.pending !== saved) return;
        if (!ok) {
          W.pending = null;
          rememberRoom(null);
          request("/api/watch/leave", {session: saved.session}, saved.base).catch(() => {});
          return;
        }
        saved.confirmed = true;
      }
      await connect(saved, true);
    } catch (error) {
      if (W.pending !== saved) return;
      if (["watch-session-ended", "watch-room-full"].includes(error.code) ||
          [400, 403, 404, 410].includes(error.status)) {
        W.pending = null;
        rememberRoom(null);
        setNotice(error.message);
        toast(error.message);
      } else {
        setNotice(error.message + "，正在重新连接…");
        saved.retryAttempts = (saved.retryAttempts || 0) + 1;
        W.resumeTimer = setTimeout(resumePendingRoom, playbackRetryDelay(saved.retryAttempts));
      }
    } finally {
      W.resuming = false;
    }
  }
  async function connect(selectedRoom = null, resuming = false) {
    if (W.room || W.connecting) return;
    const member = !!selectedRoom;
    W.connecting = true;
    const submit = $(member ? "watch-room-confirm-join" : "watch-room-confirm-create");
    const label = submit.textContent;
    const progress = member
      ? (selectedRoom?.persistent ? "正在进入持久房间…" : "正在连接房主…")
      : "正在创建房间…";
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 12000);
    submit.disabled = true;
    submit.textContent = progress;
    setNotice(progress);
    if (document.activeElement && document.activeElement.tagName === "INPUT") document.activeElement.blur();
    let session = "";
    let activeBase = selectedRoom?.base || "";
    const roomId = selectedRoom?.roomId || "";
    try {
      await nicknameReady;
      const passwordInput = $(member ? "watch-room-join-password" : "watch-room-create-password");
      const body = resuming ? {session: selectedRoom.session, persistent: selectedRoom.persistent} : {
        nickname: await saveNickname($("watch-room-nickname").value.trim(), controller.signal),
        password: passwordInput.value,
      };
      if (roomId) body.roomId = roomId;
      if (!member) {
        body.roomCode = $("watch-room-custom-code").value.trim();
        body.memberLimit = $("watch-room-member-limit").valueAsNumber;
        body.scope = $("watch-room-scope").value;
        if (body.scope === "server" || body.scope === "kook") {
          const pickedNode = $("watch-room-node")?.value || "auto";
          if (pickedNode) body.nodeId = pickedNode;
        }
        if (body.scope === "kook") {
          body.roomName = ($("watch-room-custom-name")?.value || "").trim();
          body.mediaMode = normalizeMediaMode($("watch-room-media-mode")?.value || "all");
        }
        if (media.lanAddresses) body.lanIps = media.lanAddresses();
      }
      const action = resuming ? "resume" : member ? "join" : "create";
      const out = await request("/api/watch/" + action, body, activeBase, controller.signal);
      session = out.sessionId;
      if (!session || !out.state) throw new Error("服务未返回有效房间，请刷新应用后重试");
      if (roomId && out.roomId !== roomId) throw new Error("房间已更换，请刷新列表并确认房间码");
      const isPersistent = !!out.persistent;
      if (isPersistent && out.relayUrl) activeBase = out.relayUrl;
      if (member && !isPersistent && out.state.hostOnline === false) throw new Error("房主已离线，请刷新房间列表");
      let key = out.mediaKey || "";
      if (member && !key) {
        setNotice(isPersistent ? "已进入房间，正在取得授权…" : "已连接房主，正在取得播放授权…");
        key = (await query("/api/watch/media-grant", {session}, activeBase, controller.signal)).mediaKey;
        if (!key) throw new Error("未返回播放授权，请重新加入");
      }
      const room = {
        role: isPersistent ? "kook" : (member ? "member" : "host"),
        persistent: isPersistent,
        isOwner: !!out.isOwner,
        hasCookie: !!out.hasCookie,
        session,
        base: activeBase,
        key,
        eventSeq: out.seq || 0,
        savedPlayer: media.save(),
        roomId: out.roomId,
        roomName: out.name || out.roomName || selectedRoom?.name || "",
        chat: Array.isArray(out.chat) ? out.chat.slice(-100) : (selectedRoom?.chat || []),
        resumeView: resuming && !!selectedRoom.resumeView,
        allowControl: out.state.allowMemberControl === true,
        controlEpoch: Number(out.state.controlEpoch || 0),
        mediaMode: normalizeMediaMode(out.state?.mediaMode || out.mediaMode || selectedRoom?.mediaMode || "all"),
        state: (member || isPersistent) ? null : out.state,
        qn: 127,
        songKey: "",
        members: out.members,
        onlineCount: out.onlineCount,
        memberCount: out.memberCount,
        memberLimit: out.memberLimit,
      };
      passwordInput.value = "";
      if (!member) {
        $("watch-room-custom-code").value = "";
        if ($("watch-room-custom-name")) $("watch-room-custom-name").value = "";
      }
      clearTimeout(W.resumeTimer);
      W.pending = null;
      start(room);
      if (out.cookieWarning) toast(out.cookieWarning);
      rememberRoom(room.base ? connectionInfo(room) : null);
      setLobbyView("lobby");
      if (member || isPersistent) applyState(room, out.state);
      else {
        if (window.BiliLive?.isActive?.()) window.BiliLive.closeRoom(true);
        media.clear(true);
        player.tick();
        if (!out.lanUrls?.length && !out.relayUrl) setNotice("未检测到局域网地址，可以改用服务器开房。");
      }
    } catch (error) {
      if (W.room && W.room.session === session) leave();
      else if (session && !resuming) request("/api/watch/leave", {session}, activeBase).catch(() => {});
      if (member && selectedRoom?.persistent && selectedRoom.savedAccess &&
          /密码/.test(error?.message || "")) {
        selectedRoom.savedAccess = false;
        const pwField = $("watch-room-join-password")?.closest(".watch-field");
        if (pwField) pwField.classList.remove("hidden");
      }
      if (controller.signal.aborted) {
        throw new Error(member ? "连接房间超时，请刷新列表并检查网络" : "创建房间超时，请检查网络后重试");
      }
      throw error;
    } finally {
      clearTimeout(timeout);
      W.connecting = false;
      submit.disabled = false;
      submit.textContent = label;
      renderDirectory();
    }
  }
  function leave(suspended = false) {
    const room = W.room;
    if (!room) return;
    const leftoverHold = room.holdRate;
    room.holdRate = null;
    if (room.rateSync) {
      room.rateSync.desired = null;
      room.rateSync.playDesired = false;
      room.rateSync.settling = null;
    }
    if (!suspended && leftoverHold && isMember() && canControl()) {
      request("/api/watch/command", {
        session: room.session,
        action: "set_rate",
        mediaRevision: Number(room.state?.mediaRevision || 0),
        value: clampRate(leftoverHold.prev || 1),
      }, room.base).catch(() => {});
    }
    W.room = null;
    W.roomView = "active";
    W.playerChat = false;
    $("watch-room-text").value = "";
    $("watch-room-new-name").value = "";
    closeEmotes();
    room.abort.abort();
    clearTimeout(room.pollTimer);
    clearInterval(room.timer);
    if (!suspended) {
      rememberRoom(null);
      request("/api/watch/leave", {session: room.session}, room.base).catch(() => {});
    }
    if (room.liveSong || liveSong(room.state?.song) || window.BiliLive?.isActive?.()) {
      window.BiliLive?.closeRoom?.(true);
    }
    if (room.role === "member" || room.persistent || media.restoreHost) media.restore(room.savedPlayer);
    try { window.pywebview?.api?.set_video_active?.(false); } catch (e) {}
    try { window.MHNative?.setWatchRoomActive?.(false, ""); } catch (e) {}
    setNotice("");
    render();
  }
  async function sendChat(sticker) {
    const room = W.room;
    const input = $("watch-room-text");
    const text = sticker?.text || input.value.trim();
    if (!room || !text || room.sendingChat) return;
    room.sendingChat = true;
    setNotice("");
    try {
      const payload = {session: room.session, text};
      if (room.persistent) {
        // KOOK 持久房间仅记录表情包资源 ID, 绝不上传图片 URL
        if (sticker?.id) payload.emoteId = sticker.id;
      } else if (sticker?.image) {
        payload.image = sticker.image;
      }
      await request("/api/watch/chat", payload, room.base, room.abort.signal);
      if (W.room !== room) return;
      if (sticker) closeEmotes();
      else if (input.value.trim() === text) input.value = "";
    } catch (error) { if (W.room === room) setNotice(error.message); }
    finally { room.sendingChat = false; }
  }
  function closeEmotes() {
    $("watch-room-emotes").classList.add("hidden");
    $("watch-room-emote-toggle").setAttribute("aria-expanded", "false");
  }
  function renderEmotes() {
    const tabs = $("watch-room-emote-tabs");
    const grid = $("watch-room-emote-grid");
    const packages = emotes.packages || [];
    tabs.replaceChildren(...packages.map((pack, index) => {
      const tab = document.createElement("button");
      tab.type = "button";
      tab.textContent = pack.name;
      tab.setAttribute("aria-pressed", String(index === emotes.selected));
      tab.onclick = () => {
        emotes.selected = index;
        renderEmotes();
        tabs.children[index]?.focus();
      };
      return tab;
    }));
    const buttons = (packages[emotes.selected]?.items || []).map((item) => {
      const button = document.createElement("button");
      button.type = "button";
      button.title = item.text;
      button.setAttribute("aria-label", "发送 " + item.text);
      const image = stickerImage(item, () => button.textContent = item.text);
      if (image) button.append(image);
      else button.textContent = item.text;
      button.onclick = () => sendChat(item);
      return button;
    });
    grid.replaceChildren(...buttons);
    grid.scrollTop = 0;
  }
  function resolveEmoteIds(ids) {
    const batch = ids.slice(0, 60);
    if (!batch.length) return;
    for (const id of batch) emotes.resolving.add(id);
    query("/api/bili/emotes/resolve", {ids: batch.join(",")}).then((out) => {
      const map = out?.emotes || {};
      let updated = false;
      for (const id of batch) {
        const item = map[id];
        if (item && item.image) {
          emotes.byId.set(id, item);
          updated = true;
        } else {
          emotes.missing.add(id);
        }
      }
      if (updated) renderChat();
    }).catch(() => {}).finally(() => {
      for (const id of batch) emotes.resolving.delete(id);
    });
  }
  function loadEmotes() {
    if (emotes.packages) return Promise.resolve();
    if (!emotes.pending) {
      emotes.pending = request("/api/bili/emotes").then((out) => {
        if (!Array.isArray(out.packages) || !out.packages.length) throw new Error("暂无可用表情");
        emotes.packages = out.packages;
        const all = out.packages.flatMap((pack) => pack.items);
        emotes.byText = new Map(all
          .filter((item) => /^\[[^\[\]]{1,78}\]$/.test(item.text)).map((item) => [item.text, item]));
        for (const item of all) {
          if (item.id && item.image) emotes.byId.set(item.id, item);
        }
        renderChat();
      }).catch((error) => {
        emotes.retryAt = Date.now() + 30000;
        throw error;
      }).finally(() => { emotes.pending = null; });
    }
    return emotes.pending;
  }
  async function toggleEmotes() {
    const picker = $("watch-room-emotes");
    if (!picker.classList.contains("hidden")) { closeEmotes(); return; }
    picker.classList.remove("hidden");
    $("watch-room-emote-toggle").setAttribute("aria-expanded", "true");
    const status = $("watch-room-emote-status");
    if (emotes.packages) {
      status.textContent = "";
      renderEmotes();
      return;
    }
    status.textContent = "正在读取哔哩哔哩表情包…";
    try {
      await loadEmotes();
      renderEmotes();
      status.textContent = "";
    } catch (error) { status.textContent = error.message + "，关闭面板后可重试"; }
  }
  function openRoomView(view, fromPlayer = false) {
    if (!W.room) return;
    W.roomView = view;
    W.playerChat = view === "chat" && fromPlayer;
    setNotice("");
    setPanel(true);
    renderLobby();
    if (view === "chat") {
      renderChat();
      const log = $("watch-room-chat");
      log.scrollTop = log.scrollHeight;
    }
  }
  function fitDesktopPanelToFullscreen() {
    const panel = $("watch-room-panel");
    if (!panel.classList.contains("modal")) return;
    const container = document.fullscreenElement || document.body;
    if (panel.parentElement !== container) container.appendChild(panel);
  }
  function setPanel(open) {
    const panel = $("watch-room-panel");
    if (open) fitDesktopPanelToFullscreen();
    if (!open && panel.contains(document.activeElement)) document.activeElement.blur();
    panel.classList.toggle("hidden", !open);
    if (!open && !W.room && !W.connecting) {
      $("watch-room-join-password").value = "";
      $("watch-room-create-password").value = "";
      setLobbyView("lobby");
    }
    else if (!open) {
      closeEmotes();
      W.roomView = "active";
      W.playerChat = false;
      renderLobby();
      window.MusicHubControls?.closeSelect();
    }
    if (media.panelChanged) media.panelChanged(open);
    clearInterval(directory.timer);
    if (open && W.view === "list") {
      refreshDirectory();
      directory.timer = setInterval(refreshDirectory, 10000);
    } else if (open && !W.room && W.view === "lobby") {
      refreshRelaysStatus(Date.now() - relayState.lastProbeAt > 15000);
    }
  }
  function backPanel() {
    if (W.connecting) return;
    if (W.room && W.playerChat) {
      setPanel(false);
      return;
    }
    if (W.room && W.roomView !== "active") {
      if (!$("watch-room-emotes").classList.contains("hidden")) { closeEmotes(); return; }
      openRoomView("active");
      return;
    }
    if (!W.room && W.view !== "lobby") {
      if (W.view === "join") $("watch-room-join-password").value = "";
      if (W.view === "create") $("watch-room-create-password").value = "";
      setLobbyView(W.view === "join" ? "list" : "lobby");
    } else setPanel(false);
  }
  function wakeMedia(room) {
    if (room.liveSong || liveSong(room.state?.song)) {
      window.BiliLive?.recoverConnection?.();
      return;
    }
    if (room.role === "host" ? !room.wantsPlay : !canAdvance(room.state)) return;
    const now = performance.now();
    for (const [element, retry] of room.retries) {
      if (retry.url !== element.src || now - retry.lastLoad < 1000) continue;
      if (element.error || element.networkState === 3 || (!ready(element) && now - retry.since > 2000)) {
        retry.immediate = true;
      }
    }
  }
  function wakeHost(event) {
    const room = W.room;
    if (!room) return resumePendingRoom();
    wakeMedia(room);
    if (event?.type === "online" || room.pollError || Date.now() - room.pollStartedAt >= 5000) {
      // 恢复前台时丢弃挂起的长轮询，立即读取最新快照。
      poll(room, 0);
    }
    if (room.role !== "host") return;
    room.heartbeatAt = room.retryAfter = 0;
    syncHost(room, performance.now());
  }
  /* ---------- 一起看首页: 服务器状态列表(延迟+颜色状态) & 应用/节点更新 ---------- */
  const SKIP_UPDATE_KEY = "mh_skip_update_ver";
  const relayState = {
    version: 0,
    nodes: [],
    probing: false,
    updatingRelays: false,
    lastProbeAt: 0,
  };
  const updState = {
    info: null,
    checking: false,
    pollTimer: null,
    modal: null,
    progress: null,
  };

  function fmtBytes(n) {
    const v = Number(n) || 0;
    if (v >= 1048576) return (v / 1048576).toFixed(1) + " MB";
    if (v >= 1024) return (v / 1024).toFixed(0) + " KB";
    return v + " B";
  }

  function parseNodeIdFromBase(base) {
    const s = String(base || "").trim();
    const m = s.match(/^relay:\/\/([A-Za-z0-9_-]{1,16})\/[A-Za-z0-9_-]{32}$/);
    return m ? m[1] : "default";
  }

  function formatNodeOptionText(n) {
    const parts = [];
    if (n.region) parts.push(n.region);
    if (n.ok === true && Number.isFinite(n.latencyMs)) parts.push(n.latencyMs + " ms");
    else if (n.ok === false) parts.push("不可用");
    return (n.name || n.id) + (parts.length ? ("（" + parts.join(" · ") + "）") : "");
  }

  function populateNodeSelects(activeNodeId) {
    const createSel = $("watch-room-node");
    if (createSel) {
      const prev = createSel.value || "auto";
      createSel.textContent = "";
      const autoOpt = document.createElement("option");
      autoOpt.value = "auto";
      autoOpt.textContent = "自动选择（延迟最低）";
      createSel.appendChild(autoOpt);
      for (const n of relayState.nodes) {
        const opt = document.createElement("option");
        opt.value = n.id;
        opt.textContent = formatNodeOptionText(n);
        createSel.appendChild(opt);
      }
      if ([...createSel.options].some((o) => o.value === prev)) createSel.value = prev;
      else createSel.value = "auto";
    }
    const activeSel = $("watch-room-active-node");
    if (activeSel) {
      const curBase = W.room?.base || "";
      const curId = activeNodeId || (curBase ? parseNodeIdFromBase(curBase) : "");
      const prev = activeSel.value;
      const baseChanged = activeSel.dataset.boundBase !== curBase;
      activeSel.textContent = "";
      for (const n of relayState.nodes) {
        const opt = document.createElement("option");
        opt.value = n.id;
        opt.textContent = formatNodeOptionText(n);
        activeSel.appendChild(opt);
      }
      if (!baseChanged && prev && [...activeSel.options].some((o) => o.value === prev)) {
        activeSel.value = prev;
      } else if (curId && [...activeSel.options].some((o) => o.value === curId)) {
        activeSel.value = curId;
        activeSel.dataset.boundBase = curBase;
      }
    }
    window.MusicHubControls?.refreshSelects?.();
  }

  async function followRoomMigration(room, payload) {
    const newBase = String(payload?.newBase || "").trim();
    if (!newBase || W.room !== room || room.migrating) return;
    room.migrating = true;
    const nodeName = payload?.newNodeName || payload?.newNodeId || "新节点";
    setNotice("房主已切换服务器，正在自动迁移至 " + nodeName + "…");
    try {
      const nick = ($("watch-room-nickname")?.value || "").trim() || room.nickname || "观众";
      const out = await request("/api/watch/join", {
        nickname: nick,
        roomId: room.roomId,
        password: "",
      }, newBase, room.abort.signal);
      if (W.room !== room) return;
      if (!out?.sessionId || !out?.state) throw new Error("迁移后会话无效");
      room.base = newBase;
      room.session = out.sessionId;
      room.key = out.mediaKey || room.key;
      room.eventSeq = out.seq || 0;
      room.hasCookie = !!out.hasCookie;
      if (out.name) room.roomName = out.name;
      rememberRoom(connectionInfo(room));
      setNotice("");
      toast("房间已切换至 " + nodeName);
      render();
      applyState(room, out.state);
      poll(room, 0);
    } catch (e) {
      if (W.room === room) {
        setNotice("自动迁移失败：" + (e.message || e) + "，请重新从房间列表进入");
      }
    } finally {
      room.migrating = false;
    }
  }

  async function switchActiveKookNode() {
    const room = W.room;
    const sel = $("watch-room-active-node");
    const btn = $("watch-room-switch-node-btn");
    if (!room || !room.persistent || !room.isOwner || !sel || room.switchingNode) return;
    const targetNodeId = sel.value;
    if (!targetNodeId) return;
    const currentNodeId = parseNodeIdFromBase(room.base);
    if (targetNodeId === currentNodeId) {
      toast("当前已在该节点");
      return;
    }
    room.switchingNode = true;
    if (btn) {
      btn.disabled = true;
      btn.textContent = "切换中…";
    }
    setNotice("正在迁移持久房间至新节点…");
    try {
      const nick = ($("watch-room-nickname")?.value || "").trim() || room.roomName || "";
      const out = await request("/api/watch/kook/switch-node", {
        base: room.base,
        session: room.session,
        roomId: room.roomId,
        targetNodeId,
        nickname: nick,
      }, "", room.abort.signal);
      if (W.room !== room) return;
      if (!out?.ok) throw new Error(out?.error || "切换节点失败");
      if (!out.unchanged && out.relayUrl && out.sessionId) {
        room.base = out.relayUrl;
        room.session = out.sessionId;
        room.key = out.mediaKey || room.key;
        room.eventSeq = out.seq || 0;
        room.hasCookie = !!out.hasCookie;
        if (Array.isArray(out.chat)) room.chat = out.chat.slice(-100);
        rememberRoom(connectionInfo(room));
        poll(room, 0);
      }
      setNotice("");
      toast("已切换至 " + (out.nodeName || targetNodeId));
      render();
    } catch (e) {
      if (W.room === room) setNotice("切换节点失败：" + (e.message || e));
    } finally {
      room.switchingNode = false;
      if (btn) {
        btn.disabled = false;
        btn.textContent = "切换节点";
      }
    }
  }

  // 节点按地区拼音字母排序: 一级大区(名称前缀, 如 亚太/北美/中国大陆) → 二级国家/地区 + 三级城市(region 字段, 如 中国香港/日本东京) → 名称
  const relayCollator = (() => {
    try { return new Intl.Collator("zh-Hans-CN-u-co-pinyin", { numeric: true, sensitivity: "base" }); }
    catch (_) { return { compare: (a, b) => String(a).localeCompare(String(b), "zh-CN") }; }
  })();

  // 特殊权重: 中国大陆永远最上 → 澳门 → 台湾 → 香港 → 其余节点按 大区/地区/名称 拼音排序
  const RELAY_ZONE_PIN = ["中国大陆"];
  const RELAY_SPECIAL_PIN = ["澳门", "台湾", "香港"];

  function relaySortKeys(n) {
    const name = String(n?.name || n?.id || "");
    const region = String(n?.region || "");
    const idx = name.indexOf("-");
    const zone = idx > 0 ? name.slice(0, idx).trim() : name;
    let rank = RELAY_ZONE_PIN.length + RELAY_SPECIAL_PIN.length;
    const zoneHit = RELAY_ZONE_PIN.indexOf(zone);
    if (zoneHit >= 0) {
      rank = zoneHit;
    } else {
      const text = region + " " + name;
      const hit = RELAY_SPECIAL_PIN.findIndex((k) => text.includes(k));
      if (hit >= 0) rank = RELAY_ZONE_PIN.length + hit;
    }
    return [rank, zone, region, name];
  }

  function sortRelayNodes(nodes) {
    if (!Array.isArray(nodes)) return [];
    return nodes
      .map((n, i) => ({ n, i, k: relaySortKeys(n) }))
      .sort((a, b) => {
        for (let j = 0; j < a.k.length; j++) {
          const x = a.k[j], y = b.k[j];
          const c = (typeof x === "number" && typeof y === "number") ? x - y : relayCollator.compare(x, y);
          if (c) return c;
        }
        return a.i - b.i;
      })
      .map((x) => x.n);
  }

  function renderRelaysList() {
    const list = $("watch-relay-list");
    const verEl = $("watch-relay-ver");
    if (verEl) verEl.textContent = relayState.version ? ("v" + relayState.version) : "";
    relayState.nodes = sortRelayNodes(relayState.nodes);
    populateNodeSelects();
    if (!list) return;
    list.textContent = "";
    if (!relayState.nodes.length) {
      const empty = document.createElement("div");
      empty.className = "watch-relay-row";
      empty.textContent = relayState.probing ? "正在检测服务器延迟…" : "暂无可用服务器节点";
      list.appendChild(empty);
      return;
    }
    const frag = document.createDocumentFragment();
    for (const n of relayState.nodes) {
      const row = document.createElement("div");
      row.className = "watch-relay-row";
      const left = document.createElement("span");
      left.className = "watch-relay-left";
      const dot = document.createElement("span");
      const st = relayState.probing && n.ok == null ? "unknown" : (n.status || "unknown");
      dot.className = "watch-relay-dot " + st;
      dot.setAttribute("aria-hidden", "true");
      const name = document.createElement("span");
      name.className = "watch-relay-name";
      name.textContent = n.name || n.id || "节点";
      left.append(dot, name);
      if (n.region) {
        const reg = document.createElement("span");
        reg.className = "watch-relay-region";
        reg.textContent = n.region;
        left.appendChild(reg);
      }
      const ping = document.createElement("span");
      ping.className = "watch-relay-ping " + st;
      if (relayState.probing && n.ok == null) ping.textContent = "测速中…";
      else if (n.ok === true && Number.isFinite(n.latencyMs)) ping.textContent = n.latencyMs + " ms";
      else if (n.ok === false) ping.textContent = "不可用";
      else ping.textContent = "待测速";
      row.append(left, ping);
      frag.appendChild(row);
    }
    list.appendChild(frag);
  }

  async function refreshRelaysStatus(probe = true, reload = false) {
    if (relayState.probing) return;
    const btn = $("watch-relay-refresh");
    relayState.probing = !!probe;
    const startedAt = probe ? Date.now() : 0;
    if (btn) {
      if (probe) setRefreshBtnSpin(btn, true);
      else btn.disabled = true;
    }
    if (!relayState.nodes.length) {
      try {
        const fast = await request("/api/watch/relays/status");
        if (fast?.ok) {
          relayState.version = Number(fast.version) || 0;
          relayState.nodes = Array.isArray(fast.nodes) ? fast.nodes : [];
        }
      } catch (e) {}
    }
    renderRelaysList();
    if (!probe) {
      setRefreshBtnSpin(btn, false, 0);
      return;
    }
    try {
      const q = "/api/watch/relays/status?probe=1" + (reload ? "&reload=1" : "");
      const out = await request(q);
      if (out?.ok) {
        relayState.version = Number(out.version) || relayState.version;
        relayState.nodes = Array.isArray(out.nodes) ? out.nodes : [];
        relayState.lastProbeAt = Date.now();
      }
    } catch (e) {
      // 保留上次结果
    } finally {
      relayState.probing = false;
      setRefreshBtnSpin(btn, false, startedAt);
      renderRelaysList();
    }
  }

  async function updateRelaysOnly(triggerBtn) {
    if (relayState.updatingRelays) return;
    relayState.updatingRelays = true;
    if (triggerBtn) triggerBtn.disabled = true;
    const origText = triggerBtn ? triggerBtn.textContent : "";
    if (triggerBtn) triggerBtn.textContent = "更新中…";
    try {
      const out = await request("/api/update/relays", {});
      if (out?.relays?.ok) {
        relayState.version = Number(out.relays.version) || relayState.version;
        relayState.nodes = Array.isArray(out.relays.nodes) ? out.relays.nodes : relayState.nodes;
        relayState.lastProbeAt = Date.now();
        renderRelaysList();
      }
      toast(out?.message || (out?.updated ? "节点配置已更新" : "节点配置已是最新"));
    } catch (e) {
      toast("更新节点失败：" + (e.message || e));
    } finally {
      relayState.updatingRelays = false;
      if (triggerBtn) {
        triggerBtn.disabled = false;
        triggerBtn.textContent = origText || "更新";
      }
    }
  }

  function renderUpdateBadge(info) {
    const btn = $("watch-app-update");
    const banner = $("watch-update-banner");
    const hasNew = !!(info && info.ok && info.hasUpdate);
    const skipped = localStorage.getItem(SKIP_UPDATE_KEY) || "";
    const showHint = hasNew && info.latestVersion && info.latestVersion !== skipped;
    if (btn) btn.classList.toggle("has-badge", showHint);
    if (banner) {
      if (showHint) {
        banner.textContent = "";
        const txt = document.createElement("span");
        txt.innerHTML = "发现新版本 <b>v" + escHtml(info.latestVersion) + "</b>";
        const go = document.createElement("span");
        go.textContent = "点击查看 ›";
        banner.append(txt, go);
        banner.classList.remove("hidden");
      } else {
        banner.classList.add("hidden");
      }
    }
  }

  function escHtml(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }

  function ensureUpdateModal() {
    if (updState.modal) return updState.modal;
    const modal = document.createElement("div");
    modal.id = "mh-update-modal";
    modal.className = "hidden";
    modal.setAttribute("role", "dialog");
    modal.setAttribute("aria-modal", "true");
    modal.innerHTML =
      '<div class="mh-upd-box">' +
        '<div class="mh-upd-head">' +
          '<h4 id="mh-upd-title">检查更新</h4>' +
          '<button type="button" class="mh-upd-close" id="mh-upd-x" aria-label="关闭">✕</button>' +
        '</div>' +
        '<div class="mh-upd-meta" id="mh-upd-meta"></div>' +
        '<div class="mh-upd-notes hidden" id="mh-upd-notes"></div>' +
        '<div class="mh-upd-prog hidden" id="mh-upd-prog">' +
          '<div class="mh-upd-bar"><div class="mh-upd-bar-fill" id="mh-upd-bar-fill"></div></div>' +
          '<div class="mh-upd-prog-text"><span id="mh-upd-prog-label">准备下载…</span><span id="mh-upd-prog-pct">0%</span></div>' +
        '</div>' +
        '<div class="mh-upd-status" id="mh-upd-status"></div>' +
        '<div class="mh-upd-actions">' +
          '<button type="button" class="mh-upd-btn" id="mh-upd-skip">暂不更新</button>' +
          '<button type="button" class="mh-upd-btn primary hidden" id="mh-upd-go">立即更新</button>' +
        '</div>' +
      '</div>';
    document.body.appendChild(modal);
    updState.modal = modal;

    const closeModal = (rememberSkip) => {
      if (rememberSkip && updState.info?.hasUpdate && updState.info?.latestVersion) {
        try { localStorage.setItem(SKIP_UPDATE_KEY, updState.info.latestVersion); } catch (e) {}
        renderUpdateBadge(updState.info);
      }
      clearInterval(updState.pollTimer);
      updState.pollTimer = null;
      modal.classList.add("hidden");
    };
    modal.addEventListener("click", (e) => {
      if (e.target === modal) closeModal(false);
    });
    modal.querySelector("#mh-upd-x").addEventListener("click", () => closeModal(false));
    modal.querySelector("#mh-upd-skip").addEventListener("click", () => closeModal(true));
    modal.querySelector("#mh-upd-go").addEventListener("click", () => handleUpdatePrimaryAction());
    return modal;
  }

  function renderUpdateModal() {
    const modal = ensureUpdateModal();
    const titleEl = modal.querySelector("#mh-upd-title");
    const metaEl = modal.querySelector("#mh-upd-meta");
    const notesEl = modal.querySelector("#mh-upd-notes");
    const progWrap = modal.querySelector("#mh-upd-prog");
    const fillEl = modal.querySelector("#mh-upd-bar-fill");
    const labelEl = modal.querySelector("#mh-upd-prog-label");
    const pctEl = modal.querySelector("#mh-upd-prog-pct");
    const statusEl = modal.querySelector("#mh-upd-status");
    const goBtn = modal.querySelector("#mh-upd-go");
    const skipBtn = modal.querySelector("#mh-upd-skip");
    const info = updState.info;
    const prog = updState.progress;

    if (updState.checking) {
      titleEl.textContent = "正在检查更新…";
      metaEl.textContent = "正在连接 GitHub Releases 获取最新版本信息";
      notesEl.classList.add("hidden");
      progWrap.classList.add("hidden");
      statusEl.textContent = "";
      goBtn.classList.add("hidden");
      skipBtn.textContent = "关闭";
      return;
    }
    if (!info || !info.ok) {
      titleEl.textContent = "检查更新失败";
      metaEl.textContent = info?.currentVersion ? ("当前版本 v" + info.currentVersion) : "";
      notesEl.classList.add("hidden");
      progWrap.classList.add("hidden");
      statusEl.textContent = (info && info.error) || "无法连接更新源，请检查网络或代理设置";
      goBtn.classList.remove("hidden");
      goBtn.disabled = false;
      goBtn.textContent = "重试检查";
      skipBtn.textContent = "关闭";
      return;
    }

    if (info.hasUpdate) {
      titleEl.textContent = "发现新版本";
      metaEl.innerHTML =
        '<span>当前 v' + escHtml(info.currentVersion) + '</span>' +
        '<span>→</span>' +
        '<span class="mh-upd-ver-pill">v' + escHtml(info.latestVersion) + '</span>' +
        (info.assetSize ? ('<span>' + fmtBytes(info.assetSize) + '</span>') : '') +
        (info.source ? ('<span>· ' + escHtml(info.source) + '</span>') : '');
      if (info.notes) {
        notesEl.textContent = info.notes;
        notesEl.classList.remove("hidden");
      } else {
        notesEl.classList.add("hidden");
      }
      skipBtn.textContent = "暂不更新";
    } else {
      titleEl.textContent = "已是最新版本";
      metaEl.innerHTML = '<span class="mh-upd-ver-pill">v' + escHtml(info.currentVersion) + '</span>';
      notesEl.classList.add("hidden");
      statusEl.textContent = info.message || "当前已是最新正式版本，无需更新。";
      goBtn.classList.add("hidden");
      progWrap.classList.add("hidden");
      skipBtn.textContent = "关闭";
      return;
    }

    const st = prog && prog.version === info.latestVersion ? prog.state : "idle";
    if (st === "downloading" || st === "verifying") {
      progWrap.classList.remove("hidden");
      const pct = Math.max(0, Math.min(100, Number(prog.percent) || 0));
      fillEl.style.width = pct + "%";
      pctEl.textContent = pct + "%";
      const speedText = prog.speed > 0 ? (" · " + fmtBytes(prog.speed) + "/s") : "";
      const mirrorText = prog.mirror ? (" · " + prog.mirror) : "";
      labelEl.textContent = st === "verifying"
        ? "正在校验 SHA-256 完整性…"
        : ("正在下载 " + fmtBytes(prog.downloaded) + (prog.total ? (" / " + fmtBytes(prog.total)) : "") + speedText + mirrorText);
      statusEl.textContent = "";
      goBtn.classList.remove("hidden");
      goBtn.disabled = true;
      goBtn.textContent = st === "verifying" ? "校验中…" : "下载中…";
    } else if (st === "ready" && prog.filePath) {
      progWrap.classList.remove("hidden");
      fillEl.style.width = "100%";
      pctEl.textContent = "100%";
      labelEl.textContent = "下载完成（SHA-256 校验通过）";
      statusEl.textContent = statusEl.textContent || "安装包已准备就绪，点击下方「立即安装」。";
      goBtn.classList.remove("hidden");
      goBtn.disabled = false;
      goBtn.textContent = "立即安装";
    } else if (st === "error") {
      progWrap.classList.add("hidden");
      statusEl.textContent = prog.error || "下载更新失败，请重试";
      goBtn.classList.remove("hidden");
      goBtn.disabled = false;
      goBtn.textContent = "重新下载";
    } else {
      progWrap.classList.add("hidden");
      statusEl.textContent = info.assetUrl ? "" : "当前平台暂未上传安装包，可点下方按钮打开 Releases 页面查看。";
      goBtn.classList.remove("hidden");
      goBtn.disabled = false;
      goBtn.textContent = info.assetUrl ? "立即更新" : "前往发布页";
    }
  }

  async function pollDownloadProgress() {
    try {
      const prog = await request("/api/update/progress");
      updState.progress = prog;
      renderUpdateModal();
      if (!prog || (prog.state !== "downloading" && prog.state !== "verifying")) {
        clearInterval(updState.pollTimer);
        updState.pollTimer = null;
      }
    } catch (e) {
      clearInterval(updState.pollTimer);
      updState.pollTimer = null;
    }
  }

  async function handleUpdatePrimaryAction() {
    const info = updState.info;
    if (!info || !info.ok) {
      openUpdateModal(true);
      return;
    }
    const prog = updState.progress;
    if (prog && prog.state === "ready" && prog.version === info.latestVersion && prog.filePath) {
      const statusEl = updState.modal?.querySelector("#mh-upd-status");
      const goBtn = updState.modal?.querySelector("#mh-upd-go");
      if (goBtn) goBtn.disabled = true;
      try {
        const res = await request("/api/update/install", {filePath: prog.filePath});
        if (res?.nativeInstall && window.MHNative?.installApk) {
          const r = window.MHNative.installApk(res.filePath);
          if (r === "need_permission") {
            if (statusEl) statusEl.textContent = "请先在系统设置中允许安装未知来源应用，授权返回后再点一次「立即安装」。";
            if (goBtn) goBtn.disabled = false;
          } else if (r === "ok") {
            if (statusEl) statusEl.textContent = "已唤起系统安装器，请按提示完成更新。";
            if (goBtn) goBtn.disabled = false;
          } else {
            if (statusEl) statusEl.textContent = "无法启动安装器：" + r;
            if (goBtn) goBtn.disabled = false;
          }
        } else {
          if (statusEl) statusEl.textContent = res?.message || "已启动更新安装程序，程序即将自动退出…";
        }
      } catch (e) {
        if (statusEl) statusEl.textContent = "安装失败：" + (e.message || e);
        if (goBtn) goBtn.disabled = false;
      }
      return;
    }
    if (!info.assetUrl) {
      if (info.htmlUrl) {
        if (window.pywebview?.api?.open_external) window.pywebview.api.open_external(info.htmlUrl);
        else window.open(info.htmlUrl, "_blank");
      }
      return;
    }
    try {
      const out = await request("/api/update/download", {
        assetUrl: info.assetUrl,
        assetName: info.assetName,
        version: info.latestVersion,
        sha256: info.sha256 || "",
      });
      updState.progress = out.progress || null;
      renderUpdateModal();
      clearInterval(updState.pollTimer);
      updState.pollTimer = setInterval(pollDownloadProgress, 400);
    } catch (e) {
      const statusEl = updState.modal?.querySelector("#mh-upd-status");
      if (statusEl) statusEl.textContent = "开始下载失败：" + (e.message || e);
    }
  }

  async function openUpdateModal(forceCheck = true) {
    const modal = ensureUpdateModal();
    modal.classList.remove("hidden");
    const statusEl = modal.querySelector("#mh-upd-status");
    if (statusEl) statusEl.textContent = "";
    updState.checking = true;
    renderUpdateModal();
    try {
      const [info, prog] = await Promise.all([
        request("/api/update/check" + (forceCheck ? "?force=1" : "")),
        request("/api/update/progress").catch(() => null),
      ]);
      updState.info = info;
      updState.progress = prog;
      renderUpdateBadge(info);
      if (prog && (prog.state === "downloading" || prog.state === "verifying")) {
        clearInterval(updState.pollTimer);
        updState.pollTimer = setInterval(pollDownloadProgress, 400);
      }
    } catch (e) {
      updState.info = {ok: false, error: e.message || "检查更新失败"};
    } finally {
      updState.checking = false;
      renderUpdateModal();
    }
  }

  function bindRelayAndUpdateUI() {
    $("watch-relay-refresh")?.addEventListener("click", () => refreshRelaysStatus(true, true));
    $("watch-relay-update")?.addEventListener("click", (e) => updateRelaysOnly(e.currentTarget));
    $("watch-room-switch-node-btn")?.addEventListener("click", () => switchActiveKookNode());
    $("watch-app-update")?.addEventListener("click", () => openUpdateModal(true));
    $("watch-update-banner")?.addEventListener("click", () => openUpdateModal(false));
    // 启动后静默检查一次新版本(不强制打扰, 仅在首个一起看界面展示温和红点/横幅)
    setTimeout(() => {
      request("/api/update/check").then((info) => {
        if (info?.ok) {
          updState.info = info;
          renderUpdateBadge(info);
        }
      }).catch(() => {});
    }, 4000);
  }

  function bind() {
    bindRelayAndUpdateUI();
    nicknameReady = loadNickname().catch(() => {});
    nicknameReady.then(() => request("/api/watch/last-room")).then(({room}) => {
      if (!room?.session || !room.base || !room.roomId || W.room || W.connecting || W.pending) return;
      W.pending = room;
      resumePendingRoom();
    }).catch(() => {});
    window.addEventListener("pageshow", wakeHost);
    window.addEventListener("online", wakeHost);
    document.addEventListener("fullscreenchange", fitDesktopPanelToFullscreen);
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) return;
      wakeHost();
      if (W.room) {
        player.tick();
        updateStatus(W.room);
      } else if (W.view === "list" && !$("watch-room-panel").classList.contains("hidden")) {
        refreshDirectory();
      }
    });
    $("btn-watch").addEventListener("click", () => {
      if (W.room) openRoomView("active");
      else setPanel(true);
    });
    for (const id of ["watch-room-open", "watch-room-open-dy", "watch-room-open-karaoke"]) {
      const button = $(id);
      if (button) button.onclick = () => openRoomView("chat", true);
    }
    $("watch-room-panel").onclick = (event) => {
      event.stopPropagation();
      if (event.target === event.currentTarget) setPanel(false);
    };
    $("watch-room-close").onclick = () => {
      if (W.room && W.roomView === "chat") setPanel(false);
      else backPanel();
    };
    $("watch-room-create").onclick = () => setLobbyView("create");
    $("watch-room-list").onclick = () => setLobbyView("list");
    $("watch-room-create-menu").onsubmit = (event) => {
      event.preventDefault();
      connect().catch((error) => setNotice(error.message));
    };
    $("watch-room-join-menu").onsubmit = (event) => {
      event.preventDefault();
      if (W.selectedRoom) connect(W.selectedRoom).catch((error) => setNotice(error.message));
    };
    $("watch-room-room-query").oninput = renderDirectory;
    $("watch-room-refresh").onclick = refreshDirectory;
    $("watch-room-directory").onclick = (event) => {
      const button = event.target.closest("[data-room-index]");
      const room = button && directory.visible[Number(button.dataset.roomIndex)];
      if (!room || W.connecting) return;
      W.selectedRoom = room;
      setRoomLabelContent($("watch-room-join-detail"), room);
      const pwInput = $("watch-room-join-password");
      const pwField = pwInput?.closest(".watch-field");
      const passwordless = !!(room.persistent && (room.savedAccess || !room.hasPassword));
      if (pwField) pwField.classList.toggle("hidden", passwordless);
      if (pwInput) {
        pwInput.value = "";
        pwInput.placeholder = room.hasPassword ? "请输入房间密码" : "公开房间可留空";
      }
      setLobbyView("join");
      if (room.persistent && room.savedAccess && room.hasPassword) {
        setNotice("已加入过该持久房间，可免密码直接进入");
      }
    };
    $("watch-room-leave").onclick = () => leave();
    $("watch-room-restrict").onchange = (event) => savePermissions(!event.target.checked);
    $("watch-room-active-media-mode")?.addEventListener("change", (event) => {
      const room = W.room;
      if (!room || !room.persistent) return;
      savePermissions(room.allowControl, event.target.value);
    });
    $("watch-room-scope")?.addEventListener("change", updateCreateScopeUI);
    $("watch-room-sync-cookie")?.addEventListener("click", async () => {
      const room = W.room;
      if (!room || !room.persistent || room.syncingCookie) return;
      room.syncingCookie = true;
      render();
      setNotice("正在加密同步本机账号 Cookie 至房间…");
      try {
        const out = await request("/api/watch/kook/cookie-sync", {
          base: room.base, session: room.session, roomId: room.roomId,
        }, "", room.abort.signal);
        if (W.room !== room) return;
        room.hasCookie = !!out.hasCookie;
        const names = {bilibili: "哔哩哔哩", netease: "网易云", qq: "QQ音乐", douyin: "抖音", douyu: "斗鱼"};
        const platforms = (out.platforms || []).map((key) => names[key] || key).join("、");
        setNotice(out.cookieWarning || "");
        toast(out.cookieWarning || (platforms ? "已同步房间账号（" + platforms + "）" : "服务器未保存任何平台账号"));
      } catch (error) {
        if (W.room === room) setNotice(error.message);
      } finally {
        if (W.room === room) {
          room.syncingCookie = false;
          render();
        }
      }
    });
    $("watch-room-rename-room")?.addEventListener("submit", async (event) => {
      event.preventDefault();
      const room = W.room;
      const input = $("watch-room-name-input");
      const button = event.currentTarget.querySelector("button");
      const name = (input?.value || "").trim();
      if (!room || !room.persistent || !room.isOwner || !name || button?.disabled) return;
      if (button) button.disabled = true;
      setNotice("");
      try {
        const out = await request("/api/watch/command", {
          session: room.session, action: "rename_room", name,
        }, room.base, room.abort.signal);
        if (W.room !== room) return;
        room.roomName = out.roomName || name;
        render();
        toast("服务器名称已修改");
      } catch (error) {
        if (W.room === room) setNotice(error.message);
      } finally {
        if (button) button.disabled = false;
      }
    });
    $("watch-room-dissolve")?.addEventListener("click", async () => {
      const room = W.room;
      if (!room || !room.persistent || !room.isOwner) return;
      const ok = await window.MusicHubControls.confirm(
        "确定解散该持久房间？房间状态、加密 Cookie 与聊天记录将被永久清除。",
        {title: "解散持久房间", okText: "解散"},
      );
      if (!ok) return;
      try {
        await request("/api/watch/delete", {session: room.session, roomId: room.roomId}, room.base);
        toast("持久房间已解散");
        leave();
      } catch (error) {
        if (W.room === room) setNotice(error.message);
      }
    });
    $("watch-room-copy").onclick = async () => {
      const input = $("watch-room-share-code");
      const bridge = window.pywebview?.api;
      if (bridge?.copy_text) {
        try {
          if ((await bridge.copy_text(input.value))?.ok) { toast("房间码已复制"); return; }
        } catch (error) {}
      }
      if (navigator.clipboard?.writeText) {
        try {
          await navigator.clipboard.writeText(input.value);
          toast("房间码已复制");
          return;
        } catch (error) {}
      }
      input.focus();
      input.select();
      try {
        if (!document.execCommand("copy")) throw new Error();
        toast("房间码已复制");
      }
      catch (error) { toast("请手动复制选中的房间码"); }
    };
    $("watch-room-show-members").onclick = () => openRoomView("members");
    $("watch-room-show-chat").onclick = () => openRoomView("chat");
    $("watch-room-chat-details").onclick = () => {
      closeEmotes();
      openRoomView("active");
    };
    $("watch-room-rename").onsubmit = async (event) => {
      event.preventDefault();
      const input = $("watch-room-new-name");
      const nickname = input.value.trim();
      const button = event.currentTarget.querySelector("button");
      if (!nickname || button.disabled) return;
      button.disabled = true;
      try {
        if (await membershipCommand({action: "rename", nickname})) {
          await saveNickname(nickname);
          if (input.value.trim() === nickname) input.value = "";
        }
      } catch (error) { setNotice("房内昵称已修改，但未能保存到本地：" + error.message); }
      finally { button.disabled = false; }
    };
    $("watch-room-chat-form").onsubmit = (event) => {
      event.preventDefault();
      sendChat();
    };
    $("watch-room-emote-toggle").onclick = toggleEmotes;
    function updateHost(event) {
      const room = W.room;
      if (!room || room.role !== "host" || !room.sharing || room.liveSong) return;
      if (event.type === "play" && audio.paused) return;
      // 播放意图由 intent 和选片操作设置。网络错误、内部重载引发的异步 pause 不得暂停全房。
      if (event.type === "pause" && (room.holdingAudio || room.buffering || audio.error || audio.readyState < 3 ||
          room.retries.get(audio)?.resumeAt != null || (media.audioOnly && media.audioOnly()))) return;
      if (event.type === "ended") {
        if (media.queue().filter(shareableSong).length > 1 && media.step) {
          room.wantsPlay = true;
          room.dirty = true;
          media.step(1);
          return;
        }
      }
      if (event.type === "play" || event.type === "pause" || event.type === "ended") {
        const playing = !audio.paused && !audio.ended;
        if (playing === room.wantsPlay) return;
        room.wantsPlay = playing;
      }
      if (event.type === "seeking") {
        const recovery = room.recoverySeek;
        room.recoverySeek = null;
        if (recovery != null && Math.abs(audio.currentTime - recovery) < 0.2) return;
        room.explicitSeek = true;
        syncHostSeek(room, audio.currentTime, performance.now());
      }
      room.dirty = true;
    }
    ["play", "pause", "ended", "seeking", "ratechange", "loadedmetadata"].forEach(
      (type) => audio.addEventListener(type, updateHost));
    audio.addEventListener("ended", () => {
      const room = W.room;
      if (!room || !room.persistent || !canControl() || liveSong(room.state?.song)) return;
      if ((room.state?.queue?.length || 0) > 1 && room.state?.song) {
        submitCommand("next", {expectedRevision: Number(room.state.mediaRevision || 0)});
      }
    });
    audio.addEventListener("loadedmetadata", () => {
      const room = W.room;
      if (!room || !room.persistent || !canControl() || !room.state?.song || liveSong(room.state.song)) return;
      if (Number.isFinite(audio.duration) && audio.duration > 0 &&
          Math.abs((room.state.duration || 0) - audio.duration) > 1.0) {
        submitCommand("sync_duration", {value: audio.duration});
      }
    });
  }

  async function flushMemberRateSync(room) {
    const sync = room.rateSync;
    if (!sync || sync.running) return;
    sync.running = true;
    try {
      while (W.room === room && (sync.desired != null || sync.playDesired)) {
        if (sync.playDesired) {
          sync.playDesired = false;
          if (room.state?.song && !room.state.isPlaying) {
            sync.holdPlayUntil = performance.now() + 2500;
            await submitCommand("play");
            continue;
          }
        }
        if (sync.desired == null) break;
        const targetRate = clampRate(sync.desired);
        sync.desired = null;
        if (sync.lastSent === targetRate && (!room.state || room.state.playbackRate === targetRate)) continue;
        sync.lastSent = targetRate;
        if (!room.holdRate) {
          sync.settling = { rate: targetRate, until: performance.now() + 1800 };
        }
        await submitCommand("set_rate", { value: targetRate });
        if (W.room === room && sync.desired == null && !room.holdRate && sync.lastSent === targetRate &&
            room.state?.playbackRate === targetRate) {
          sync.lastSent = null;
        }
      }
    } finally {
      sync.running = false;
      if (W.room === room && (sync.desired != null || sync.playDesired)) flushMemberRateSync(room);
    }
  }

  window.WatchRoom = {
    get active() { return !!W.room; },
    get applying() { return W.applying; },
    isMember,
    canControl,
    holdSpeed(active, fallbackPrev = 1) {
      const room = W.room;
      if (!room) return false;
      if (active) {
        if (liveSong(room.liveSong || room.state?.song)) return false;
        if (isMember() && !canControl()) {
          toast("房主已限制成员操作");
          return false;
        }
        const video = currentVideo();
        if (!room.holdRate) {
          const sync = room.rateSync;
          const candidate = isMember()
            ? (sync?.desired ?? room.state?.playbackRate ?? fallbackPrev ?? audio.playbackRate ?? 1)
            : (fallbackPrev || audio.playbackRate || 1);
          const safePrev = (candidate === 3 && fallbackPrev && fallbackPrev !== 3) ? fallbackPrev : candidate;
          room.holdRate = { rate: 3, prev: clampRate(Number(safePrev) || 1) };
        }
        setPlaybackRateSafe(audio, 3);
        if (video) setPlaybackRateSafe(video, 3);
        if (isMember()) {
          const sync = room.rateSync;
          sync.settling = null;
          sync.playDesired = !!(room.state?.song && !room.state.isPlaying);
          sync.desired = 3;
          if (sync.playDesired || canAdvance(room.state)) {
            sync.holdPlayUntil = performance.now() + 2500;
            room.blocked.clear();
            if (audio.paused) {
              play(room, audio);
              if (video) play(room, video);
            }
          }
          flushMemberRateSync(room);
        } else if (room.sharing) {
          if (!room.wantsPlay && shareableSong(media.song())) {
            room.wantsPlay = true;
            room.blocked.clear();
          }
          if (audio.paused) {
            play(room, audio);
            if (video) play(room, video);
          }
          room.dirty = true;
          wakeHost();
        } else if (audio.paused) {
          audio.play().catch(() => {});
          if (video && video.src) video.play().catch(() => {});
        }
        return true;
      }
      if (!room.holdRate) return false;
      const prev = clampRate(room.holdRate.prev || 1);
      room.holdRate = null;
      const video = currentVideo();
      setPlaybackRateSafe(audio, prev);
      if (video) setPlaybackRateSafe(video, prev);
      if (isMember()) {
        const sync = room.rateSync;
        sync.playDesired = false;
        sync.holdPlayUntil = 0;
        if ((sync.lastSent != null && sync.lastSent !== prev) ||
            (room.state && room.state.playbackRate !== prev)) {
          sync.desired = prev;
          sync.settling = { rate: prev, until: performance.now() + 1800 };
          flushMemberRateSync(room);
        } else {
          sync.desired = null;
        }
      } else if (room.sharing) {
        room.dirty = true;
        wakeHost();
      }
      return true;
    },
    appVisibility(visible) {
      W.appHidden = !visible;
      if (visible) wakeHost();
    },
    updateVideoVisibility(video, visible) {
      const room = W.room;
      if (!room) return;
      if (!visible) {
        video.pause();
        room.holdingAudio = false;
      }
      room.progress.delete(video);
      room.retries.delete(video);
      room.blocked.delete(video);
      room.videoSeekAfter = 0;
      const now = performance.now();
      room.videoGraceUntil = visible ? Math.max(room.videoGraceUntil || 0, now + 4500) : 0;
      if (visible || room.role === "host") wakeHost();
      if (room.role !== "host") syncMember(room, now);
      player.tick();
    },
    grantBufferGrace(ms = 4000) {
      const room = W.room;
      if (!room) return;
      const until = performance.now() + Math.max(500, Number(ms) || 4000);
      room.videoGraceUntil = Math.max(room.videoGraceUntil || 0, until);
    },
    closePanel: backPanel,
    clock() {
      const room = W.room;
      const state = room.state || {};
      const member = isMember();
      const blocked = room.blocked.has(audio) || room.blocked.has(currentVideo());
      const playing = !blocked && (member ? !!canAdvance(state) : !!room.wantsPlay && !audio.ended);
      const buffering = room.buffering || (member && state.hostBuffering);
      const duration = Number.isFinite(audio.duration) && (member ? state.song : room.sharing)
        ? audio.duration : state.duration || 0;
      const pos = member ? ((!playing || room.pendingSeek) ? targetTime(room) : audio.currentTime) : hostPosition(room);
      const waitingForHost = member && (state.hostOnline === false || state.hostStatus === "reconnecting");
      const status = waitingForHost ? "reconnecting" : buffering ? "buffering" : playing ? "playing" : "paused";
      return {pos: duration ? Math.min(duration, pos) : pos, duration,
        rate: member ? state.playbackRate || 1 : audio.playbackRate,
        playing: playing && !buffering, buffered: !!buffering || waitingForHost, status,
        status_text: {reconnecting: "重连中", buffering: "缓冲中", playing: "播放中", paused: "已暂停"}[status],
        song_key: player.songKey(state.song), song_rev: state.mediaRevision || 0, state_seq: state.seq || 0,
        qn: state.currentQn || room.qn, drift_ms: 0, correction: "none",
      };
    },
    metadata(kind, song, qn) {
      const room = W.room;
      const extra = song.extra || {};
      if (room.persistent) {
        const params = new URLSearchParams({
          session: room.session, kind, source: song.source, id: song.id,
          cid: extra.cid || "", qn: qn || (room.state && room.state.currentQn) || room.qn,
        });
        if (extra.ep_id) params.set("ep_id", extra.ep_id);
        return withTok("/api/watch/kook/metadata?" + params);
      }
      return peerUrl(room.base, "/api/watch/metadata?" + new URLSearchParams({
        session: room.session, kind, source: song.source, id: song.id, cid: extra.cid || "",
        qn: qn || (room.state && room.state.currentQn) || room.qn,
      }));
    },
    mediaUrl(song, kind, qn) {
      const room = W.room;
      if (!isMember() || !shareableSong(song)) return null;
      const extra = song.extra || {};
      if (room.persistent) {
        const params = {
          source: song.source, id: song.id, kind, cid: extra.cid || "",
          qn: qn || (room.state && room.state.currentQn) || room.qn,
          watch_room_session: room.session,
        };
        if (extra.ep_id) params.ep_id = extra.ep_id;
        if (!videoSong(song) && Object.keys(extra).length) params.extra = JSON.stringify(extra);
        return withTok("/proxy?" + new URLSearchParams(params));
      }
      if (!room.key) return null;
      const params = {
        source: song.source, id: song.id, kind, cid: extra.cid || "",
        qn: qn || (room.state && room.state.currentQn) || room.qn, watch_session: room.session, watch_key: room.key,
      };
      if (extra.ep_id) params.ep_id = extra.ep_id;
      if (!videoSong(song) && Object.keys(extra).length) params.extra = JSON.stringify(extra);
      return peerUrl(room.base, "/proxy?" + new URLSearchParams(params));
    },
    beforePlay(song, list, openPlayer = false) {
      const room = W.room;
      if (!room) return false;
      if (!shareableSong(song)) {
        toast("一起看暂不支持本地文件");
        return true;
      }
      if (room.persistent && !mediaAllowedInRoom(song, room.mediaMode)) {
        toast(room.mediaMode === "music" ? "该持久房间仅允许点播音乐" : "该持久房间仅允许点播视频");
        return true;
      }
      const showPlayer = openPlayer || playerPageOpen();
      if (liveSong(song)) {
        const cleanLive = clean(liveSongFromRoom(liveSeedFromSong(song)));
        if (isMember()) {
          submitCommand("select", {song: cleanLive, queue: [cleanLive]}, openPlayer);
          return true;
        }
        room.liveSong = cleanLive;
        room.liveParams = null;
        room.liveParamsSig = "";
        room.sharing = room.wantsPlay = room.dirty = true;
        room.blocked.clear();
        media.close?.();
        audio.pause();
        window.BiliLive?.openRoom?.(liveSeedFromSong(cleanLive), {
          fromWatchRoom: true,
          minimized: !showPlayer,
          watchRoomSession: room.session || "",
          // 房主点"停止直播"要把房间里的直播也清掉, 否则成员会一直播下去
          onClose: (fromExternal) => {
            if (fromExternal || !W.room || W.room !== room || !room.liveSong) return;
            room.liveSong = null;
            room.liveParams = null;
            room.liveParamsSig = "";
            room.wantsPlay = false;
            room.dirty = true;
            if (W.room === room) render();
          },
          onLiveParams: (p) => {
            if (!W.room || W.room !== room) return;
            const sig = JSON.stringify([p.qn, p.cdn, p.line]);
            if (room.liveParamsSig === sig) return;
            room.liveParams = p;
            room.liveParamsSig = sig;
            room.dirty = true;
          },
        });
        return true;
      }
      const queue = (list || [song]).filter((it) =>
        shareableSong(it) && (!room.persistent || mediaAllowedInRoom(it, room.mediaMode)));
      if (isMember()) {
        submitCommand("select", {song: clean(song), queue: sharedQueue(queue, song)}, openPlayer);
        return true;
      }
      if (room.liveSong) {
        room.liveSong = null;
        room.liveParams = null;
        room.liveParamsSig = "";
      }
      if (window.BiliLive?.isActive?.()) window.BiliLive.closeRoom(true);
      room.sharing = room.wantsPlay = room.dirty = true;
      room.blocked.clear();
      media.select(song, queue, room.qn, showPlayer);
      return true;
    },
    selectLive(roomData, openPlayer = true) {
      const room = W.room;
      if (!room) return false;
      if (!canControl()) {
        toast("房主已限制成员操作");
        return true;
      }
      const song = liveSongFromRoom(roomData);
      return this.beforePlay(song, [song], openPlayer);
    },
    openChat() {
      if (W.room) openRoomView("chat", true);
    },
    closeUpdateModal() {
      if (updState.modal && !updState.modal.classList.contains("hidden")) {
        clearInterval(updState.pollTimer);
        updState.pollTimer = null;
        updState.modal.classList.add("hidden");
        return true;
      }
      return false;
    },
    isLive() {
      return !!(W.room && (W.room.liveSong || liveSong(W.room.state?.song)));
    },
    toggle() {
      const room = W.room;
      if (this.isLive() && window.BiliLive?.isActive?.()) {
        return window.BiliLive.togglePlay();
      }
      if (isMember()) {
        if (canAdvance(room.state) && (audio.paused || room.blocked.has(audio))) {
          room.blocked.clear();
          play(room, audio);
          const video = currentVideo();
          if (video) play(room, video);
        } else if (room.state?.song) {
          submitCommand(room.state.isPlaying ? "pause" : "play");
        }
      } else {
        if (!room.sharing) return false;
        this.intent(room.wantsPlay ? "pause" : "play", {}, room.wantsPlay ? () => audio.pause() : () => audio.play().catch(() => {}));
      }
      return true;
    },
    intent(type, payload, localFn) {
      const room = W.room;
      if (isMember()) {
        if (type === "play" || type === "pause" || type === "next" || type === "prev") submitCommand(type);
        else if (type === "seek") submitCommand(type, {value: Number(payload.time)});
        else if (type === "set_rate") {
          room.holdRate = null;
          if (room.rateSync) {
            room.rateSync.desired = null;
            room.rateSync.playDesired = false;
            room.rateSync.settling = null;
          }
          submitCommand(type, {value: Number(payload.rate)});
        }
        else if (type === "media_reload") submitCommand(type, {value: Number(payload.qn)});
        else if (type === "play_index") {
          const queue = payload.main ? player.state.queue : media.queue();
          if (queue[payload.index]) this.beforePlay(queue[payload.index], queue);
        } else if (type === "feed_part" && media.song() && payload.extra) {
          const song = Object.assign({}, media.song(), {extra: payload.extra});
          const queue = media.queue().map((item) => item === media.song() ? song : item);
          this.beforePlay(song, queue);
        } else {
          toast("房间支持共享播放控制、选片和点歌");
        }
        return true;
      }
      if (type === "feed_enter") return false;
      if (type === "play_index" && payload.main) {
        const song = player.state.queue[payload.index];
        return song ? this.beforePlay(song, player.state.queue) : true;
      }
      if (type === "play" || type === "pause") {
        if (!room.sharing) return false;
        room.wantsPlay = type === "play";
        room.dirty = true;
        room.blocked.clear();
        localFn();
        return true;
      }
      if (type === "media_reload") room.qn = Number(payload.qn) || 127;
      if (type === "set_rate") room.holdRate = null;
      if (typeof localFn !== "function") return false;
      localFn();
      if (room.sharing) {
        room.dirty = true;
        if (type === "seek") room.explicitSeek = true;
        if (type === "set_rate") wakeHost();
      }
      return true;
    },
  };
  bind();
  render();
})();
