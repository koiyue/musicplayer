"use strict";
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

function fixture(role, source = "bilibili") {
  let clock = 100;
  const song = {source, id: "example"};
  function element(kind) {
    const path = role === "member" ? "/api/watch/peer/proxy" : "/proxy";
    let url = "http://localhost" + path + "?kind=" + kind + "&watch_key=key";
    return {
      get src() { return url; },
      set src(value) { url = value; this.load(); },
      hasAttribute: () => true, currentTime: 37, duration: 180, playbackRate: 1, readyState: 4,
      paused: false, error: null, loads: 0,
      pause() { this.paused = true; },
      async play() { this.paused = false; },
      fail() { this.error = {code: 2}; this.paused = true; this.readyState = 0; },
      load() {
        this.loads++;
        this.currentTime = 0;
        this.readyState = 0;
        this.paused = true;
        this.error = null;
      },
    };
  }
  const audio = element("audio"), video = element("video");
  const ctx = {
    window: {
      WatchRoomMedia: {song: () => song, video: () => video, queue: () => [song]},
      MusicHubPlayer: {audio, songKey: s => s.id, state: {}},
    },
    document: {getElementById: () => null},
    location: new URL("http://localhost/"), URL, performance: {now: () => clock},
  };
  vm.runInNewContext(fs.readFileSync(require.resolve("../web/playback-retry.js"), "utf8"), ctx);
  const script = fs.readFileSync(require.resolve("../web/watch-room.js"), "utf8");
  vm.runInNewContext(script.replace(/bind\(\);\s+render\(\);\s*\}\)\(\);\s*$/,
    "Object.assign(globalThis, {W, syncHost, syncMember, hostSnapshot, wakeMedia}); })();"), ctx);
  const room = ctx.W.room = {
    role, persistent: role === "kook", writing: true, sharing: true, wantsPlay: true, songKey: song.id,
    retries: new Map(), progress: new Map(), blocked: new Set(), playing: new Set(),
    state: {song, isPlaying: true, playbackRate: 1, currentTime: 37},
    audioSeekAfter: 0, videoSeekAfter: 0, anchor: clock,
  };
  function tick(ms) {
    clock += ms;
    (role === "host" ? ctx.syncHost : ctx.syncMember)(room, clock);
  }
  return {audio, video, room, tick, wake: () => ctx.wakeMedia(room), snapshot: () => ctx.hostSnapshot(room, false)};
}

test("a network pause and repeated host reloads preserve the room position", () => {
  const {audio, room, tick, snapshot} = fixture("host");
  audio.fail();
  tick(0);
  tick(800);
  assert.equal(audio.loads, 0);
  tick(200);
  assert.equal(audio.loads, 1);
  assert.equal(audio.currentTime, 0);
  assert.equal(snapshot().currentTime, 37);
  assert.equal(snapshot().isPlaying, true);
  audio.fail();
  tick(800);
  assert.equal(audio.loads, 1);
  tick(200);
  assert.equal(audio.loads, 2);
  audio.readyState = 4;
  tick(200);
  assert.equal(audio.currentTime, 37);
  assert.equal(room.buffering, false);
  assert.equal(audio.paused, false);
});

test("VOD retries follow the five-attempt steps and reset after stable playback", () => {
  const {audio, video, tick, wake} = fixture("host");
  let attempts = 0;
  for (const seconds of [1, 2, 3, 4, 5, 5]) {
    for (let i = 0; i < 5; i++) {
      audio.fail();
      tick(0);
      tick(seconds * 1000 - 1);
      assert.equal(audio.loads, attempts);
      tick(1);
      assert.equal(audio.loads, ++attempts);
    }
  }
  audio.fail();
  tick(1100);
  wake();
  tick(10);
  assert.equal(audio.loads, ++attempts);
  audio.readyState = 4;
  tick(200);
  audio.currentTime += 5;
  video.currentTime = audio.currentTime;
  tick(5000);
  audio.fail();
  tick(0);
  tick(1000);
  assert.equal(audio.loads, attempts + 1);
});

for (const role of ["member", "kook"]) {
  test(role + " recovers both Douyin tracks at the latest room position", () => {
    const {audio, video, room, tick} = fixture(role, "douyin");
    audio.fail();
    video.fail();
    tick(0);
    tick(1000);
    for (const item of [audio, video]) {
      assert.equal(item.loads, 1);
      const url = new URL(item.src);
      assert.equal(url.searchParams.get("watch_key"), "key");
      assert.ok(url.searchParams.has("watch_retry"));
      item.readyState = 4;
    }
    room.state.currentTime = 70;
    tick(500);
    assert.equal(audio.currentTime, 71.5);
    assert.equal(video.currentTime, 71.5);
    assert.equal(room.pendingSeek, false);
  });
}

test("intentional pause, host buffering and browser autoplay denial suppress reloads", () => {
  for (const role of ["host", "member"]) {
    const {audio, room, tick, wake} = fixture(role);
    audio.fail();
    room.wantsPlay = false;
    room.state.hostBuffering = true;
    tick(0);
    wake();
    tick(20000);
    assert.equal(audio.loads, 0);
    room.wantsPlay = true;
    room.state.hostBuffering = false;
    room.blocked.add(audio);
    tick(1000);
    wake();
    tick(20000);
    assert.equal(audio.loads, 0);
  }
});

test("a stalled startup without an error is retried and changing source drops the old position", () => {
  const {audio, tick, snapshot} = fixture("host");
  audio.paused = true;
  audio.readyState = 0;
  tick(0);
  tick(1000);
  tick(9000);
  assert.equal(audio.loads, 1);
  audio.src = "http://localhost/proxy?id=next";
  audio.readyState = 4;
  tick(100);
  assert.equal(snapshot().currentTime, 0);
});
