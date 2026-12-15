"use strict";
(function () {
  const controls = new Map();
  let opened = null;
  let activeConfirm = null;

  function closeConfirm() {
    if (!activeConfirm) return false;
    activeConfirm(false);
    return true;
  }
  function confirmDialog(message, opts) {
    const o = typeof opts === "string" ? {okText: opts} : (opts || {});
    closeConfirm();
    return new Promise((resolve) => {
      const mask = document.createElement("div");
      mask.className = "mh-cfm-mask";
      mask.setAttribute("role", "dialog");
      mask.setAttribute("aria-modal", "true");
      const box = document.createElement("div");
      box.className = "mh-cfm-box";
      if (o.title) {
        const h = document.createElement("div");
        h.className = "mh-cfm-title";
        h.textContent = o.title;
        box.appendChild(h);
      }
      const msg = document.createElement("div");
      msg.className = "mh-cfm-msg";
      msg.textContent = String(message || "");
      const actions = document.createElement("div");
      actions.className = "mh-cfm-actions";
      const noBtn = document.createElement("button");
      noBtn.type = "button";
      noBtn.className = "mh-cfm-btn ghost";
      noBtn.textContent = o.cancelText || "取消";
      const yesBtn = document.createElement("button");
      yesBtn.type = "button";
      yesBtn.className = "mh-cfm-btn " + (o.danger === false ? "primary" : "danger");
      yesBtn.textContent = o.okText || "确定";
      actions.append(noBtn, yesBtn);
      box.append(msg, actions);
      mask.appendChild(box);
      const host = document.fullscreenElement || document.body;
      host.appendChild(mask);
      let settled = false;
      const done = (val) => {
        if (settled) return;
        settled = true;
        if (activeConfirm === done) activeConfirm = null;
        mask.remove();
        resolve(!!val);
      };
      activeConfirm = done;
      mask.addEventListener("click", (e) => {
        if (e.target === mask) done(false);
      });
      noBtn.onclick = () => done(false);
      yesBtn.onclick = () => done(true);
      yesBtn.focus();
    });
  }

  function normalizeAppearance(value) {
    if (value === "glass-light") return "capsule-light";
    return (value === "capsule-light" || value === "classic-light") ? value : "classic";
  }
  function applyAppearance(value) {
    document.documentElement.dataset.appearance = normalizeAppearance(value);
  }
  function closeSelect(restoreFocus) {
    if (!opened) return false;
    const {wrap, trigger, menu} = opened;
    opened = null;
    menu.remove();
    wrap.classList.remove("open");
    trigger.setAttribute("aria-expanded", "false");
    if (restoreFocus && !wrap.hidden && !trigger.disabled) trigger.focus();
    return true;
  }
  function refreshSelect(select) {
    const entry = controls.get(select);
    if (!entry) return;
    const {wrap, trigger, label, name} = entry;
    const opt = select.selectedOptions[0];
    const text = (opt && opt.dataset && opt.dataset.triggerLabel) || opt?.textContent || "请选择";
    wrap.hidden = select.hidden || select.classList.contains("hidden");
    trigger.disabled = select.disabled || !select.options.length;
    label.textContent = text;
    trigger.setAttribute("aria-label", name + "：" + text);
    if (opened?.wrap === wrap && (wrap.hidden || trigger.disabled)) closeSelect();
  }
  function refreshSelects() {
    controls.forEach((entry, select) => refreshSelect(select));
  }
  function openSelect(select) {
    const {wrap, trigger, name} = controls.get(select);
    if (opened?.wrap === wrap) { closeSelect(true); return; }
    closeSelect();
    refreshSelect(select);
    if (trigger.disabled || wrap.hidden) return;
    const menu = document.createElement("div");
    menu.className = "set-select-menu";
    if (select.closest(".lo-bar, .video-controls, .video-settings-panel")) menu.classList.add("video-select-menu");
    menu.id = trigger.getAttribute("aria-controls");
    menu.setAttribute("role", "listbox");
    menu.setAttribute("aria-label", name);
    Array.from(select.options).forEach((option, index) => {
      if (option.hidden) return;
      const item = document.createElement("button");
      item.type = "button";
      item.className = "set-select-option";
      item.setAttribute("role", "option");
      item.setAttribute("aria-selected", String(index === select.selectedIndex));
      item.disabled = option.disabled || !!option.closest("optgroup:disabled");
      item.textContent = option.textContent;
      item.onclick = () => {
        const changed = select.selectedIndex !== index;
        select.selectedIndex = index;
        refreshSelect(select);
        closeSelect(true);
        if (changed) select.dispatchEvent(new Event("change", {bubbles: true}));
      };
      menu.appendChild(item);
    });
    (document.fullscreenElement || document.body).appendChild(menu);
    const rect = wrap.getBoundingClientRect();
    const width = Math.min(window.innerWidth - 16, Math.max(140, rect.width));
    const below = window.innerHeight - rect.bottom - 14;
    const above = rect.top - 14;
    menu.style.width = width + "px";
    menu.style.maxHeight = Math.min(260, Math.max(above, below), window.innerHeight * 0.55) + "px";
    const upward = below < menu.offsetHeight && above > below;
    menu.style.left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8)) + "px";
    menu.style.top = Math.max(8, Math.min(upward ? rect.top - menu.offsetHeight - 6 : rect.bottom + 6,
      window.innerHeight - menu.offsetHeight - 8)) + "px";
    trigger.setAttribute("aria-expanded", "true");
    wrap.classList.add("open");
    opened = {wrap, trigger, menu};
    const options = [...menu.querySelectorAll("button:not(:disabled)")];
    const selected = options.find((item) => item.getAttribute("aria-selected") === "true") || options[0];
    if (selected) selected.focus();
    menu.onkeydown = (event) => {
      const index = options.indexOf(document.activeElement);
      let target;
      if (event.key === "ArrowDown") target = options[(index + 1) % options.length];
      else if (event.key === "ArrowUp") target = options[(index - 1 + options.length) % options.length];
      else if (event.key === "Home") target = options[0];
      else if (event.key === "End") target = options[options.length - 1];
      else if (event.key === "Tab") { closeSelect(true); return; }
      else return;
      event.preventDefault();
      if (target) target.focus();
    };
  }
  document.querySelectorAll("select[data-ui-select]").forEach((select) => {
    const wrap = document.createElement("div");
    wrap.className = select.dataset.uiSelect === "compact" ? "set-select set-select-compact" : "set-select";
    const trigger = document.createElement("button");
    trigger.type = "button";
    trigger.id = select.id + "-trigger";
    trigger.className = "set-select-trigger";
    trigger.setAttribute("aria-haspopup", "listbox");
    trigger.setAttribute("aria-controls", select.id + "-options");
    trigger.setAttribute("aria-expanded", "false");
    const originalLabel = select.labels[0];
    const name = select.getAttribute("aria-label") || originalLabel?.textContent.trim() || select.title || "选择";
    if (originalLabel) originalLabel.htmlFor = trigger.id;
    const label = document.createElement("span");
    label.className = "set-select-label";
    trigger.appendChild(label);
    select.before(wrap);
    wrap.append(select, trigger);
    controls.set(select, {wrap, trigger, label, name});
    new MutationObserver(() => refreshSelect(select)).observe(select, {
      childList: true, attributes: true, subtree: true,
      attributeFilter: ["class", "hidden", "disabled", "selected", "label"],
    });
    select.addEventListener("change", () => refreshSelect(select));
    trigger.onclick = () => openSelect(select);
    trigger.onkeydown = (event) => {
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        openSelect(select);
      }
    };
    refreshSelect(select);
  });
  document.addEventListener("pointerdown", (event) => {
    if (opened && !opened.wrap.contains(event.target) && !opened.menu.contains(event.target)) closeSelect();
  }, true);
  document.addEventListener("scroll", (event) => {
    if (opened && opened.menu !== event.target) closeSelect();
  }, true);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      if (closeConfirm() || closeSelect(true)) {
        event.preventDefault();
        event.stopImmediatePropagation();
      }
    }
  }, true);
  window.addEventListener("resize", () => closeSelect());
  document.addEventListener("fullscreenchange", () => closeSelect());
  window.MusicHubControls = {
    applyAppearance, normalizeAppearance, refreshSelects, closeSelect,
    confirm: confirmDialog, closeConfirm,
  };
})();
