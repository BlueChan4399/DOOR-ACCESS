"use strict";

const workspaceMenu = document.querySelector("[data-workspace-menu]");
if (workspaceMenu && window.matchMedia) {
  const compact = window.matchMedia("(max-width: 860px)");
  const syncMenu = () => { workspaceMenu.open = !compact.matches; };
  syncMenu();
  if (compact.addEventListener) compact.addEventListener("change", syncMenu);
}

function initializeFilterPicker(picker) {
  const input = picker.querySelector("[data-picker-input]");
  const toggle = picker.querySelector("[data-picker-toggle]");
  const menu = picker.querySelector("[data-picker-menu]");
  const list = picker.querySelector("[data-picker-choices]");
  const empty = picker.querySelector("[data-picker-empty]");

  const normalize = (text) => text.normalize("NFKC").toLowerCase().replace(/\s+/g, "");
  const values = [{ value: "", label: "全部", alias: "" }];
  for (const option of picker.querySelectorAll("datalist option")) {
    values.push({ value: option.value, label: option.value, alias: option.dataset.alias || "" });
  }
  const options = values.map(({ value, label, alias }, index) => {
    const element = document.createElement("div");
    element.id = `${list.id}-${index}`;
    element.className = "filter-picker-option";
    element.dataset.value = value;
    element.textContent = label;
    element.setAttribute("role", "option");
    element.setAttribute("aria-selected", "false");
    list.append(element);
    return { element, keywords: normalize(`${label} ${alias}`) };
  });

  input.removeAttribute("list");
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-controls", list.id);
  input.setAttribute("aria-expanded", "false");
  toggle.setAttribute("aria-controls", list.id);
  toggle.setAttribute("aria-expanded", "false");
  picker.dataset.enhanced = "";
  toggle.hidden = false;

  let visible = [];
  let active = null;

  function highlight(option) {
    if (active) active.setAttribute("aria-selected", "false");
    active = option;
    if (active) {
      active.setAttribute("aria-selected", "true");
      input.setAttribute("aria-activedescendant", active.id);
      active.scrollIntoView({ block: "nearest" });
    } else {
      input.removeAttribute("aria-activedescendant");
    }
  }

  function setOpen(open) {
    menu.hidden = !open;
    input.setAttribute("aria-expanded", String(open));
    toggle.setAttribute("aria-expanded", String(open));
    highlight(null);
  }

  function show(query = "") {
    const keyword = normalize(query);
    visible = [];
    for (const { element, keywords } of options) {
      element.hidden = !keywords.includes(keyword);
      if (!element.hidden) visible.push(element);
    }
    empty.hidden = visible.length > 0;
    setOpen(true);
    menu.classList.remove("align-end");
    if (menu.getBoundingClientRect().right > document.documentElement.clientWidth - 12) {
      menu.classList.add("align-end");
    }
    menu.scrollTop = 0;
  }

  function choose(option) {
    input.value = option.dataset.value;
    setOpen(false);
  }

  input.addEventListener("click", () => { if (menu.hidden) show(); });
  input.addEventListener("input", () => show(input.value));
  toggle.addEventListener("mousedown", (event) => event.preventDefault());
  toggle.addEventListener("click", () => { if (menu.hidden) show(); else setOpen(false); });
  list.addEventListener("mousedown", (event) => event.preventDefault());
  list.addEventListener("click", (event) => {
    const option = event.target.closest("[role=option]");
    if (option) choose(option);
  });
  document.addEventListener("pointerdown", (event) => {
    if (!menu.hidden && !picker.contains(event.target)) setOpen(false);
  });

  input.addEventListener("keydown", (event) => {
    if (event.isComposing) return;
    if (event.key === "Escape" || event.key === "Tab") {
      if (!menu.hidden && event.key === "Escape") event.preventDefault();
      setOpen(false);
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (menu.hidden) show();
      if (visible.length === 0) return;
      const index = visible.indexOf(active);
      const next = event.key === "ArrowDown"
        ? Math.min(index + 1, visible.length - 1)
        : (index < 0 ? visible.length - 1 : Math.max(index - 1, 0));
      highlight(visible[next]);
    } else if (event.key === "Enter" && !menu.hidden) {
      const option = active || (visible.length === 1 ? visible[0] : null);
      if (option) {
        event.preventDefault();
        choose(option);
      }
    }
  });
}

document.querySelectorAll("[data-filter-picker]").forEach(initializeFilterPicker);

function setText(id, text) {
  const node = document.getElementById(id);
  if (node && node.textContent !== text) {
    node.textContent = text;
  }
}

function poll(url, update, onError, interval) {
  async function refresh() {
    try {
      const response = await fetch(url, { cache: "no-store" });
      if (!response.ok || response.redirected) {
        throw new Error("Request failed");
      }
      update(await response.json());
    } catch {
      onError();
    } finally {
      window.setTimeout(refresh, interval);
    }
  }
  refresh();
}

const display = document.querySelector("[data-door-url]");
if (display) {
  poll(display.dataset.doorUrl, (state) => {
    setText("door-position", state.door_label);
    setText("door-message", state.message);
    document.getElementById("door-message").dataset.level = state.level;
    setText("door-hint", state.hint);
    const hint = document.getElementById("door-hint");
    if (hint) hint.dataset.face = state.face || "";
    setText("clock", state.time);
    setText("time-mode", state.late ? "晚归时段 · 自动登记" : "常规通行");
  }, () => {
    setText("door-hint", "");
    setText("door-position", "状态暂不可用");
    setText("door-message", "连接中断，请稍候");
    document.getElementById("door-message").dataset.level = "warn";
  }, display.querySelector("[data-preview-url]") ? 200 : 450);
}

const preview = document.querySelector("[data-preview-url]");
if (preview) {
  const refresh = () => {
    preview.src = `${preview.dataset.previewUrl}?t=${Date.now()}`;
  };
  preview.addEventListener("load", () => {
    preview.hidden = false;
    setText("preview-status", "");
    window.setTimeout(refresh, 200);
  });
  preview.addEventListener("error", () => {
    preview.hidden = true;
    setText("preview-status", "摄像头画面暂不可用");
    window.setTimeout(refresh, 1000);
  });
  refresh();
}

const face = document.querySelector("[data-face-url]");
if (face) {
  poll(face.dataset.faceUrl, (state) => {
    const suffix = state.status === "collecting" ? ` （${state.count}/${state.needed}）` : "";
    setText("face-progress", state.message + suffix);
  }, () => setText("face-progress", "采集状态暂不可用。"), 500);
}

const cardButton = document.getElementById("recent-card");
if (cardButton) {
  cardButton.addEventListener("click", async () => {
    try {
      const response = await fetch(cardButton.dataset.url, { cache: "no-store" });
      if (!response.ok || response.redirected) {
        throw new Error("Request failed");
      }
      const result = await response.json();
      if (result.card) {
        document.getElementById("card-value").value = result.card;
        setText("card-result", "已填入，请保存资料。");
      } else {
        setText("card-result", "请先在读卡器上刷卡。");
      }
    } catch {
      setText("card-result", "读取失败，请刷新页面。");
    }
  });
}

document.querySelectorAll("[data-confirm]").forEach((button) => {
  button.addEventListener("click", (event) => {
    if (!window.confirm(button.dataset.confirm)) {
      event.preventDefault();
    }
  });
});
