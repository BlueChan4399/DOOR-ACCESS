"use strict";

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
