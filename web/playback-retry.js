"use strict";

// 重试从第 1 次计数，每 5 次增加 1 秒，第 21 次起固定等待 5 秒。
function playbackRetryDelay(attempt) {
  return 1000 * Math.min(5, Math.ceil(attempt / 5));
}
