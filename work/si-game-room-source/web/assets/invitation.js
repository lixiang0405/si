"use strict";

const receipt = document.querySelector("#copy-receipt");
document.querySelector(".game-menu").addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-command]");
  if (!button) return;
  try {
    await navigator.clipboard.writeText(button.dataset.command);
    receipt.textContent = "已复制 " + button.dataset.command + "，回到群聊粘贴即可。";
  } catch {
    const range = document.createRange();
    range.selectNodeContents(button.querySelector("code"));
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    receipt.textContent = "请复制选中的指令，或长按指令复制。";
  }
});
