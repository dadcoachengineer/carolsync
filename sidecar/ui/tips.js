// Tooltips: any .tip with data-tip shows its text in one bubble on hover or keyboard focus, kept on screen.
"use strict";
(function () {
  const bubble = document.createElement("div");
  bubble.className = "tip-bubble";
  bubble.setAttribute("role", "tooltip");
  bubble.hidden = true;
  let owner = null;

  function show(t) {
    if (!t.dataset.tip) return;
    if (!bubble.isConnected) document.body.append(bubble);
    owner = t;
    bubble.textContent = t.dataset.tip;
    bubble.hidden = false;
    const r = t.getBoundingClientRect(), b = bubble.getBoundingClientRect(), pad = 8;
    let left = r.left + r.width / 2 - b.width / 2;
    left = Math.max(pad, Math.min(left, window.innerWidth - b.width - pad));
    let top = r.bottom + 6;
    if (top + b.height > window.innerHeight - pad) top = Math.max(pad, r.top - b.height - 6);
    bubble.style.left = `${left}px`;
    bubble.style.top = `${top}px`;
  }

  function hide(t) {
    if (t && t !== owner) return;
    bubble.hidden = true;
    owner = null;
  }

  const tipOf = (e) => e.target instanceof Element ? e.target.closest(".tip") : null;
  document.addEventListener("mouseover", (e) => { const t = tipOf(e); if (t) show(t); });
  document.addEventListener("mouseout", (e) => { const t = tipOf(e); if (t && document.activeElement !== t) hide(t); });
  document.addEventListener("focusin", (e) => { const t = tipOf(e); if (t) show(t); });
  document.addEventListener("focusout", (e) => { const t = tipOf(e); if (t) hide(t); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") hide(); });
  window.addEventListener("scroll", () => hide(), true);
  setInterval(() => { if (owner && !owner.isConnected) hide(); }, 500);   // its element was redrawn
})();
