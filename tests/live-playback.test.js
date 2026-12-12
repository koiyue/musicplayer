"use strict";
const {test} = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");

function fixture() {
  const timers = new Set();
  const schedule = (fn) => { timers.add(fn); return fn; };
  const clear = (fn) => timers.delete(fn);
  const ctx = {
    window: {}, AbortController, URL, document: {querySelector: () => null},
    localStorage: {getItem: () => null}, setInterval: schedule, clearInterval: clear,
    setTimeout: schedule, clearTimeout: clear, timers,
  };
  const source = fs.readFileSync(require.resolve("../web/bili-live.js"), "utf8");
  vm.runInNewContext(source.replace("window.BiliLive = {",
    "Object.assign(globalThis, {Fmp4HlsMseEngine, FlvMpegtsEngine, catchUpLive}); window.BiliLive = {"), ctx);
  ctx.video = {
    buffered: {length: 1, start: () => 92, end: () => 100.6},
    currentTime: 100, paused: false, pause() {}, load() {}, removeAttribute() {},
  };
  return ctx;
}

test("HLS stall with 600 ms left never rewinds, then reconnects", () => {
  const {video, Fmp4HlsMseEngine} = fixture();
  const engine = new Fmp4HlsMseEngine({video});
  let rebuilds = 0;
  engine._pollManifest = () => {};
  engine._rebuild = () => rebuilds++;
  engine.started = true;
  engine.start();
  for (let i = 0; i < 8; i++) {
    engine.watchdogTimer();
    assert.equal(video.currentTime, 100);
  }
  assert.equal(rebuilds, 1);
});

test("seek only inside the newest continuous buffer, skip pending seeks and near-edge playback", () => {
  const {video, catchUpLive} = fixture();
  video.buffered = {length: 2, start: i => [92, 105][i], end: i => [100, 105.6][i]};
  video.seeking = true;
  catchUpLive(video);
  assert.equal(video.currentTime, 100);
  video.seeking = false;
  catchUpLive(video);
  assert.ok(video.currentTime >= 105 && video.currentTime < 105.6);
  video.currentTime = 105.5;
  catchUpLive(video);
  assert.equal(video.currentTime, 105.5);
});

test("stale HLS playlist waits for new segments, not a replay of the tail", async () => {
  const ctx = fixture();
  const engine = new ctx.Fmp4HlsMseEngine({video: ctx.video});
  let seq = 4;
  ctx.fetch = async () => ({json: async () => ({ok: true, segments: [{seq, token: seq}]})});
  engine._ensureMediaSource = async () => true;
  engine._fetchSeg = async token => token;
  engine.stalledSeq = seq;
  await engine._pollManifest(true);
  assert.equal(engine.queue.length, 0);
  seq++;
  await engine.pollTimer();
  assert.equal(engine.queue[0].buf, 5);
});

test("a detached HLS request cannot append segments or launch a second poll", async () => {
  const ctx = fixture();
  const engine = new ctx.Fmp4HlsMseEngine({video: ctx.video});
  ctx.fetch = async () => ({json: async () => ({ok: true, segments: [{seq: 8}]})});
  engine._ensureMediaSource = async () => true;
  engine._fetchSeg = async () => { engine._rebuild(true); return 8; };
  await engine._pollManifest(false);
  assert.equal(engine.queue.length, 0);
  assert.equal(engine.pollTimer, null);
  assert.equal(engine.lastSeq, -1);
});

function douyu() {
  const ctx = fixture();
  const events = {};
  ctx.window.mpegts = {
    Events: {ERROR: "error", MEDIA_INFO: "info", LOADING_COMPLETE: "eof"},
    createPlayer: () => ({
      on(key, fn) { events[key] = fn; }, attachMediaElement() {}, load() {}, play() {},
      pause() {}, unload() {}, detachMediaElement() {}, destroy() {},
    }),
  };
  const engine = new ctx.FlvMpegtsEngine({video: ctx.video});
  engine._attachPlayer("test.flv");
  events.info();
  return {...ctx, engine, events};
}

test("Douyu FLV oscillation triggers a single reconnect even without an error event", () => {
  const {engine, events, video, timers} = douyu();
  for (let i = 0; i < 8; i++) {
    video.currentTime = i % 2 ? 99.4 : 100;
    engine.watchdogTimer();
  }
  assert.equal(engine.player, null);
  assert.equal(engine.retryCount, 1);
  events.error("network", "late error");
  events.info();
  assert.equal(engine.started, false);
  assert.equal(timers.size, 1);
  engine.destroy();
  assert.equal(timers.size, 0);
});

test("Douyu FLV pause is respected, clean EOF restarts the stream", () => {
  const {engine, events, video} = douyu();
  video.paused = true;
  for (let i = 0; i < 15; i++) engine.watchdogTimer();
  assert.equal(engine.retryCount, 0);
  video.paused = false;
  events.eof();
  assert.equal(engine.retryCount, 1);
  assert.equal(engine.player, null);
});
