"use strict";
(function () {
  function open({target, keyword, request, isCurrent, coverUrl, onPlay}) {
    let revision = 0;
    const element = (tag, label, className) => {
      const node = document.createElement(tag);
      node.textContent = label;
      node.className = className;
      return node;
    };
    const status = (label) => target.replaceChildren(element("div", label, "loading"));
    const button = (label, action, className = "bangumi-button") => {
      const node = element("button", label, className);
      node.type = "button";
      node.onclick = action;
      return node;
    };
    async function load(kind, params) {
      const current = ++revision;
      status("正在加载…");
      try {
        const result = await request("/api/bili/bangumi/" + kind + "?" + new URLSearchParams(params));
        if (current !== revision || !isCurrent()) return null;
        if (result.error) throw new Error(result.error);
        return result;
      } catch (error) {
        if (current === revision && isCurrent()) status(error.message || "加载失败");
        return null;
      }
    }
    async function showEpisodes(season, page) {
      const result = await load("episodes", {season: season.id});
      if (!isCurrent()) return;
      const header = element("div", "", "bangumi-toolbar");
      header.append(button("返回番剧结果", () => showSeasons(page)),
        element("strong", result?.title || season.title, "bangumi-title"));
      if (!result) { target.prepend(header); return; }
      const episodes = result.songs || [];
      const list = element("div", "", "bangumi-grid");
      episodes.forEach((episode, index) => list.append(button(episode.title, () => onPlay(episodes, index))));
      if (!episodes.length) list.append(element("div", "暂无可播放剧集", "loading"));
      target.replaceChildren(header, list);
    }
    async function showSeasons(page) {
      const result = await load("search", {keyword, page});
      if (!result) return;
      const seasons = result.seasons || [];
      if (!seasons.length) { status("没有找到相关番剧"); return; }
      const list = element("div", "", "bangumi-grid");
      for (const season of seasons) {
        const card = button("", () => showEpisodes(season, page), "bangumi-button bangumi-card");
        if (season.cover) {
          const image = document.createElement("img");
          image.alt = "";
          image.loading = "lazy";
          image.src = coverUrl(season.cover);
          card.append(image);
        }
        card.append(element("strong", season.title || "番剧", "bangumi-title"),
          element("small", season.progress || "", "bangumi-progress"));
        list.append(card);
      }
      const pager = element("div", "", "bangumi-toolbar");
      if (page > 1) pager.append(button("上一页", () => showSeasons(page - 1)));
      if (page < result.pages) pager.append(button("下一页", () => showSeasons(page + 1)));
      target.replaceChildren(list, pager);
    }
    showSeasons(1);
  }

  window.MusicHubBangumi = {open};
})();
