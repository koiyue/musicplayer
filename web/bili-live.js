(function () {
  "use strict";

  const TOK = (document.querySelector('meta[name="mh-token"]') || {}).content || "";

  function withTok(url) {
    if (!TOK || !url) return url;
    return url + (url.indexOf("?") >= 0 ? "&" : "?") + "t=" + encodeURIComponent(TOK);
  }

  function imgProxy(url) {
    let c = String(url || "").trim();
    if (!c) return "";
    if (c.startsWith("//")) c = "https:" + c;
    if (c.startsWith("http://")) c = "https://" + c.slice(7);
    if (c.indexOf("hdslb.com") !== -1 || c.indexOf("bilibili.com") !== -1 || c.indexOf("biliimg.com") !== -1 ||
        c.indexOf("douyucdn.cn") !== -1 || c.indexOf("douyu.com") !== -1) {
      return withTok("/imgproxy?url=" + encodeURIComponent(c));
    }
    return c;
  }

  async function apiGet(url, signal) {
    const res = await fetch(url, {
      headers: TOK ? { "X-MH-Token": TOK } : {},
      signal,
    });
    return res.json();
  }

  // 为单次取流请求设超时。取消旧播放器时一并取消请求，避免旧应答覆盖新房间。
  async function liveRequest(url, parent, binary = false) {
    const controller = new AbortController();
    const abort = () => controller.abort();
    if (parent.aborted) abort();
    parent.addEventListener("abort", abort, {once: true});
    const timeout = setTimeout(abort, 16000);
    try {
      if (!binary) return await apiGet(url, controller.signal);
      const res = await fetch(withTok(url), {
        headers: TOK ? { "X-MH-Token": TOK } : {}, signal: controller.signal,
      });
      if (!res.ok) throw new Error("HTTP " + res.status);
      return await res.arrayBuffer();
    } finally {
      clearTimeout(timeout);
      parent.removeEventListener("abort", abort);
    }
  }

  // 恢复联网时可提前唤醒，主动暂停时保留任务直到恢复播放。
  function scheduleRetry(owner, run, attempt) {
    if (owner.retryNow) return;
    const retry = () => {
      if (owner.retryNow !== retry) return;
      clearTimeout(owner.retryTimer);
      owner.retryTimer = null;
      if (owner.destroyed || owner.wantPlay === false) return;
      owner.retryNow = null;
      return run();
    };
    owner.retryNow = retry;
    owner.retryTimer = setTimeout(retry, playbackRetryDelay(attempt));
  }

  function cancelRetry(owner) {
    clearTimeout(owner.retryTimer);
    owner.retryTimer = owner.retryNow = null;
  }

  async function apiPost(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: Object.assign(
        { "Content-Type": "application/json" },
        TOK ? { "X-MH-Token": TOK } : {}
      ),
      body: JSON.stringify(body || {}),
    });
    return res.json();
  }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }

  function fmtNum(n) {
    const v = Number(n) || 0;
    if (v >= 100000000) return (v / 100000000).toFixed(1) + "亿";
    if (v >= 10000) return (v / 10000).toFixed(1) + "万";
    return String(v);
  }

  function showToast(msg) {
    if (typeof window.toast === "function") {
      window.toast(msg);
      return;
    }
    try { console.log("[BiliLive]", msg); } catch (e) {}
  }

  function parseRoomInput(raw, platform) {
    const s = String(raw || "").trim();
    if (!s) return 0;
    if (/^\d{1,12}$/.test(s)) return Number(s);
    if (platform === "douyu") {
      const md = s.match(/douyu\.com\/(?:topic\/[^?\s/]+\?rid=|beta\/)?(\d{1,12})/i);
      if (md) return Number(md[1]);
    }
    const mb = s.match(/live\.bilibili\.com\/(?:h5\/|blanc\/)?(\d{1,12})/i);
    if (mb) return Number(mb[1]);
    const md2 = s.match(/douyu\.com\/(?:topic\/[^?\s/]+\?rid=|beta\/)?(\d{1,12})/i);
    return md2 ? Number(md2[1]) : 0;
  }

  function apiPrefix(platform) {
    return platform === "douyu" ? "/api/douyu/live" : "/api/bili/live";
  }

  // 只向前追到最后一个连续缓冲区。尾部数据不够时等新数据，不能倒回去重播。
  function catchUpLive(video, reserve = 1.2) {
    const ranges = video.buffered;
    const i = ranges.length - 1;
    if (i < 0 || video.seeking) return;
    const start = ranges.start(i);
    const end = ranges.end(i);
    const target = Math.max(start + 0.05, end - reserve);
    if (end - target < 0.1 || target <= video.currentTime + 0.05) return;
    try { video.currentTime = target; } catch (e) {}
  }

  function watchLiveProgress(engine, maxLatency, recover, onStable) {
    let furthest = 0;
    let stalled = 0;
    let advancing = 0;
    let starting = 0;
    return setInterval(() => {
      const v = engine.video;
      if (engine.destroyed || !v || engine.wantPlay === false || engine.retryNow || engine.autoBlocked) {
        stalled = 0;
        starting = 0;
        advancing = 0;
        furthest = 0;
        return;
      }
      if (!engine.started) {
        // 初始清单、首个分片或解码器卡住时还没有播放进度可供判断。
        if (++starting >= 12) { starting = 0; recover(); }
        return;
      }
      starting = 0;
      if (v.paused && !v.error && !v.ended) {
        if (!engine.fromWatchRoom) return;
        if (!engine._resumeAttempt && !engine.autoBlocked) {
          engine._resumeAttempt = true;
          Promise.resolve(v.play()).catch((err) => {
            if (err && err.name === "NotAllowedError") {
              engine.autoBlocked = true;
              engine.onStatus("点击画面开始播放");
            }
          }).finally(() => { engine._resumeAttempt = false; });
        }
        return;
      }
      // 只认可超过历史进度的前进，来回播放同一小段不能重置卡顿计数。
      const t = v.currentTime;
      if (t > furthest + 0.05) {
        furthest = t;
        stalled = 0;
        if (++advancing === 5) onStable?.();
        const ranges = v.buffered;
        if (ranges.length && ranges.end(ranges.length - 1) - t > maxLatency) catchUpLive(v);
      } else {
        advancing = 0;
        if (++stalled === 3) catchUpLive(v);
        if (stalled >= 7) {
          stalled = 0;
          recover();
        }
      }
    }, 2000);
  }

  /* ========================================================================
     1. 零依赖原生 fMP4 HLS-MSE 直播引擎
     ======================================================================== */
  class Fmp4HlsMseEngine {
    constructor(opts) {
      this.video = opts.video;
      this.roomId = opts.roomId;
      this.qn = opts.qn || 10000;
      this.line = opts.line || 0;
      this.watchRoomSession = opts.watchRoomSession || "";
      this.onMeta = opts.onMeta || (() => {});
      this.onStatus = opts.onStatus || (() => {});
      this.onError = opts.onError || (() => {});

      this.destroyed = false;
      this.abortCtl = new AbortController();
      this.ms = null;
      this.msUrl = "";
      this.sb = null;
      this.mime = "";
      this.initToken = "";
      this.initLoaded = false;
      this.lastSeq = -1;
      this.stalledSeq = -1;
      this.stalePolls = 0;
      this.seenSeqs = new Set();
      this.queue = [];
      this.appending = false;
      this.pollTimer = null;
      this.watchdogTimer = null;
      this.failCount = 0;
      this.started = false;
      this.wantPlay = opts.wantPlay !== false;
      this.fromWatchRoom = !!opts.fromWatchRoom;
    }

    start(forceRefresh) {
      if (this.destroyed) return;
      this.onStatus("正在连接直播流…");
      this._pollManifest(!!forceRefresh);
      clearInterval(this.watchdogTimer);
      this.watchdogTimer = watchLiveProgress(this, 6.5, () => {
        if (this.started) this.stalledSeq = this.lastSeq;
        this._rebuild(true);
      });
    }

    _retry(message) {
      if (this.destroyed || this.retryNow) return;
      this.onStatus((message || "直播连接中断") + "，正在重连…");
      scheduleRetry(this, () => this._pollManifest(true), ++this.failCount);
    }

    _pickMime(rawMime) {
      if (!window.MediaSource) return "";
      const cands = [
        rawMime,
        'video/mp4; codecs="avc1.640028,mp4a.40.2"',
        'video/mp4; codecs="avc1.4d401f,mp4a.40.2"',
        'video/mp4; codecs="avc1.42e01e,mp4a.40.2"',
        "video/mp4",
      ].filter(Boolean);
      for (const m of cands) {
        try {
          if (MediaSource.isTypeSupported(m)) return m;
        } catch (e) {}
      }
      return "";
    }

    _ensureMediaSource(mime) {
      if (this.ms && this.sb && this.ms.readyState === "open") {
        return Promise.resolve(true);
      }
      const chosen = this._pickMime(mime);
      if (!chosen) {
        clearInterval(this.watchdogTimer);
        this.onError("当前浏览器不支持 MSE fMP4 直播播放");
        return Promise.resolve(false);
      }
      this.mime = chosen;
      this._detachMediaSource();
      return new Promise((resolve) => {
        if (this.destroyed) return resolve(false);
        const ms = new MediaSource();
        this.ms = ms;
        this.msUrl = URL.createObjectURL(ms);
        const onOpen = () => {
          ms.removeEventListener("sourceopen", onOpen);
          if (this.destroyed || this.ms !== ms) return resolve(false);
          try {
            const sb = ms.addSourceBuffer(chosen);
            try { sb.mode = "segments"; } catch (e) {}
            sb.addEventListener("updateend", () => {
              if (this.sb === sb) this._onUpdateEnd();
            });
            sb.addEventListener("error", () => {
              if (this.sb === sb) this._rebuild(true);
            });
            this.sb = sb;
            resolve(true);
          } catch (e) {
            clearInterval(this.watchdogTimer);
            this.onError("初始化直播解码器失败: " + (e.message || e));
            resolve(false);
          }
        };
        ms.addEventListener("sourceopen", onOpen);
        this.video.src = this.msUrl;
      });
    }

    _detachMediaSource() {
      this.queue = [];
      this.appending = false;
      this.sb = null;
      this.initLoaded = false;
      this.started = false;
      if (this.ms) {
        try {
          if (this.ms.readyState === "open") this.ms.endOfStream();
        } catch (e) {}
        this.ms = null;
      }
      if (this.msUrl) {
        try { URL.revokeObjectURL(this.msUrl); } catch (e) {}
        this.msUrl = "";
      }
    }

    _rebuild(forceRefresh) {
      if (this.destroyed || this.retryNow) return;
      clearTimeout(this.pollTimer);
      clearInterval(this.watchdogTimer);
      this.abortCtl.abort();
      this.abortCtl = new AbortController();
      this.onStatus("正在重连直播流…");
      this._detachMediaSource();
      this.lastSeq = -1;
      this.seenSeqs.clear();
      scheduleRetry(this, () => this.start(forceRefresh), ++this.failCount);
    }

    async _fetchSeg(token) {
      return liveRequest("/api/bili/live/seg?k=" + encodeURIComponent(token), this.abortCtl.signal, true);
    }

    _enqueueBuffer(buf, isInit) {
      if (this.destroyed) return;
      if (this.queue.length > 18) {
        // 丢弃堆积过久的旧片段, 仅保留 init 与最新队列
        this.queue = this.queue.filter((x) => x.isInit).concat(this.queue.slice(-6));
      }
      this.queue.push({ buf, isInit: !!isInit });
      this._drainQueue();
    }

    _drainQueue() {
      if (this.destroyed || this.appending || !this.sb || !this.ms || this.ms.readyState !== "open") return;
      if (this.sb.updating) return;
      const item = this.queue.shift();
      if (!item) return;
      this.appending = true;
      try {
        this.sb.appendBuffer(item.buf);
      } catch (e) {
        this.appending = false;
        if (e && e.name === "QuotaExceededError") {
          this._trimBuffer(true);
          this.queue.unshift(item);
        } else {
          this._rebuild(true);
        }
      }
    }

    _trimBuffer(aggressive) {
      const sb = this.sb;
      const v = this.video;
      if (!sb || sb.updating || !v || !v.buffered.length) return false;
      const start = v.buffered.start(0);
      const cur = v.currentTime || 0;
      const keep = aggressive ? 4 : 18;
      if (cur - start > keep + 6) {
        try {
          sb.remove(start, cur - keep);
          return true;
        } catch (e) {}
      }
      return false;
    }

    _onUpdateEnd() {
      this.appending = false;
      if (this.destroyed || !this.video) return;
      const v = this.video;
      if (v.buffered.length) {
        if (!this.started) {
          this.started = true;
          this.onStatus("");
          catchUpLive(v, 1.5);
          if (this.wantPlay) v.play().catch((error) => {
            if (!this.destroyed && error.name === "NotAllowedError") {
              this.autoBlocked = true;
              this.onStatus("点击画面开始播放");
            }
          });
        }
        if (this._trimBuffer(false)) return;
      }
      this._drainQueue();
    }

    async _pollManifest(forceRefresh) {
      if (this.destroyed) return;
      // 重建时会取消本轮请求。旧清单和分片不得写进新缓冲或启动第二条轮询。
      const signal = this.abortCtl.signal;
      let nextDelay = 1000;
      try {
        const url = "/api/bili/live/manifest?room_id=" + encodeURIComponent(this.roomId) +
          "&qn=" + encodeURIComponent(this.qn) +
          "&line=" + encodeURIComponent(this.line) +
          (this.watchRoomSession ? "&watch_room_session=" + encodeURIComponent(this.watchRoomSession) : "") +
          (forceRefresh ? "&refresh=1" : "");
        const j = await liveRequest(url, signal);
        if (signal.aborted) return;
        if (!j || !j.ok) {
          if (j?.live_status === 0 || j?.live_status === 2) {
            this.started = false;
            clearInterval(this.watchdogTimer);
            this.onError(j.error || "主播当前未开播");
            return;
          }
          return this._retry(j?.error);
        }
        const segs = j.segments || [];
        // CDN 可能一直返回同一份清单。重连后先等分片更新，避免循环起播最后一秒。
        if (this.stalledSeq >= 0 && (!segs.length || segs[segs.length - 1].seq === this.stalledSeq)) {
          this.stalePolls++;
          this.onStatus("正在等待新的直播分片…");
          scheduleRetry(this, () => this._pollManifest(this.stalePolls % 5 === 0), ++this.failCount);
          return;
        }
        this.stalledSeq = -1;
        this.stalePolls = 0;
        this.onMeta({
          room_id: j.room_id,
          current_qn: j.current_qn,
          qualities: j.qualities || [],
          line: j.line || 0,
          lines_count: j.lines_count || 1,
          codec: j.codec || "avc",
        });

        const ok = await this._ensureMediaSource(j.mime);
        if (!ok || signal.aborted) return;

        if (!this.initLoaded && j.init_token) {
          const initBuf = await this._fetchSeg(j.init_token);
          if (signal.aborted) return;
          this.initToken = j.init_token;
          this.initLoaded = true;
          this._enqueueBuffer(initBuf, true);
        }

        let toFetch = [];
        if (this.lastSeq < 0) {
          // 首次起播: 优先从最后一个关键帧分片开始(延迟最低且不花屏)
          let kIdx = -1;
          for (let i = segs.length - 1; i >= 0; i--) {
            if (segs[i].keyframe) { kIdx = i; break; }
          }
          const startIdx = kIdx >= 0 ? kIdx : Math.max(0, segs.length - 2);
          toFetch = segs.slice(startIdx);
        } else {
          // 检测是否发生断档(如切后台太久)
          if (segs.length && segs[0].seq > this.lastSeq + 8) {
            let kIdx = -1;
            for (let i = segs.length - 1; i >= 0; i--) {
              if (segs[i].keyframe) { kIdx = i; break; }
            }
            toFetch = segs.slice(kIdx >= 0 ? kIdx : Math.max(0, segs.length - 2));
          } else {
            toFetch = segs.filter((s) => s.seq > this.lastSeq && !this.seenSeqs.has(s.seq));
          }
        }

        for (const seg of toFetch) {
          if (signal.aborted) return;
          this.seenSeqs.add(seg.seq);
          if (this.seenSeqs.size > 160) {
            const first = this.seenSeqs.values().next().value;
            this.seenSeqs.delete(first);
          }
          try {
            const buf = await this._fetchSeg(seg.token);
            if (signal.aborted) return;
            this.lastSeq = Math.max(this.lastSeq, seg.seq);
            this._enqueueBuffer(buf, false);
          } catch (e) {
            if (signal.aborted) return;
            // 单分片失败跳过, 若持续失败由 watchdog 重建
            this.lastSeq = Math.max(this.lastSeq, seg.seq);
          }
        }

        if (this.failCount && this.started) this.onStatus("");
        this.failCount = 0;
        const td = Number(j.target_duration) || 1.0;
        nextDelay = Math.max(650, Math.min(1800, Math.round(td * 850)));
      } catch (e) {
        if (signal.aborted) return;
        return this._retry("直播连接中断");
      }
      if (!signal.aborted) {
        this.pollTimer = setTimeout(() => this._pollManifest(false), nextDelay);
      }
    }

    destroy() {
      this.destroyed = true;
      cancelRetry(this);
      clearTimeout(this.pollTimer);
      clearInterval(this.watchdogTimer);
      try { this.abortCtl.abort(); } catch (e) {}
      this._detachMediaSource();
      if (this.video) {
        try { this.video.pause(); } catch (e) {}
        try {
          this.video.removeAttribute("src");
          this.video.load();
        } catch (e) {}
      }
    }
  }

  /* ========================================================================
     1b. 斗鱼 HTTP-FLV 直播引擎 (基于内置 mpegts.js)
     ======================================================================== */
  class FlvMpegtsEngine {
    constructor(opts) {
      this.video = opts.video;
      this.roomId = opts.roomId;
      this.qn = opts.qn != null ? Number(opts.qn) : 0;
      this.cdn = opts.cdn || "";
      this.watchRoomSession = opts.watchRoomSession || "";
      this.onMeta = opts.onMeta || (() => {});
      this.onStatus = opts.onStatus || (() => {});
      this.onError = opts.onError || (() => {});
      this.destroyed = false;
      this.started = false;
      this.wantPlay = opts.wantPlay !== false;
      this.fromWatchRoom = !!opts.fromWatchRoom;
      this.player = null;
      this.watchdogTimer = null;
      this.retryTimer = null;
      this.retryCount = 0;
      this.abortCtl = new AbortController();
    }

    async start() {
      if (this.destroyed) return;
      if (!window.mpegts || !window.mpegts.isSupported()) {
        this.onError("当前浏览器不支持 FLV 直播解码");
        return;
      }
      this.onStatus("正在连接斗鱼直播流…");
      try {
        const url = "/api/douyu/live/stream?room_id=" + encodeURIComponent(this.roomId) +
          "&qn=" + encodeURIComponent(this.qn) +
          (this.cdn ? "&cdn=" + encodeURIComponent(this.cdn) : "") +
          (this.watchRoomSession ? "&watch_room_session=" + encodeURIComponent(this.watchRoomSession) : "");
        const j = await liveRequest(url, this.abortCtl.signal);
        if (this.destroyed) return;
        if (!j || !j.ok || !j.stream_token) {
          const message = j?.error || "获取斗鱼直播流失败";
          if (j?.live_status === 0) this.onError(message);
          else this._retry(message);
          return;
        }
        this.onMeta({
          room_id: j.room_id,
          current_qn: j.current_qn,
          qualities: j.qualities || [],
          current_cdn: j.current_cdn || "",
          cdns: j.cdns || [],
          quality_notice: j.quality_notice || "",
          account_source: j.account_source || "",
        });
        this._attachPlayer(withTok("/api/douyu/live/flv?k=" + encodeURIComponent(j.stream_token)));
      } catch (e) {
        if (this.destroyed || this.abortCtl.signal.aborted) return;
        this._retry("获取斗鱼直播流失败");
      }
    }

    _retry(detail) {
      if (this.destroyed || this.retryNow) return;
      // FLV 建连失败或中途断流时，让斗鱼为同一画质重新选择线路。
      this.cdn = "";
      this._detachPlayer();
      this.onStatus("斗鱼直播流重连中…" + (detail && this.retryCount >= 3 ? " (" + detail + ")" : ""));
      scheduleRetry(this, () => this.start(), ++this.retryCount);
    }

    _detachPlayer() {
      clearInterval(this.watchdogTimer);
      clearTimeout(this.startupTimer);
      this.started = false;
      if (this.player) {
        const p = this.player;
        this.player = null;
        try { p.pause(); } catch (e) {}
        try { p.unload(); } catch (e) {}
        try { p.detachMediaElement(); } catch (e) {}
        try { p.destroy(); } catch (e) {}
      }
    }

    _attachPlayer(flvUrl) {
      this._detachPlayer();
      if (this.destroyed) return;
      const p = window.mpegts.createPlayer(
        { type: "flv", isLive: true, cors: false, url: flvUrl },
        {
          enableWorker: false,
          enableStashBuffer: true,
          stashInitialSize: 128 * 1024,
          // 统一按最后一段连续缓冲追帧，避免 mpegts 同时跳到缓冲空隙。
          liveBufferLatencyChasing: false,
          autoCleanupSourceBuffer: true,
          autoCleanupMaxBackwardDuration: 25,
          autoCleanupMinBackwardDuration: 12,
        }
      );
      this.player = p;
      const retry = (detail) => {
        if (this.player === p) this._retry(detail);
      };
      p.on(window.mpegts.Events.ERROR, (_, detail) => retry(detail));
      // HTTP-FLV 被上游正常关闭时只收到 LOADING_COMPLETE，不一定会报 ERROR。
      p.on(window.mpegts.Events.LOADING_COMPLETE, () => retry("直播流已断开"));
      this.startupTimer = setTimeout(() => {
        if (!this.started) retry("直播流起播超时");
      }, 15000);
      this.watchdogTimer = watchLiveProgress(this, 4.5, () => retry("播放进度停滞"), () => {
        if (this.player === p) this.retryCount = 0;
      });
      p.on(window.mpegts.Events.MEDIA_INFO, () => {
        if (this.player !== p) return;
        this.started = true;
        this.onStatus("");
      });
      p.attachMediaElement(this.video);
      p.load();
      if (this.player !== p || !this.wantPlay) return;
      Promise.resolve(p.play()).then(() => {
        if (this.player === p) {
          this.started = true;
          this.onStatus("");
        }
      }).catch((err) => {
        if (this.player === p && err && err.name === "NotAllowedError") {
          this.autoBlocked = true;
          this.started = true;
          this.onStatus("点击画面开始播放");
        }
      });
    }

    destroy() {
      this.destroyed = true;
      cancelRetry(this);
      try { this.abortCtl.abort(); } catch (e) {}
      this._detachPlayer();
      if (this.video) {
        try { this.video.pause(); } catch (e) {}
        try {
          this.video.removeAttribute("src");
          this.video.load();
        } catch (e) {}
      }
    }
  }

  /* ========================================================================
     2. 直播间覆盖层 UI + 实时弹幕 + 手势控制
     ======================================================================== */
  const IC = {
    back: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 18l-6-6 6-6"/></svg>',
    down: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 9l6 6 6-6"/></svg>',
    close: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6L6 18M6 6l12 12"/></svg>',
    roomChat: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M17 8h2a2 2 0 0 1 2 2v7l-3-2h-5a2 2 0 0 1-2-2v-1"/><path d="M14 5H5a2 2 0 0 0-2 2v7l3-2h6a2 2 0 0 0 2-2V5Z"/></svg>',
    chat: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z"/></svg>',
    share: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><path d="M8.6 13.5l6.8 4M15.4 6.5l-6.8 4"/></svg>',
    play: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5.14v13.72a1 1 0 0 0 1.52.85l11.2-6.86a1 1 0 0 0 0-1.7L9.52 4.29A1 1 0 0 0 8 5.14z"/></svg>',
    pause: '<svg viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="4.5" width="4.5" height="15" rx="1.2"/><rect x="13.5" y="4.5" width="4.5" height="15" rx="1.2"/></svg>',
    refresh: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 3v6h-6"/></svg>',
    vol: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/><path d="M19 5a9 9 0 0 1 0 14"/></svg>',
    mute: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><line x1="23" y1="9" x2="17" y2="15"/><line x1="17" y1="9" x2="23" y2="15"/></svg>',
    dm: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="5" width="18" height="14" rx="3"/><path d="M7 10h6M7 14h10"/></svg>',
    fs: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M8 3H5a2 2 0 0 0-2 2v3m18 0V5a2 2 0 0 0-2-2h-3m0 18h3a2 2 0 0 0 2-2v-3M3 16v3a2 2 0 0 0 2 2h3"/></svg>',
    fsExit: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 14h6v6M20 10h-6V4M14 10l7-7M10 14l-7 7"/></svg>',
    eye: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7z"/><circle cx="12" cy="12" r="3"/></svg>',
  };

  let overlayEl = null;
  let engine = null;
  let currentRoom = null;
  let currentPlatform = "bilibili";
  let currentQn = Number(localStorage.getItem("mh_live_qn") || 10000) || 10000;
  let currentLine = 0;
  let currentCdn = "";
  let selectedCdn = "";
  let qualities = [];
  let linesCount = 1;
  let douyuCdns = [];
  let dmMode = (() => {
    const saved = localStorage.getItem("mh_live_dm_mode");
    if (saved === "full" || saved === "half" || saved === "off") return saved;
    return localStorage.getItem("mh_live_dm") === "0" ? "off" : "full";
  })();
  let dmTimer = null;
  let dmSeq = 0;
  let dmTracks = [];      // row -> { startAt, width, speed, endAt }
  let dmQueue = [];       // 待发射屏幕弹幕微队列(平滑错峰 + 满轨等待, 防扎堆与重叠)
  let dmPumpTimer = null;
  let ctlHideTimer = null;
  let hudTimer = null;
  let fullscreen = false;
  let mediaRev = 90000;
  let lastArtworkRev = -1;
  let lastArtworkUrl = "";
  let chatVisible = true;
  let watchRoomMode = false;
  let watchRoomSession = "";
  let onLiveParamsCb = null;
  let onCloseCallback = null;

  function ensureOverlay() {
    if (overlayEl) return overlayEl;
    const el = document.createElement("div");
    el.id = "bili-live-overlay";
    el.className = "lyric-overlay video-mode blive-overlay hidden";
    el.innerHTML =
      '<div class="lo-bg" id="blive-bg"></div>' +
      '<header class="blive-head">' +
        '<div class="blive-head-meta">' +
          '<div class="blive-title-line">' +
            '<span class="blive-live-pill" id="blive-status-pill"><span class="blive-badge-dot"></span><span>直播中</span></span>' +
            '<div class="blive-title" id="blive-title">直播间</div>' +
          '</div>' +
          '<div class="blive-anchor-inline">' +
            '<img class="blive-avatar-sm" id="blive-avatar" alt="">' +
            '<span class="blive-anchor-inline-name" id="blive-uname">—</span>' +
            '<button type="button" class="blive-follow-btn" id="blive-follow">+ 关注</button>' +
            '<span class="blive-anchor-inline-sub" id="blive-sub">加载中…</span>' +
          '</div>' +
        '</div>' +
        '<div class="blive-head-actions">' +
          '<button type="button" class="blive-round-btn lo-close watch-chat-ic hidden" id="watch-room-open-live" title="房间聊天" aria-label="房间聊天">' + IC.chat + '</button>' +
          '<button type="button" class="blive-round-btn" id="blive-share" title="分享直播间" aria-label="分享">' + IC.share + '</button>' +
          '<button type="button" class="blive-round-btn active" id="blive-chat-toggle" title="展开/收起弹幕列表" aria-label="实时弹幕">' + IC.roomChat + '</button>' +
          '<button type="button" class="blive-round-btn lo-close" id="blive-min" title="收起（后台继续播放）" aria-label="收起">' + IC.down + '</button>' +
          '<button type="button" class="blive-round-btn" id="blive-close" title="停止直播" aria-label="关闭直播">' + IC.close + '</button>' +
        '</div>' +
      '</header>' +
      '<div class="blive-body">' +
        '<div class="blive-stage ctl-show" id="blive-stage">' +
          '<video class="blive-video" id="blive-video" playsinline webkit-playsinline></video>' +
          '<div class="blive-dm-layer" id="blive-dm-layer"></div>' +
          '<div class="blive-fs-top">' +
            '<button type="button" class="blive-ctl-btn" id="blive-fs-back" aria-label="退出全屏">' + IC.back + '</button>' +
            '<span class="blive-fs-title" id="blive-fs-title"></span>' +
            '<span class="blive-spacer"></span>' +
            '<button type="button" class="blive-ctl-btn watch-chat-ic hidden" id="watch-room-open-live-fs" title="房间聊天" aria-label="房间聊天">' + IC.chat + '</button>' +
          '</div>' +
          '<div class="blive-status-tip hidden" id="blive-tip">' +
            '<div id="blive-tip-text">正在连接直播流…</div>' +
            '<button type="button" class="blive-retry-btn hidden" id="blive-retry">重新连接</button>' +
          '</div>' +
          '<div class="blive-hud" id="blive-hud"></div>' +
          '<div class="blive-controls" id="blive-controls">' +
            '<button type="button" class="blive-ctl-btn" id="blive-pp" title="播放/暂停">' + IC.pause + '</button>' +
            '<button type="button" class="blive-ctl-btn" id="blive-reload" title="刷新流">' + IC.refresh + '</button>' +
            '<div class="blive-vol-wrap">' +
              '<button type="button" class="blive-ctl-btn" id="blive-mute" title="静音">' + IC.vol + '</button>' +
              '<input type="range" class="blive-vol-slider" id="blive-vol" min="0" max="1" step="0.02" value="1">' +
            '</div>' +
            '<span class="blive-spacer"></span>' +
            '<div class="blive-menu-anchor">' +
              '<button type="button" class="blive-ctl-btn" id="blive-qn-btn">原画</button>' +
              '<div class="blive-popmenu hidden" id="blive-qn-menu"></div>' +
            '</div>' +
            '<div class="blive-menu-anchor">' +
              '<button type="button" class="blive-ctl-btn" id="blive-line-btn">线路 1</button>' +
              '<div class="blive-popmenu hidden" id="blive-line-menu"></div>' +
            '</div>' +
            '<div class="blive-menu-anchor">' +
              '<button type="button" class="blive-ctl-btn" id="blive-dm-btn" title="弹幕显示区域">' + IC.dm + '<span class="blive-dm-badge" id="blive-dm-badge">全</span></button>' +
              '<div class="blive-popmenu hidden" id="blive-dm-menu">' +
                '<button type="button" data-dm-mode="full">全屏弹幕</button>' +
                '<button type="button" data-dm-mode="half">半屏弹幕</button>' +
                '<button type="button" data-dm-mode="off">关闭弹幕</button>' +
              '</div>' +
            '</div>' +
            '<button type="button" class="blive-ctl-btn" id="blive-fs-btn" title="全屏">' + IC.fs + '</button>' +
          '</div>' +
        '</div>' +
        '<div class="blive-mob-anchor">' +
          '<img class="blive-mob-avatar" id="blive-mob-avatar" alt="">' +
          '<div class="blive-mob-info">' +
            '<div class="blive-mob-name" id="blive-mob-uname">—</div>' +
            '<div class="blive-mob-sub" id="blive-mob-sub">加载中…</div>' +
          '</div>' +
          '<button type="button" class="blive-follow-btn" id="blive-mob-follow">+ 关注</button>' +
        '</div>' +
        '<aside class="blive-chat-panel" id="blive-chat-panel">' +
          '<div class="blive-chat-head">' +
            '<span>实时弹幕</span>' +
            '<span class="blive-chat-state" id="blive-chat-state">连接中…</span>' +
          '</div>' +
          '<div class="blive-chat-list scroll-y" id="blive-chat-list"></div>' +
          '<div class="blive-chat-notice" id="blive-chat-notice" role="status" aria-live="polite"></div>' +
          '<form class="blive-chat-form" id="blive-chat-form">' +
            '<input type="text" class="blive-chat-input" id="blive-chat-input" maxlength="30" placeholder="发条弹幕互动一下…">' +
            '<button type="submit" class="blive-chat-send" id="blive-chat-send">发送</button>' +
          '</form>' +
        '</aside>' +
      '</div>';
    document.body.appendChild(el);
    overlayEl = el;
    bindOverlayEvents(el);
    return el;
  }

  function q(id) {
    return overlayEl ? overlayEl.querySelector("#" + id) : null;
  }

  function showHud(text, duration = 1100) {
    const h = q("blive-hud");
    if (!h) return;
    h.textContent = text;
    h.classList.add("show");
    clearTimeout(hudTimer);
    hudTimer = setTimeout(() => h.classList.remove("show"), duration);
  }

  const CTL_HIDE_MS = 4000;

  function hasOpenPopMenu() {
    return (
      !q("blive-qn-menu")?.classList.contains("hidden") ||
      !q("blive-line-menu")?.classList.contains("hidden") ||
      !q("blive-dm-menu")?.classList.contains("hidden")
    );
  }

  function hideControls() {
    const stage = q("blive-stage");
    clearTimeout(ctlHideTimer);
    ctlHideTimer = null;
    if (stage) stage.classList.remove("ctl-show");
  }

  function showControls(autoHide) {
    const stage = q("blive-stage");
    if (!stage) return;
    stage.classList.add("ctl-show");
    clearTimeout(ctlHideTimer);
    ctlHideTimer = null;
    if (autoHide !== false) {
      ctlHideTimer = setTimeout(() => {
        if (hasOpenPopMenu()) {
          showControls(true);
          return;
        }
        stage.classList.remove("ctl-show");
        ctlHideTimer = null;
      }, CTL_HIDE_MS);
    }
  }

  function closePopMenus() {
    q("blive-qn-menu")?.classList.add("hidden");
    q("blive-line-menu")?.classList.add("hidden");
    q("blive-dm-menu")?.classList.add("hidden");
  }

  function setTip(text, canRetry) {
    const tip = q("blive-tip");
    const txt = q("blive-tip-text");
    const btn = q("blive-retry");
    if (!tip) return;
    if (!text) {
      tip.classList.add("hidden");
      tip.classList.remove("interactive");
      return;
    }
    txt.textContent = text;
    btn.classList.toggle("hidden", !canRetry);
    tip.classList.toggle("interactive", !!canRetry);
    tip.classList.remove("hidden");
  }

  function updateDmButton() {
    const b = q("blive-dm-btn");
    const badge = q("blive-dm-badge");
    const menu = q("blive-dm-menu");
    const layer = q("blive-dm-layer");
    if (b) {
      b.classList.toggle("active", dmMode !== "off");
      b.title = dmMode === "full" ? "弹幕：全屏" : (dmMode === "half" ? "弹幕：半屏" : "弹幕：已关闭");
    }
    if (badge) {
      badge.textContent = dmMode === "full" ? "全" : (dmMode === "half" ? "半" : "关");
      badge.classList.toggle("off", dmMode === "off");
    }
    if (menu) {
      menu.querySelectorAll("button[data-dm-mode]").forEach((btn) => {
        btn.classList.toggle("active", btn.dataset.dmMode === dmMode);
      });
    }
    if (layer) {
      layer.classList.toggle("half", dmMode === "half");
      layer.classList.toggle("off", dmMode === "off");
      if (dmMode === "off") {
        clearDanmakuQueue();
        layer.innerHTML = "";
      }
    }
  }

  function updateVolumeUi() {
    const v = q("blive-video");
    const slider = q("blive-vol");
    const muteBtn = q("blive-mute");
    if (!v) return;
    if (slider) slider.value = v.muted ? "0" : String(v.volume);
    if (muteBtn) muteBtn.innerHTML = (v.muted || v.volume <= 0.01) ? IC.mute : IC.vol;
  }

  function setFullscreen(on) {
    fullscreen = !!on;
    if (!overlayEl) return;
    overlayEl.classList.toggle("blive-fullscreen", fullscreen);
    const fsBtn = q("blive-fs-btn");
    if (fsBtn) fsBtn.innerHTML = fullscreen ? IC.fsExit : IC.fs;
    const native = window.MHNative;
    if (native) {
      try { native.setVideoLandscape && native.setVideoLandscape(fullscreen); } catch (e) {}
      try { native.setVideoImmersive && native.setVideoImmersive(fullscreen); } catch (e) {}
    } else {
      if (fullscreen) {
        if (!document.fullscreenElement && overlayEl.requestFullscreen) {
          overlayEl.requestFullscreen().catch(() => {});
        }
      } else if (document.fullscreenElement && document.exitFullscreen) {
        document.exitFullscreen().catch(() => {});
      }
    }
    showControls(true);
  }

  function renderQualityMenu() {
    const btn = q("blive-qn-btn");
    const menu = q("blive-qn-menu");
    if (!btn || !menu) return;
    const cur = qualities.find((x) => x.qn === currentQn);
    const original = currentPlatform === "douyu" ? currentQn === 0 : currentQn === 10000;
    btn.textContent = cur ? cur.desc : (original ? "原画" : "画质");
    menu.innerHTML = qualities.map((it) =>
      '<button type="button" data-qn="' + it.qn + '" class="' + (it.qn === currentQn ? "active" : "") + '">' +
      esc(it.desc) + "</button>"
    ).join("");
  }

  function renderLineMenu() {
    const btn = q("blive-line-btn");
    const menu = q("blive-line-menu");
    if (!btn || !menu) return;
    if (currentPlatform === "douyu") {
      const list = douyuCdns.length ? douyuCdns : [{ cdn: "", name: "默认线路" }];
      const cur = list.find((c) => c.cdn === currentCdn) || list[0];
      btn.textContent = cur ? cur.name : "默认线路";
      menu.innerHTML = list.map((c) =>
        '<button type="button" data-cdn="' + esc(c.cdn) + '" class="' + (c.cdn === currentCdn ? "active" : "") + '">' +
        esc(c.name) + "</button>"
      ).join("");
      return;
    }
    btn.textContent = "线路 " + (currentLine + 1);
    const count = Math.max(1, linesCount);
    let html = "";
    for (let i = 0; i < count; i++) {
      html += '<button type="button" data-line="' + i + '" class="' + (i === currentLine ? "active" : "") + '">线路 ' + (i + 1) + "</button>";
    }
    menu.innerHTML = html;
  }

  function clearDanmakuQueue() {
    dmQueue = [];
    dmTracks = [];
    clearTimeout(dmPumpTimer);
    dmPumpTimer = null;
  }

  let dmMeasureCtx = null;
  let dmMeasureFont = "";
  function measureLiveDmWidth(text, isSelf) {
    const s = String(text || "");
    const rootScale = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--font-scale")) || 1;
    const px = window.innerWidth <= 820 ? 15 : Math.max(12, Math.round(19 * rootScale));
    let w = 0;
    try {
      if (!dmMeasureCtx) {
        const cv = document.createElement("canvas");
        dmMeasureCtx = cv.getContext("2d");
      }
      if (dmMeasureCtx) {
        const f = "600 " + px + "px sans-serif";
        if (dmMeasureFont !== f) {
          dmMeasureCtx.font = f;
          dmMeasureFont = f;
        }
        w = dmMeasureCtx.measureText(s).width;
      }
    } catch (e) {}
    if (!w) w = s.length * px * 0.9;
    return Math.ceil(w) + (isSelf ? 24 : 8);
  }

  function tryEmitScreenDanmaku(item) {
    if (dmMode === "off") return true;
    const layer = q("blive-dm-layer");
    if (!layer || !layer.clientWidth || !layer.clientHeight) return true;
    const maxCount = dmMode === "full" ? 75 : 40;
    if (layer.childElementCount >= maxCount) return false;

    const W = layer.clientWidth;
    const H = layer.clientHeight;
    const rowH = window.innerWidth <= 820 ? 26 : 32;
    const usableH = dmMode === "half"
      ? Math.max(rowH * 2, H * 0.48)
      : Math.max(rowH * 3, H - 60);
    const rows = Math.max(2, Math.floor(usableH / rowH));

    // 使用离屏 Canvas 估算宽度并提前挑选轨道, 彻底避免发射弹幕时触发强制同步回流
    const txt = item.type === "sc" ? ("[SC ¥" + (item.price || 0) + "] " + item.text) : item.text;
    const w = measureLiveDmWidth(txt, !!item.self);

    // 同一屏幕宽度下采用恒定匀速 speed (px/s), 从根源杜绝快慢弹幕半路追尾
    const speed = Math.max(105, Math.min(185, (W + 180) / 7.5));
    const gap = window.innerWidth <= 820 ? 24 : 36;
    const now = performance.now();

    let picked = -1;
    for (let r = 0; r < rows; r++) {
      const prev = dmTracks[r];
      if (!prev) { picked = r; break; }
      const elapsedSec = (now - prev.startAt) / 1000;
      // 条件 1: 上一条尾部必须已完全离开右边界并拉开安全间距 gap
      if (elapsedSec * prev.speed < prev.width + gap) continue;
      // 条件 2: 即使窗口尺寸变化导致速度微变, 新弹幕头部也不得在左边界前追上上一条尾部
      const prevTailRemain = (W + prev.width) / prev.speed - elapsedSec;
      const newHeadReach = W / speed;
      if (newHeadReach + 0.15 < prevTailRemain) continue;
      picked = r;
      break;
    }

    if (picked < 0) {
      // 所有轨道均被占用: 拒绝硬塞重叠, 交回队列等待空轨
      return false;
    }

    const dist = W + w + 28;
    const dur = dist / speed;
    dmTracks[picked] = {
      startAt: now,
      width: w,
      speed,
      endAt: now + dur * 1000,
    };

    const span = document.createElement("span");
    span.className = "blive-dm-item moving" + (item.self ? " self" : "");
    span.textContent = txt;
    span.style.color = item.self ? "#ffffff" : (item.color || "#ffffff");
    span.style.top = (8 + picked * rowH) + "px";
    span.style.setProperty("--blive-dm-dist", dist + "px");
    span.style.animationDuration = dur.toFixed(2) + "s";
    span.onanimationend = () => span.remove();
    layer.appendChild(span);
    return true;
  }

  function pumpDanmakuQueue() {
    dmPumpTimer = null;
    if (dmMode === "off" || !dmQueue.length) return;
    const now = performance.now();
    // 丢弃积压超过 2.6 秒的过时弹幕, 保持直播实时性且永不堆叠
    while (dmQueue.length && now - dmQueue[0].enqueuedAt > 2600) {
      dmQueue.shift();
    }
    if (!dmQueue.length) return;
    const head = dmQueue[0];
    if (head.emitAt > now) {
      dmPumpTimer = setTimeout(pumpDanmakuQueue, Math.max(25, head.emitAt - now));
      return;
    }
    if (tryEmitScreenDanmaku(head.item)) {
      dmQueue.shift();
      if (dmQueue.length) {
        const nextDelay = Math.max(30, dmQueue[0].emitAt - performance.now());
        dmPumpTimer = setTimeout(pumpDanmakuQueue, nextDelay);
      }
    } else {
      // 当前所有轨道已满, 140ms 后再试
      dmPumpTimer = setTimeout(pumpDanmakuQueue, 140);
    }
  }

  function enqueueScreenDanmaku(items) {
    if (dmMode === "off" || !items || !items.length) return;
    const now = performance.now();
    // 1 秒轮询批次内均匀错峰释放, 避免同一毫秒齐发排成一堵墙
    const step = Math.max(45, Math.min(180, Math.floor(880 / items.length)));
    items.forEach((it, idx) => {
      dmQueue.push({
        item: it,
        enqueuedAt: now,
        emitAt: now + idx * step,
      });
    });
    if (dmQueue.length > 36) {
      dmQueue = dmQueue.slice(-36);
    }
    if (!dmPumpTimer) pumpDanmakuQueue();
  }

  function appendChatItems(items) {
    const list = q("blive-chat-list");
    if (!list || !items || !items.length) return;
    const atBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 60;
    const frag = document.createDocumentFragment();
    const screenBatch = [];
    for (const it of items) {
      const div = document.createElement("div");
      if (it.type === "sc") {
        div.className = "blive-chat-sc";
        div.innerHTML =
          '<div class="blive-chat-sc-head"><span>' + esc(it.user || "观众") + "</span><span>¥" + esc(it.price || 0) + "</span></div>" +
          '<div class="blive-chat-text">' + esc(it.text) + "</div>";
      } else {
        div.className = "blive-chat-row" + (it.self ? " self" : "");
        // 自己的弹幕靠右对齐, 昵称放在文字右侧
        div.innerHTML = it.self
          ? '<span class="blive-chat-text">' + esc(it.text) + "</span>" +
            '<span class="blive-chat-user">' + esc(it.user || "我") + "</span>"
          : '<span class="blive-chat-user">' + esc(it.user || "观众") + "</span>" +
            '<span class="blive-chat-text">' + esc(it.text) + "</span>";
      }
      frag.appendChild(div);
      if (!it.history) screenBatch.push(it);
    }
    list.appendChild(frag);
    if (screenBatch.length) enqueueScreenDanmaku(screenBatch);
    while (list.childElementCount > 180) {
      list.firstElementChild.remove();
    }
    if (atBottom) list.scrollTop = list.scrollHeight;
  }

  function updateOnlineUi(online, watchedText) {
    if (!currentRoom) return;
    if (online > 0) currentRoom.online = online;
    if (watchedText) currentRoom.watched_text = watchedText;
    const parts = [];
    if (currentRoom.fans) parts.push("粉丝 " + fmtNum(currentRoom.fans));
    if (currentRoom.area_name) parts.push(currentRoom.area_name);
    if (currentRoom.watched_text) parts.push(currentRoom.watched_text);
    else if (currentRoom.online) parts.push("人气 " + fmtNum(currentRoom.online));
    parts.push("房间号 " + currentRoom.room_id);
    const text = parts.join(" · ");
    const sub = q("blive-sub");
    if (sub) sub.textContent = text;
    const msub = q("blive-mob-sub");
    if (msub) msub.textContent = text;
  }

  function updateFollowBtn() {
    if (!currentRoom) return;
    const on = !!currentRoom.followed;
    [q("blive-follow"), q("blive-mob-follow")].forEach((btn) => {
      if (!btn) return;
      btn.classList.toggle("followed", on);
      btn.textContent = on ? "已关注" : "+ 关注";
    });
  }

  function startDanmakuPoll(roomId, platform) {
    stopDanmakuPoll(false);
    dmSeq = 0;
    const pref = apiPrefix(platform);
    const room = currentRoom;
    let lastNotice = "";
    const poll = async () => {
      if (currentRoom !== room) return;
      try {
        const j = await apiGet(pref + "/danmaku?room_id=" + encodeURIComponent(roomId) + "&since=" + dmSeq);
        if (currentRoom !== room) return;
        const st = q("blive-chat-state");
        if (platform === "douyu") {
          const notice = j?.notice || j?.error || "";
          if (notice && notice !== lastNotice && isOpen()) showToast(notice);
          lastNotice = notice;
          st.title = notice;
          if (notice) st.textContent = notice;
        }
        if (j && j.ok) {
          dmSeq = Number(j.seq) || dmSeq;
          if (st && !lastNotice) {
            if (j.connected || j.state === "connected") st.textContent = "弹幕已连接";
            else if (j.state === "reconnecting") st.textContent = "重连中…";
            else st.textContent = "连接中…";
          }
          if (j.items && j.items.length) appendChatItems(j.items);
          if (j.online || j.watched_text) updateOnlineUi(j.online, j.watched_text);
          if (j.live_ended) setTip("主播已下播", true);
        }
      } catch (e) {}
      if (currentRoom === room) {
        dmTimer = setTimeout(poll, 1000);
      }
    };
    poll();
  }

  function stopDanmakuPoll(notifyClose) {
    clearTimeout(dmTimer);
    dmTimer = null;
    if (notifyClose && currentRoom && currentRoom.room_id) {
      apiGet(apiPrefix(currentPlatform) + "/danmaku/close?room_id=" + encodeURIComponent(currentRoom.room_id)).catch(() => {});
    }
  }

  function startStream(forceRefresh) {
    if (!currentRoom) return;
    if (!currentRoom.infoReady) return loadLiveInfo(currentRoom);
    if (engine) {
      engine.destroy();
      engine = null;
    }
    const video = q("blive-video");
    const isMobileEnv = !!(window.MHNative || window.innerWidth <= 820);
    if (isMobileEnv) {
      // 移动端使用系统媒体音量控制, 确保 <video> 自身满音量且非静音
      video.volume = 1;
      video.muted = false;
    } else {
      const rawVol = localStorage.getItem("mh_live_vol");
      const savedVol = (rawVol === null || rawVol === "") ? 1 : Number(rawVol);
      video.volume = (Number.isFinite(savedVol) && savedVol > 0) ? Math.min(1, savedVol) : 1;
      video.muted = localStorage.getItem("mh_live_muted") === "1";
    }
    updateVolumeUi();

    const commonCallbacks = {
      wantPlay: currentRoom.wantPlay,
      fromWatchRoom: watchRoomMode,
      onMeta(meta) {
        if (meta.current_qn != null) currentQn = Number(meta.current_qn);
        else if (currentPlatform === "douyu") currentQn = null;
        if (currentPlatform === "douyu") {
          q("blive-qn-btn").title = [meta.account_source, meta.quality_notice].filter(Boolean).join(" · ");
          if (meta.quality_notice && !engine.retryCount && isOpen()) showHud(meta.quality_notice, 4000);
        }
        if (Array.isArray(meta.qualities) && meta.qualities.length) qualities = meta.qualities;
        if (typeof meta.line === "number") currentLine = meta.line;
        if (meta.lines_count) linesCount = meta.lines_count;
        if (Array.isArray(meta.cdns) && meta.cdns.length) douyuCdns = meta.cdns;
        if (typeof meta.current_cdn === "string") currentCdn = meta.current_cdn;
        renderQualityMenu();
        renderLineMenu();
        reportLiveParams();
      },
      onStatus(text) {
        if (text === "点击画面开始播放") {
          setTip(text, false);
          q("blive-tip")?.classList.add("interactive");
        } else {
          setTip(text, false);
        }
      },
      onError(err) {
        setTip(err || "直播流加载失败", true);
      },
    };

    if (currentPlatform === "douyu") {
      engine = new FlvMpegtsEngine(Object.assign({
        video,
        roomId: currentRoom.room_id,
        qn: currentQn,
        cdn: currentCdn,
        watchRoomSession,
      }, commonCallbacks));
      engine.start();
    } else {
      engine = new Fmp4HlsMseEngine(Object.assign({
        video,
        roomId: currentRoom.room_id,
        qn: currentQn,
        line: currentLine,
        watchRoomSession,
      }, commonCallbacks));
      engine.start(forceRefresh);
    }
  }

  function bindOverlayEvents(el) {
    const video = q("blive-video");
    const stage = q("blive-stage");

    q("blive-min")?.addEventListener("click", () => minimizeRoom());
    q("blive-close").addEventListener("click", () => closeRoom(false));
    q("watch-room-open-live")?.addEventListener("click", (e) => {
      e.stopPropagation();
      window.WatchRoom?.openChat?.();
    });
    q("watch-room-open-live-fs")?.addEventListener("click", (e) => {
      e.stopPropagation();
      window.WatchRoom?.openChat?.();
    });
    q("blive-chat-toggle")?.addEventListener("click", () => {
      chatVisible = !chatVisible;
      q("blive-chat-panel")?.classList.toggle("hidden", !chatVisible);
      q("blive-chat-toggle")?.classList.toggle("active", chatVisible);
    });
    q("blive-fs-back").addEventListener("click", () => setFullscreen(false));
    q("blive-retry").addEventListener("click", (e) => {
      e.stopPropagation();
      startStream(true);
    });
    q("blive-tip").addEventListener("click", () => {
      if (video.paused && engine && engine.started) {
        engine.autoBlocked = false;
        video.play().then(() => setTip("", false)).catch(() => {});
      }
    });

    q("blive-pp").addEventListener("click", (e) => {
      e.stopPropagation();
      togglePlay();
      showControls(true);
    });
    video.addEventListener("playing", () => {
      if (engine) engine.autoBlocked = false;
      // 首次真正开始播放才记入本机历史，暂停恢复、换线和自动重连不重复写入。
      if (currentPlatform === "douyu" && engine && currentRoom && !currentRoom.historyRecorded) {
        currentRoom.historyRecorded = true;
        window.MusicHubPlayer?.recordDouyuHistory?.(currentRoom);
      }
    });
    video.addEventListener("play", () => {
      if (window.MHNative || window.innerWidth <= 820) {
        video.muted = false;
        video.volume = 1;
      }
      q("blive-pp").innerHTML = IC.pause;
      setTip("", false);
      pushNativeMedia(true);
      syncPlayerBar();
    });
    video.addEventListener("pause", () => {
      q("blive-pp").innerHTML = IC.play;
      pushNativeMedia(false);
      syncPlayerBar();
    });

    q("blive-reload").addEventListener("click", (e) => {
      e.stopPropagation();
      showHud("正在刷新直播流…");
      startStream(true);
    });

    q("blive-mute").addEventListener("click", (e) => {
      e.stopPropagation();
      video.muted = !video.muted;
      localStorage.setItem("mh_live_muted", video.muted ? "1" : "0");
      updateVolumeUi();
    });
    q("blive-vol").addEventListener("input", (e) => {
      e.stopPropagation();
      const val = Number(e.target.value);
      video.volume = val;
      video.muted = val <= 0.001;
      localStorage.setItem("mh_live_vol", String(val));
      localStorage.setItem("mh_live_muted", video.muted ? "1" : "0");
      updateVolumeUi();
    });

    q("blive-qn-btn").addEventListener("click", (e) => {
      e.stopPropagation();
      const m = q("blive-qn-menu");
      const wasHidden = m.classList.contains("hidden");
      closePopMenus();
      if (wasHidden) m.classList.remove("hidden");
      showControls(true);
    });
    q("blive-qn-menu").addEventListener("click", (e) => {
      const b = e.target.closest("button[data-qn]");
      if (!b) return;
      e.stopPropagation();
      const nextQn = Number(b.dataset.qn);
      closePopMenus();
      if (watchRoomMode && window.WatchRoom?.active && !window.WatchRoom.canControl?.()) {
        showToast("清晰度由房主决定");
        return;
      }
      if (Number.isFinite(nextQn) && nextQn !== currentQn) {
        currentQn = nextQn;
        localStorage.setItem(currentPlatform === "douyu" ? "mh_douyu_qn" : "mh_live_qn", String(currentQn));
        renderQualityMenu();
        showHud("切换画质: " + b.textContent);
        reportLiveParams();
        startStream(true);
      }
    });

    q("blive-line-btn").addEventListener("click", (e) => {
      e.stopPropagation();
      const m = q("blive-line-menu");
      const wasHidden = m.classList.contains("hidden");
      closePopMenus();
      if (wasHidden) m.classList.remove("hidden");
      showControls(true);
    });
    q("blive-line-menu").addEventListener("click", (e) => {
      const b = e.target.closest("button[data-line], button[data-cdn]");
      if (!b) return;
      e.stopPropagation();
      closePopMenus();
      if (watchRoomMode && window.WatchRoom?.active && !window.WatchRoom.canControl?.()) {
        showToast("线路由房主决定");
        return;
      }
      if (currentPlatform === "douyu" && b.hasAttribute("data-cdn")) {
        const nextCdn = b.dataset.cdn || "";
        if (nextCdn !== currentCdn || nextCdn !== selectedCdn) {
          currentCdn = nextCdn;
          selectedCdn = nextCdn;
          renderLineMenu();
          showHud("切换至 " + b.textContent);
          reportLiveParams();
          startStream(true);
        }
        return;
      }
      const nextLine = Number(b.dataset.line);
      if (Number.isFinite(nextLine) && nextLine !== currentLine) {
        currentLine = nextLine;
        renderLineMenu();
        showHud("切换至线路 " + (currentLine + 1));
        reportLiveParams();
        startStream(false);
      }
    });

    q("blive-dm-btn").addEventListener("click", (e) => {
      e.stopPropagation();
      const m = q("blive-dm-menu");
      const wasHidden = m.classList.contains("hidden");
      closePopMenus();
      if (wasHidden) m.classList.remove("hidden");
      showControls(true);
    });
    q("blive-dm-menu").addEventListener("click", (e) => {
      const b = e.target.closest("button[data-dm-mode]");
      if (!b) return;
      e.stopPropagation();
      const next = b.dataset.dmMode;
      closePopMenus();
      if (next === "full" || next === "half" || next === "off") {
        dmMode = next;
        localStorage.setItem("mh_live_dm_mode", dmMode);
        localStorage.setItem("mh_live_dm", dmMode === "off" ? "0" : "1");
        updateDmButton();
        showHud(dmMode === "full" ? "弹幕：全屏显示" : (dmMode === "half" ? "弹幕：半屏显示" : "已关闭弹幕"));
      }
    });

    q("blive-fs-btn").addEventListener("click", (e) => {
      e.stopPropagation();
      setFullscreen(!fullscreen);
    });

    document.addEventListener("fullscreenchange", () => {
      if (!document.fullscreenElement && fullscreen && !window.MHNative) {
        fullscreen = false;
        overlayEl.classList.remove("blive-fullscreen");
        const fsBtn = q("blive-fs-btn");
        if (fsBtn) fsBtn.innerHTML = IC.fs;
      }
    });

    // 分享
    q("blive-share").addEventListener("click", () => {
      if (!currentRoom) return;
      const defaultUrl = (currentPlatform === "douyu" ? "https://www.douyu.com/" : "https://live.bilibili.com/") + currentRoom.room_id;
      const url = currentRoom.url || defaultUrl;
      const platName = currentPlatform === "douyu" ? "斗鱼直播" : "B站直播";
      const text = "【" + (currentRoom.title || platName) + "】 " + url;
      if (window.MHNative && window.MHNative.shareText) {
        try { window.MHNative.shareText(currentRoom.title || platName, text); return; } catch (e) {}
      }
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(() => showToast("已复制直播间链接")).catch(() => showToast(url));
      } else {
        showToast(url);
      }
    });

    // 关注/取消关注主播(桌面端 + 移动端同步)
    const onFollowClick = async () => {
      if (!currentRoom || !currentRoom.uid) return;
      const next = currentRoom.followed ? 0 : 1;
      try {
        const j = await apiPost("/api/bili/follow", { mid: currentRoom.uid, follow: next });
        if (j && j.ok) {
          currentRoom.followed = !!next;
          updateFollowBtn();
          showToast(next ? "已关注主播" : "已取消关注");
        } else {
          showToast((j && j.error) || "操作失败，请先登录 B 站账号");
        }
      } catch (e) {
        showToast("关注操作失败");
      }
    };
    q("blive-follow")?.addEventListener("click", onFollowClick);
    q("blive-mob-follow")?.addEventListener("click", onFollowClick);

    // 发送弹幕
    q("blive-chat-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!currentRoom) return;
      const inp = q("blive-chat-input");
      const btn = q("blive-chat-send");
      const notice = q("blive-chat-notice");
      const room = currentRoom;
      const text = (inp.value || "").trim();
      if (!text || btn.disabled) return;
      const report = (message) => {
        if (currentRoom !== room) return;
        if (room.platform === "douyu") notice.textContent = message;
        if (isOpen()) showToast(message);
      };
      if (room.nextSendAt > Date.now()) {
        report("斗鱼发言冷却中，请 " + Math.ceil((room.nextSendAt - Date.now()) / 1000) + " 秒后再试");
        return;
      }
      notice.textContent = "";
      btn.disabled = true;
      try {
        const j = await apiPost(apiPrefix(room.platform) + "/send_dm", { room_id: room.room_id, text });
        if (currentRoom !== room) return;
        if (room.platform === "douyu" && j?.cooldown > 0) room.nextSendAt = Date.now() + j.cooldown * 1000;
        if (j && j.ok) {
          if (inp.value.trim() === text) inp.value = "";
          if (isOpen()) showToast("弹幕已发送");
        } else {
          const reason = j?.error || "弹幕发送失败";
          report(j?.restricted ? "斗鱼弹幕发送受限 · " + reason : reason);
        }
      } catch (err) {
        report("未收到弹幕发送结果，请检查连接");
      } finally {
        if (currentRoom === room) btn.disabled = false;
      }
    });

    // 桌面鼠标悬停/点击与移动端触控手势 (隔离触控后浏览器合成的 mousemove/click，确保点击后按钮常驻 4s)
    let lastTouchAt = 0;
    let lastMouseX = -1;
    let lastMouseY = -1;
    let lastMouseClick = 0;
    let lastTap = 0;
    let tapTimer = null;
    let gesture = null;

    // 交互控制栏内任意按钮/滑块时自动刷新 4s 倒计时
    q("blive-controls")?.addEventListener("pointerdown", () => showControls(true), true);
    q("blive-controls")?.addEventListener("click", () => showControls(true), true);
    q("blive-fs-top")?.addEventListener("pointerdown", () => showControls(true), true);

    stage.addEventListener("pointermove", (e) => {
      if (e.pointerType === "touch" || Date.now() - lastTouchAt < 800) return;
      if (e.clientX === lastMouseX && e.clientY === lastMouseY) return;
      lastMouseX = e.clientX;
      lastMouseY = e.clientY;
      showControls(true);
    });
    stage.addEventListener("click", (e) => {
      if (e.pointerType === "touch" || Date.now() - lastTouchAt < 800) return;
      if (e.target.closest(".blive-controls, .blive-fs-top, .blive-retry-btn")) return;
      if (hasOpenPopMenu()) {
        closePopMenus();
        showControls(true);
        return;
      }
      const now = Date.now();
      if (now - lastMouseClick < 280) {
        lastMouseClick = 0;
        const wasPaused = video.paused;
        togglePlay();
        if (!watchRoomMode || window.WatchRoom?.canControl?.()) {
          showHud(wasPaused ? "继续播放" : "已暂停");
        }
      } else {
        lastMouseClick = now;
      }
      showControls(true);
    });
    stage.addEventListener("touchstart", (e) => {
      lastTouchAt = Date.now();
      if (e.target.closest(".blive-controls, .blive-fs-top")) {
        showControls(true);
        return;
      }
      if (e.target.closest(".blive-retry-btn")) return;
      if (e.touches.length !== 1) return;
      const t = e.touches[0];
      const rect = stage.getBoundingClientRect();
      gesture = {
        x0: t.clientX,
        y0: t.clientY,
        side: (t.clientX - rect.left) < rect.width / 2 ? "left" : "right",
        moved: false,
        wasHidden: !stage.classList.contains("ctl-show"),
        hadPopMenu: hasOpenPopMenu(),
        baseVol: window.MHNative?.getMediaVolume ? window.MHNative.getMediaVolume() : video.volume,
        baseBri: window.MHNative?.getScreenBrightness ? window.MHNative.getScreenBrightness() : 0.7,
      };
    }, { passive: true });
    stage.addEventListener("touchmove", (e) => {
      if (!gesture || e.touches.length !== 1) return;
      const t = e.touches[0];
      const dx = t.clientX - gesture.x0;
      const dy = gesture.y0 - t.clientY;
      if (!gesture.moved && Math.abs(dy) < 12) return;
      if (!gesture.moved && Math.abs(dx) > Math.abs(dy)) { gesture = null; return; }
      gesture.moved = true;
      const delta = dy / Math.max(180, stage.clientHeight);
      if (gesture.side === "left") {
        const val = Math.min(1, Math.max(0.05, gesture.baseBri + delta));
        if (window.MHNative?.setScreenBrightness) window.MHNative.setScreenBrightness(val);
        else video.style.filter = "brightness(" + (0.4 + val * 0.9).toFixed(2) + ")";
        showHud("亮度 " + Math.round(val * 100) + "%");
      } else {
        const val = Math.min(1, Math.max(0, gesture.baseVol + delta));
        if (window.MHNative?.setMediaVolume) window.MHNative.setMediaVolume(val);
        else { video.muted = false; video.volume = val; }
        showHud("音量 " + Math.round(val * 100) + "%");
      }
    }, { passive: true });
    stage.addEventListener("touchcancel", () => {
      lastTouchAt = Date.now();
      gesture = null;
    }, { passive: true });
    stage.addEventListener("touchend", (e) => {
      lastTouchAt = Date.now();
      if (!gesture) return;
      const wasMoved = gesture.moved;
      const wasHidden = gesture.wasHidden;
      const hadPopMenu = gesture.hadPopMenu;
      gesture = null;
      if (wasMoved) return;
      if (hadPopMenu) {
        closePopMenus();
        showControls(true);
        return;
      }
      closePopMenus();
      const now = Date.now();
      if (now - lastTap < 270) {
        clearTimeout(tapTimer);
        tapTimer = null;
        lastTap = 0;
        const wasPaused = video.paused;
        togglePlay();
        if (!watchRoomMode || window.WatchRoom?.canControl?.()) {
          showHud(wasPaused ? "继续播放" : "已暂停");
        }
      } else {
        lastTap = now;
        clearTimeout(tapTimer);
        tapTimer = setTimeout(() => {
          tapTimer = null;
          if (wasHidden) showControls(true);
          else hideControls();
        }, 280);
      }
    }, { passive: true });

    // Esc 退出全屏或收起直播间(后台保持播放)
    document.addEventListener("keydown", (e) => {
      if (!isOpen()) return;
      if (e.key === "Escape") {
        if (fullscreen) setFullscreen(false);
        else minimizeRoom();
      }
    });
  }

  const PB_ICON_PLAY = '<svg viewBox="0 0 48 48" fill="currentColor"><path d="M16 10.5v27c0 1.2 1.3 1.9 2.3 1.3l20.6-13.5c1-.6 1-2 0-2.6L18.3 9.2c-1-.6-2.3.1-2.3 1.3z"/></svg>';
  const PB_ICON_PAUSE = '<svg viewBox="0 0 48 48" fill="currentColor"><rect x="13" y="10" width="7" height="28" rx="2"/><rect x="28" y="10" width="7" height="28" rx="2"/></svg>';

  function syncPlayerBar() {
    if (!currentRoom) return;
    const video = q("blive-video");
    const playing = !!(video && !video.paused);
    const platLabel = currentRoom.platform === "douyu" ? "斗鱼直播" : "B站直播";
    const title = currentRoom.title || ("直播间 " + currentRoom.room_id);
    const subParts = [];
    if (currentRoom.uname) subParts.push(currentRoom.uname);
    if (currentRoom.area_name) subParts.push(currentRoom.area_name);
    subParts.push(platLabel);
    const artistLine = subParts.join(" · ");
    const cov = imgProxy(currentRoom.cover || currentRoom.face);
    const statusText = "●";

    // 桌面端底部播放条 (#playerbar)
    const pb = document.getElementById("playerbar");
    if (pb) {
      pb.classList.add("live-mode");
      pb.classList.toggle("live-paused", !playing);
      const tEl = document.getElementById("pb-title");
      const aEl = document.getElementById("pb-artist");
      const cEl = document.getElementById("pb-cover");
      const curEl = document.getElementById("t-cur");
      const durEl = document.getElementById("t-dur");
      const fillEl = document.getElementById("seek-fill");
      const playBtn = document.getElementById("btn-play");
      if (tEl) tEl.textContent = title;
      if (aEl) aEl.textContent = artistLine;
      if (cEl) cEl.innerHTML = cov ? '<img src="' + esc(cov) + '" alt="">' : "<span>LIVE</span>";
      if (curEl) curEl.textContent = statusText;
      if (durEl) durEl.textContent = "LIVE";
      if (fillEl) fillEl.style.width = "100%";
      if (playBtn) playBtn.innerHTML = playing ? PB_ICON_PAUSE : PB_ICON_PLAY;
    }

    // 移动端底部播放条 (#player)
    const mp = document.getElementById("player");
    if (mp) {
      mp.classList.remove("hidden");
      mp.classList.add("live-mode");
      mp.classList.toggle("live-paused", !playing);
      const tEl = document.getElementById("ptitle");
      const aEl = document.getElementById("partist");
      const cEl = document.getElementById("pcover");
      const curEl = document.getElementById("ptcur");
      const durEl = document.getElementById("ptdur");
      const fillEl = document.getElementById("pfill");
      const togBtn = document.getElementById("ptoggle");
      if (tEl) tEl.textContent = title;
      if (aEl) aEl.textContent = artistLine;
      if (cEl) cEl.innerHTML = cov ? '<img src="' + esc(cov) + '" alt="">' : "LIVE";
      if (curEl) curEl.textContent = statusText;
      if (durEl) durEl.textContent = "LIVE";
      if (fillEl) fillEl.style.width = "100%";
      if (togBtn) togBtn.textContent = playing ? "❚❚" : "▶";
    }
  }

  function clearPlayerBarLive(restoreMusic) {
    const pb = document.getElementById("playerbar");
    if (pb) pb.classList.remove("live-mode", "live-paused");
    const mp = document.getElementById("player");
    if (mp) mp.classList.remove("live-mode", "live-paused");
    if (restoreMusic && window.MusicHubPlayer?.restorePlayerBar) {
      try { window.MusicHubPlayer.restorePlayerBar(); } catch (e) {}
    }
  }

  function togglePlay() {
    if (!currentRoom) return false;
    const video = q("blive-video");
    if (!video) return false;
    const wantPlay = currentRoom.retryNow || engine?.retryNow ? !currentRoom.wantPlay : video.paused;
    const localToggle = () => {
      currentRoom.wantPlay = wantPlay;
      if (engine) {
        engine.wantPlay = wantPlay;
        engine.autoBlocked = false;
      }
      if (wantPlay) {
        if (currentRoom.retryNow || engine?.retryNow) return recoverConnection();
        catchUpLive(video);
        video.play().catch(() => {});
      } else {
        video.pause();
      }
    };
    if (watchRoomMode && window.WatchRoom?.active) {
      window.WatchRoom.intent(wantPlay ? "play" : "pause", {}, localToggle);
      return true;
    }
    localToggle();
    return true;
  }

  function roomToFeedSong(room) {
    const plat = (room && room.platform === "douyu") ? "douyu" : "bilibili";
    const rid = Number((room && (room.room_id || room.roomid)) || 0);
    return {
      source: plat === "douyu" ? "douyu" : "bilibili",
      id: (plat === "douyu" ? "douyu_live:" : "live:") + rid,
      title: (room && room.title) || ("直播间 " + rid),
      artist: (room && room.uname) || (plat === "douyu" ? "斗鱼直播" : "哔哩哔哩直播"),
      album: (room && room.area_name) || (plat === "douyu" ? "斗鱼直播" : "哔哩哔哩直播"),
      duration: 0,
      cover: (room && room.cover) || "",
      extra: {
        live: true,
        platform: plat,
        room_id: rid,
        uid: Number((room && room.uid) || 0),
        face: (room && room.face) || "",
        area_name: (room && room.area_name) || "",
        online: Number((room && room.online) || 0),
      },
    };
  }

  function songToRoomSeed(song) {
    const ex = (song && song.extra) || {};
    const sid = String((song && song.id) || "");
    const plat = ex.platform || (song?.source === "douyu" || sid.startsWith("douyu_live:") ? "douyu" : "bilibili");
    const rawId = String(ex.room_id || sid).replace(/^(?:douyu_live|live):/, "");
    return {
      platform: plat,
      room_id: Number(rawId || 0),
      uid: Number(ex.uid || 0),
      title: (song && song.title) || ("直播间 " + rawId),
      uname: (song && song.artist) || "",
      face: ex.face || "",
      cover: (song && song.cover) || "",
      area_name: ex.area_name || (song && song.album) || "",
      online: Number(ex.online || 0),
      live_status: 1,
    };
  }

  function isLiveFeedSong(song) {
    return !!(song && (
      song.extra?.live === true ||
      song.source === "bilibili_live" ||
      song.source === "douyu_live" ||
      String(song.id || "").startsWith("live:") ||
      String(song.id || "").startsWith("douyu_live:")
    ));
  }

  function syncRoomToFeedList(room, roomList) {
    if (!room || !window.MusicHubPlayer?.enterLiveFeed) return;
    const targetSong = roomToFeedSong(room);
    const listSrc = Array.isArray(roomList) && roomList.length
      ? roomList
      : (dirState.rooms && dirState.rooms.length && dirState.platform === (room.platform || "bilibili")
        ? dirState.rooms
        : [room]);
    const songs = listSrc.map(roomToFeedSong);
    window.MusicHubPlayer.enterLiveFeed(targetSong, songs);
  }

  function uploadNativeArtwork(rev, url) {
    if (!window.MHNative || typeof window.MHNative.setMediaArtwork !== "function" || !url) return;
    if (lastArtworkRev === rev && lastArtworkUrl === url) return;
    lastArtworkRev = rev;
    lastArtworkUrl = url;
    const img = new Image();
    img.decoding = "async";
    if (/^https?:\/\//i.test(url)) {
      try {
        if (new URL(url, location.href).origin !== location.origin) img.crossOrigin = "anonymous";
      } catch (e) {}
    }
    img.onload = () => {
      if (rev !== mediaRev || !currentRoom) return;
      try {
        const w0 = img.naturalWidth || img.width || 256;
        const h0 = img.naturalHeight || img.height || 256;
        const scale = Math.min(1, 256 / Math.max(w0, h0));
        const w = Math.max(1, Math.min(256, Math.round(w0 * scale)));
        const h = Math.max(1, Math.min(256, Math.round(h0 * scale)));
        const cv = document.createElement("canvas");
        cv.width = w;
        cv.height = h;
        const ctx = cv.getContext("2d");
        ctx.drawImage(img, 0, 0, w, h);
        const dataUrl = cv.toDataURL("image/jpeg", 0.85);
        const b64 = dataUrl.slice(dataUrl.indexOf(",") + 1);
        if (b64 && b64.length <= 180000) {
          window.MHNative.setMediaArtwork(rev, b64);
        }
      } catch (e) {}
    };
    img.onerror = () => {
      if (lastArtworkRev === rev && lastArtworkUrl === url) lastArtworkUrl = "";
    };
    img.src = url;
  }

  function pushNativeMedia(playing) {
    if (!currentRoom) return;
    const isDouyu = currentRoom.platform === "douyu";
    const platLabel = isDouyu ? "斗鱼直播" : "哔哩哔哩直播";
    const title = currentRoom.title || platLabel;
    const artist = currentRoom.uname || (isDouyu ? "斗鱼直播" : "B站直播");
    const cov = imgProxy(currentRoom.cover || currentRoom.face);
    if (window.MHNative && window.MHNative.updateMedia) {
      try {
        window.MHNative.updateMedia(title, artist, !!playing, 0, 0, mediaRev);
      } catch (e) {}
      uploadNativeArtwork(mediaRev, cov);
    }
    if (window.MusicHubMedia && typeof window.MusicHubMedia.setLive === "function") {
      try {
        window.MusicHubMedia.setLive({
          title,
          artist,
          album: currentRoom.area_name ? (currentRoom.area_name + " · " + platLabel) : platLabel,
          artwork: cov,
        }, !!playing);
      } catch (e) {}
    }
  }

  function pauseMainAudio() {
    const a = document.getElementById("audio");
    if (a && !a.paused) {
      try { a.pause(); } catch (e) {}
    }
    const bv = document.getElementById("bili-video");
    if (bv && !bv.paused) {
      try { bv.pause(); } catch (e) {}
    }
  }

  // 一起看: 房主把当前清晰度/线路回传给房间, 成员端据此本地取流(不共享流地址)
  function reportLiveParams() {
    if (!watchRoomMode || !onLiveParamsCb) return;
    try {
      onLiveParamsCb({ qn: currentQn, cdn: selectedCdn || "", line: currentLine || 0 });
    } catch (e) {}
  }

  // 一起看: 成员端收到房主下发的参数后, 用同一套参数本地重新取流
  function applyWatchParams(params) {
    if (!watchRoomMode || !currentRoom || !params) return false;
    let changed = false;
    if (params.qn != null && params.qn !== "" && Number.isFinite(Number(params.qn))) {
      const qn = Number(params.qn);
      if (qn !== Number(currentQn)) { currentQn = qn; changed = true; }
    }
    if (typeof params.cdn === "string") {
      if (params.cdn) {
        if (params.cdn !== selectedCdn || params.cdn !== (currentCdn || "")) {
          selectedCdn = params.cdn;
          currentCdn = params.cdn;
          changed = true;
        }
      } else if (selectedCdn) {
        selectedCdn = "";
        currentCdn = "";
        changed = true;
      }
    }
    const line = Number(params.line);
    if (Number.isFinite(line) && line !== (currentLine || 0)) {
      currentLine = line;
      changed = true;
    }
    if (!changed) return true;
    renderQualityMenu();
    renderLineMenu();
    if (engine) startStream(true);
    return true;
  }

  async function openRoom(roomOrId, opts) {
    opts = opts || {};
    const platform = (opts.platform || (typeof roomOrId === "object" && roomOrId && roomOrId.platform) || "bilibili");
    const rid = typeof roomOrId === "object" && roomOrId ? Number(roomOrId.room_id || roomOrId.roomid) : parseRoomInput(roomOrId, platform);
    if (!rid) {
      showToast(platform === "douyu" ? "请输入有效的斗鱼直播间号或链接" : "请输入有效的 B 站直播间号或链接");
      return;
    }
    const pref = apiPrefix(platform);
    // 处于一起看房间中时, 点击直播间或输入房间号直达自动同步给全房成员
    if (!opts.fromWatchRoom && window.WatchRoom && window.WatchRoom.active && window.WatchRoom.selectLive) {
      if (currentRoom && currentRoom.room_id === rid && currentPlatform === platform) {
        if (!opts.fromFeed) expand();
        return;
      }
      if (!window.WatchRoom.canControl()) {
        showToast("房主已限制成员操作");
        return;
      }
      let seedObj = (typeof roomOrId === "object" && roomOrId) ? Object.assign({ platform }, roomOrId) : { platform, room_id: rid };
      if (!seedObj.title || !seedObj.uname) {
        try {
          const info = await apiGet(pref + "/info?room_id=" + encodeURIComponent(rid));
          if (info && info.ok) seedObj = Object.assign({ platform }, info);
        } catch (e) {}
      }
      window.WatchRoom.selectLive(seedObj, !opts.fromFeed);
      return;
    }
    // 同一房间已处于后台收起态时直接展开, 不重连断流
    if (currentRoom && currentRoom.room_id === rid && currentPlatform === platform && engine && !engine.destroyed &&
        (!opts.watchRoomSession || opts.watchRoomSession === engine.watchRoomSession)) {
      watchRoomMode = !!opts.fromWatchRoom;
      engine.fromWatchRoom = watchRoomMode;
      watchRoomSession = opts.watchRoomSession || watchRoomSession;
      onLiveParamsCb = typeof opts.onLiveParams === "function" ? opts.onLiveParams : onLiveParamsCb;
      if (typeof opts.onClose === "function") onCloseCallback = opts.onClose;
      if (opts.qn != null || opts.cdn != null || opts.line != null) {
        applyWatchParams({ qn: opts.qn, cdn: opts.cdn, line: opts.line });
      }
      if (!opts.minimized) expand();
      return;
    }
    watchRoomMode = !!opts.fromWatchRoom;
    watchRoomSession = opts.watchRoomSession || "";
    // 一起看: 房主的清晰度/线路由 onLiveParams 回传, 成员端只负责按这些参数本地取流
    onLiveParamsCb = typeof opts.onLiveParams === "function" ? opts.onLiveParams : null;
    pauseMainAudio();
    onCloseCallback = opts && typeof opts.onClose === "function" ? opts.onClose : null;
    ensureOverlay();
    const inWatch = !!(window.WatchRoom && window.WatchRoom.active);
    q("watch-room-open-live")?.classList.toggle("hidden", !inWatch);
    q("watch-room-open-live-fs")?.classList.toggle("hidden", !inWatch);
    q("blive-close")?.classList.toggle("hidden", inWatch);
    closePopMenus();
    cancelLiveInfo();
    if (engine) { engine.destroy(); engine = null; }
    stopDanmakuPoll(true);

    currentPlatform = platform;
    q("blive-qn-btn").title = "";
    q("blive-hud").classList.remove("show");
    const isDouyu = platform === "douyu";
    const seedQn = (watchRoomMode && opts.qn != null && opts.qn !== "" && Number.isFinite(Number(opts.qn)))
      ? Number(opts.qn) : null;
    currentQn = seedQn != null
      ? seedQn
      : (isDouyu
        ? (Number(localStorage.getItem("mh_douyu_qn") || 0) || 0)
        : (Number(localStorage.getItem("mh_live_qn") || 10000) || 10000));
    mediaRev++;
    currentLine = (watchRoomMode && Number.isFinite(Number(opts.line))) ? Number(opts.line) : 0;
    selectedCdn = (watchRoomMode && typeof opts.cdn === "string") ? opts.cdn : "";
    currentCdn = selectedCdn;
    qualities = [];
    linesCount = 1;
    clearDanmakuQueue();
    douyuCdns = [];

    q("blive-follow")?.classList.toggle("hidden", isDouyu);
    q("blive-mob-follow")?.classList.toggle("hidden", isDouyu);
    q("blive-chat-form")?.classList.remove("hidden");
    const dmInp = q("blive-chat-input");
    dmInp.maxLength = isDouyu ? 50 : 30;
    dmInp.value = "";
    q("blive-chat-send").disabled = false;
    q("blive-chat-notice").textContent = "";
    q("blive-chat-state").title = "";

    const seed = (typeof roomOrId === "object" && roomOrId) ? roomOrId : { room_id: rid };
    currentRoom = {
      platform,
      wantPlay: opts.wantPlay !== false,
      infoAttempts: 0,
      room_id: rid,
      uid: Number(seed.uid) || 0,
      title: seed.title || ("直播间 " + rid),
      uname: seed.uname || "加载中…",
      face: seed.face || "",
      cover: seed.cover || "",
      online: Number(seed.online) || 0,
      watched_text: seed.watched_text || "",
      fans: 0,
      area_name: seed.area_name || "",
      live_status: seed.live_status != null ? Number(seed.live_status) : 1,
      followed: false,
      url: (isDouyu ? "https://www.douyu.com/" : "https://live.bilibili.com/") + rid,
    };

    q("blive-title").textContent = currentRoom.title;
    q("blive-fs-title").textContent = currentRoom.title;
    q("blive-uname").textContent = currentRoom.uname;
    if (q("blive-mob-uname")) q("blive-mob-uname").textContent = currentRoom.uname;
    const avSrc = imgProxy(currentRoom.face) || "";
    q("blive-avatar").src = avSrc;
    if (q("blive-mob-avatar")) q("blive-mob-avatar").src = avSrc;
    const bgEl = q("blive-bg");
    if (bgEl) {
      const bgCov = imgProxy(currentRoom.cover);
      bgEl.style.backgroundImage = bgCov ? ('url("' + bgCov + '")') : "";
    }
    q("blive-chat-list").innerHTML = "";
    q("blive-chat-state").textContent = "连接中…";
    q("blive-dm-layer").innerHTML = "";
    updateOnlineUi(currentRoom.online, currentRoom.watched_text);
    updateFollowBtn();
    updateDmButton();
    renderQualityMenu();
    renderLineMenu();

    // 复用桌面端 .lyric-overlay 的 body.lo-open 联动(隐藏底层主界面与播放条, 露出皮肤与玻璃背景, 不遮挡标题栏)
    const oldLo = document.getElementById("lyric-overlay");
    if (oldLo && !oldLo.classList.contains("hidden") && typeof window.closeLyric === "function") {
      try { window.closeLyric(); } catch (e) {}
    }
    if (opts.minimized) {
      overlayEl.classList.add("hidden");
    } else {
      document.body.classList.add("lo-open");
      overlayEl.classList.remove("hidden");
      showControls(true);
    }
    if (!opts.fromFeed) syncRoomToFeedList(currentRoom, opts.roomList);
    syncPlayerBar();
    pushNativeMedia(false);
    if (!opts.minimized && window.MHNative?.setBackAvailable) {
      try { window.MHNative.setBackAvailable(true); } catch (e) {}
    }

    return loadLiveInfo(currentRoom, opts.fromFeed);
  }

  function cancelLiveInfo() {
    if (!currentRoom) return;
    cancelRetry(currentRoom);
    currentRoom.infoAbort?.abort();
  }

  // 首次拉取房间信息就断网时，还没有直播引擎。单独重试，不重新展开页面或重复加入播放列表。
  async function loadLiveInfo(room, fromFeed = room.fromFeed) {
    cancelLiveInfo();
    room.fromFeed = fromFeed;
    const request = room.infoAbort = new AbortController();
    const {room_id: rid, platform} = room;
    const pref = apiPrefix(platform);
    const bgEl = q("blive-bg");
    setTip("正在获取直播间信息…", false);
    try {
      const infoUrl = pref + "/info?room_id=" + encodeURIComponent(rid) +
        (watchRoomSession ? "&watch_room_session=" + encodeURIComponent(watchRoomSession) : "");
      const info = await liveRequest(infoUrl, request.signal);
      if (request.signal.aborted || currentRoom !== room) return;
      if (info && info.ok) {
        currentRoom = Object.assign(currentRoom, info, { platform });
        room.infoReady = true;
        q("blive-title").textContent = currentRoom.title;
        q("blive-fs-title").textContent = currentRoom.title;
        const unameStr = currentRoom.uname || ("房间 " + currentRoom.room_id);
        q("blive-uname").textContent = unameStr;
        if (q("blive-mob-uname")) q("blive-mob-uname").textContent = unameStr;
        if (currentRoom.face) {
          const fSrc = imgProxy(currentRoom.face);
          q("blive-avatar").src = fSrc;
          if (q("blive-mob-avatar")) q("blive-mob-avatar").src = fSrc;
        }
        if (bgEl && currentRoom.cover) {
          bgEl.style.backgroundImage = 'url("' + imgProxy(currentRoom.cover) + '")';
        }
        const pill = q("blive-status-pill");
        const isLive = currentRoom.live_status === 1;
        pill.classList.toggle("off", !isLive);
        pill.lastElementChild.textContent = isLive ? "直播中" : (currentRoom.live_status === 2 ? "轮播中" : "未开播");
        updateOnlineUi(currentRoom.online, currentRoom.watched_text);
        updateFollowBtn();
        if (!fromFeed && window.MusicHubPlayer?.updateLiveFeedItem) {
          window.MusicHubPlayer.updateLiveFeedItem(roomToFeedSong(currentRoom));
        }
        syncPlayerBar();
        const v = q("blive-video");
        pushNativeMedia(v ? !v.paused : (currentRoom.live_status === 1));
      } else {
        const reason = info?.error || "获取直播间信息失败";
        if (info?.live_status === 0 || /房间号无效|房间不存在|直播间不存在/.test(reason)) {
          setTip(reason, true);
          return;
        }
        throw new Error(reason);
      }
    } catch (e) {
      if (currentRoom !== room || request.signal.aborted) return;
      setTip("获取直播间信息失败，正在重连…", true);
      scheduleRetry(room, () => loadLiveInfo(room), ++room.infoAttempts);
      return;
    }

    startDanmakuPoll(currentRoom.room_id, currentPlatform);
    if (currentRoom.live_status === 1) {
      startStream(false);
    } else {
      setTip(currentRoom.live_status === 2 ? "直播间当前为轮播状态" : "主播当前未开播", true);
    }
  }

  function recoverConnection() {
    if (!currentRoom?.wantPlay) return;
    if (currentRoom.retryNow) return currentRoom.retryNow();
    if (engine?.retryNow) return engine.retryNow();
    if (engine?.started && (engine.video.error || engine.video.ended)) startStream(true);
  }

  window.addEventListener?.("online", recoverConnection);
  document.addEventListener?.("visibilitychange", () => {
    if (!document.hidden) recoverConnection();
  });

  function setWatchPlaying(wantPlay) {
    if (!currentRoom || !overlayEl) return;
    const resumed = wantPlay && !currentRoom.wantPlay;
    currentRoom.wantPlay = !!wantPlay;
    if (engine) engine.wantPlay = wantPlay;
    if (resumed) recoverConnection();
    const video = q("blive-video");
    if (!video) return;
    if (!wantPlay) {
      if (!video.paused) {
        try { video.pause(); } catch (e) {}
      }
    } else if (video.paused && engine?.started && !engine.autoBlocked && !video.error && !video.ended) {
      catchUpLive(video);
      const active = engine;
      video.play().catch((e) => {
        if (engine === active && e.name === "NotAllowedError") {
          active.autoBlocked = true;
          active.onStatus("点击画面开始播放");
        }
      });
    }
    syncPlayerBar();
  }

  function minimizeRoom() {
    if (!overlayEl || overlayEl.classList.contains("hidden")) return false;
    if (fullscreen) setFullscreen(false);
    overlayEl.classList.add("hidden");
    const oldLo = document.getElementById("lyric-overlay");
    if (!oldLo || oldLo.classList.contains("hidden")) {
      document.body.classList.remove("lo-open");
    }
    syncPlayerBar();
    // 一起看房主收起播放器仍在分享直播。只有停止直播才通知房间清空播放状态。
    if (!watchRoomMode && onCloseCallback) {
      try { onCloseCallback(); } catch (e) {}
    }
    return true;
  }

  function expand() {
    if (!currentRoom || !overlayEl) return false;
    const oldLo = document.getElementById("lyric-overlay");
    if (oldLo && !oldLo.classList.contains("hidden") && typeof window.closeLyric === "function") {
      try { window.closeLyric(); } catch (e) {}
    }
    const inWatch = !!(window.WatchRoom && window.WatchRoom.active);
    q("watch-room-open-live")?.classList.toggle("hidden", !inWatch);
    q("watch-room-open-live-fs")?.classList.toggle("hidden", !inWatch);
    q("blive-close")?.classList.toggle("hidden", inWatch);
    document.body.classList.add("lo-open");
    overlayEl.classList.remove("hidden");
    showControls(true);
    syncPlayerBar();
    if (window.MHNative?.setBackAvailable) {
      try { window.MHNative.setBackAvailable(true); } catch (e) {}
    }
    return true;
  }

  function closeRoom(fromExternal) {
    cancelLiveInfo();
    const wasActive = !!currentRoom;
    if (!overlayEl && !wasActive) return false;
    if (fullscreen) setFullscreen(false);
    stopDanmakuPoll(true);
    clearDanmakuQueue();
    if (engine) {
      engine.destroy();
      engine = null;
    }
    pushNativeMedia(false);
    currentRoom = null;
    lastArtworkRev = -1;
    lastArtworkUrl = "";
    selectedCdn = "";
    currentCdn = "";
    watchRoomMode = false;
    watchRoomSession = "";
    onLiveParamsCb = null;
    if (!fromExternal && window.MusicHubMedia?.clearLive) {
      try { window.MusicHubMedia.clearLive(); } catch (e) {}
    }
    if (overlayEl) overlayEl.classList.add("hidden");
    const oldLo = document.getElementById("lyric-overlay");
    if (!oldLo || oldLo.classList.contains("hidden")) {
      document.body.classList.remove("lo-open");
    }
    if (!fromExternal && window.MusicHubPlayer?.exitLiveFeed) {
      try { window.MusicHubPlayer.exitLiveFeed(); } catch (e) {}
    }
    clearPlayerBarLive(!fromExternal);
    const cb = onCloseCallback;
    onCloseCallback = null;
    if (cb) {
      // 把"是用户点了停止直播, 还是程序自己关的"告诉调用方: 一起看只同步前者
      try { cb(!!fromExternal); } catch (e) {}
    }
    return wasActive;
  }

  function handleBack() {
    if (!isOpen()) return false;
    if (fullscreen) {
      setFullscreen(false);
      return true;
    }
    minimizeRoom();
    return true;
  }

  function isOpen() {
    return !!(overlayEl && !overlayEl.classList.contains("hidden"));
  }

  function isActive() {
    return !!currentRoom;
  }

  function isPlaying() {
    const v = q("blive-video");
    return !!(currentRoom && v && !v.paused);
  }

  /* ========================================================================
     3. 共享直播卡片、搜索区块与分区目录渲染 (桌面端 + 移动端复用)
     ======================================================================== */
  function createCard(room, onOpen, historyLabel) {
    const card = document.createElement("div");
    card.className = "blive-card";
    const isLive = room.live_status === undefined || room.live_status === 1;
    const onlineLabel = room.watched_text || (room.online ? fmtNum(room.online) : "");
    const cov = imgProxy(room.cover);
    card.innerHTML =
      '<div class="blive-card-cov">' +
        (cov ? '<img loading="lazy" src="' + esc(cov) + '" alt="">' : "") +
        (historyLabel
          ? '<span class="blive-badge off">' + esc(historyLabel) + '</span>'
          : '<span class="blive-badge' + (isLive ? "" : " off") + '"><span class="blive-badge-dot"></span>' + (isLive ? "LIVE" : "未开播") + '</span>') +
        (room.area_name ? '<span class="blive-area-tag">' + esc(room.area_name) + "</span>" : "") +
        '<div class="blive-cov-meta">' +
          '<span class="blive-cov-up">' + esc(room.uname || ("房间 " + room.room_id)) + "</span>" +
          (onlineLabel ? '<span class="blive-cov-online">' + IC.eye + esc(onlineLabel) + "</span>" : "") +
        "</div>" +
      "</div>" +
      '<div class="blive-card-body">' +
        '<div class="blive-card-title">' + esc(room.title || ("直播间 " + room.room_id)) + "</div>" +
      "</div>";
    card.addEventListener("click", () => {
      if (typeof onOpen === "function") onOpen(room);
      else openRoom(room);
    });
    return card;
  }

  function createSearchSection(rooms, opts) {
    if (!rooms || !rooms.length) return null;
    const isMobile = !!(opts && opts.mobile);
    const plat = (opts && opts.platform) || (rooms[0] && rooms[0].platform) || "bilibili";
    const sec = document.createElement("div");
    sec.className = "blive-search-sec";
    sec.innerHTML = '<div class="blive-search-head"><h3>' + (opts && opts.title ? esc(opts.title) : "相关直播") + "</h3></div>";
    const grid = document.createElement("div");
    grid.className = "blive-grid" + (isMobile ? " mobile-grid" : "");
    const maxN = (opts && opts.max) ? Number(opts.max) : (isMobile ? 4 : 6);
    const sliced = rooms.slice(0, maxN).map((r) => Object.assign({ platform: plat }, r));
    sliced.forEach((item) => {
      grid.appendChild(createCard(item, () => openRoom(item, Object.assign({ platform: plat, roomList: sliced }, opts))));
    });
    sec.appendChild(grid);
    return sec;
  }

  // 目录控制器(按平台隔离分区缓存, 管理分页、触底加载、刷新)
  const areasCacheByPlat = { bilibili: [], douyu: [] };
  const lastAreaByPlat = { bilibili: 0, douyu: 0 };
  let dirState = {
    platform: "bilibili",
    areaId: 0,
    areas: [],
    rooms: [],
    page: 0,
    hasMore: true,
    loading: false,
    seen: new Set(),
    container: null,
    grid: null,
    mobile: false,
    onFoot: null,
    onClose: null,
  };

  async function renderDirectory(container, opts) {
    opts = opts || {};
    const platform = opts.platform || "bilibili";
    const pref = apiPrefix(platform);
    const keepArea = opts.areaId != null ? Number(opts.areaId) : (lastAreaByPlat[platform] || 0);
    lastAreaByPlat[platform] = Number.isFinite(keepArea) ? keepArea : 0;
    dirState = {
      platform,
      areaId: lastAreaByPlat[platform],
      areas: areasCacheByPlat[platform] || [],
      rooms: [],
      page: 0,
      hasMore: true,
      loading: false,
      seen: new Set(),
      container,
      grid: null,
      mobile: !!opts.mobile,
      onFoot: opts.onFoot || null,
      onClose: opts.onClose || null,
    };

    container.innerHTML = "";
    const toolbar = document.createElement("div");
    toolbar.className = "blive-toolbar";
    const areaWrap = document.createElement("div");
    areaWrap.className = "blive-areas";
    areaWrap.addEventListener("wheel", (e) => {
      if (Math.abs(e.deltaY) > Math.abs(e.deltaX)) {
        areaWrap.scrollLeft += e.deltaY;
        e.preventDefault();
      }
    }, { passive: false });
    const directBox = document.createElement("form");
    directBox.className = "blive-direct-box";
    directBox.innerHTML =
      '<input type="text" class="blive-direct-input" placeholder="' +
      (platform === "douyu" ? "输入斗鱼房间号或链接" : "输入房间号或链接") + '">' +
      '<button type="submit" class="blive-direct-btn">直达</button>';
    directBox.addEventListener("submit", (e) => {
      e.preventDefault();
      const inp = directBox.querySelector("input");
      const rid = parseRoomInput(inp.value, platform);
      if (!rid) {
        showToast(platform === "douyu" ? "请输入斗鱼房间号或 douyu.com 链接" : "请输入 B 站直播间号或 live.bilibili.com 链接");
        return;
      }
      inp.blur();
      openRoom(rid, { platform, onClose: dirState.onClose });
    });
    toolbar.appendChild(areaWrap);
    toolbar.appendChild(directBox);

    const grid = document.createElement("div");
    grid.className = "blive-grid" + (dirState.mobile ? " mobile-grid" : "");
    const statusBox = document.createElement("div");
    statusBox.className = "loading";
    statusBox.textContent = "直播加载中…";

    container.appendChild(toolbar);
    container.appendChild(grid);
    container.appendChild(statusBox);
    dirState.grid = grid;
    dirState.statusBox = statusBox;

    const paintAreas = () => {
      areaWrap.innerHTML = "";
      (dirState.areas || []).forEach((a) => {
        const chip = document.createElement("button");
        chip.type = "button";
        chip.className = "blive-area-chip" + (a.id === dirState.areaId ? " active" : "");
        chip.textContent = a.name;
        chip.addEventListener("click", () => {
          if (dirState.areaId === a.id && dirState.page > 0) return;
          renderDirectory(container, Object.assign({}, opts, { platform, areaId: a.id }));
        });
        areaWrap.appendChild(chip);
      });
    };

    if (!dirState.areas.length) {
      dirState.areas = platform === "douyu"
        ? [{ id: 0, name: "全部" }, { id: -1, name: "关注" }]
        : [{ id: 0, name: "全部" }, { id: -1, name: "关注" }, { id: -2, name: "推荐" }];
      paintAreas();
      apiGet(pref + "/areas").then((j) => {
        if (j && Array.isArray(j.areas) && j.areas.length) {
          areasCacheByPlat[platform] = j.areas;
          if (dirState.container === container && dirState.platform === platform) {
            dirState.areas = j.areas;
            paintAreas();
          }
        }
      }).catch(() => {});
    } else {
      paintAreas();
    }

    await loadMoreDirectory();
  }

  async function loadMoreDirectory() {
    const st = dirState;
    if (!st.grid || st.loading || !st.hasMore) return;
    st.loading = true;
    const targetGrid = st.grid;
    const plat = st.platform || "bilibili";
    const pref = apiPrefix(plat);
    const nextPage = st.page + 1;
    if (st.onFoot) st.onFoot("正在加载更多直播…");
    try {
      const j = await apiGet(pref + "/list?area=" + encodeURIComponent(st.areaId) + "&page=" + nextPage + "&size=24");
      if (dirState.grid !== targetGrid) return;
      const rooms = (j && j.rooms) || [];
      const fresh = rooms.filter((r) => !st.seen.has(r.room_id));
      if (fresh.length) {
        st.page = nextPage;
        if (st.statusBox) st.statusBox.style.display = "none";
        const frag = document.createDocumentFragment();
        fresh.forEach((r) => {
          st.seen.add(r.room_id);
          const item = Object.assign({ platform: plat }, r);
          st.rooms.push(item);
          frag.appendChild(createCard(item, () => openRoom(item, { platform: plat, roomList: st.rooms, onClose: st.onClose })));
        });
        targetGrid.appendChild(frag);
      } else if (nextPage === 1 && st.statusBox) {
        st.statusBox.style.display = "";
        st.statusBox.textContent = (j && j.error) || (st.areaId === -1 ? "关注的主播当前均未开播" : "暂无直播内容");
      }
      st.hasMore = !!(j && j.has_more && fresh.length > 0);
      if (st.onFoot) st.onFoot(st.hasMore ? "上滑或点击加载更多直播" : (st.seen.size ? "已加载全部直播" : ""));
    } catch (e) {
      if (dirState.grid === targetGrid && nextPage === 1 && st.statusBox) {
        st.statusBox.style.display = "";
        st.statusBox.textContent = "直播列表加载失败";
      }
      st.hasMore = false;
      if (st.onFoot) st.onFoot("加载失败，点击重试");
    } finally {
      if (dirState.grid === targetGrid) st.loading = false;
    }
  }

  window.BiliLive = {
    recoverConnection,
    openRoom,
    applyWatchParams,
    minimizeRoom,
    expand,
    closeRoom,
    togglePlay,
    setWatchPlaying,
    handleBack,
    isOpen,
    isActive,
    isPlaying,
    pushMedia: () => pushNativeMedia(isPlaying()),
    isLiveFeedSong,
    songToRoomSeed,
    roomToFeedSong,
    syncPlayerBar,
    createCard,
    createSearchSection,
    renderDirectory,
    loadMoreDirectory,
    parseRoomInput,
  };
})();
