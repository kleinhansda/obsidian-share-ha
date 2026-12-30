// Verschieben und Zoomen für gerenderte Canvas-Ansichten.
// Wird im Panel importiert und auf öffentlichen Canvas-Seiten eingebettet (CSP per Hash).
globalThis.obsidianShareCanvas = (root) => {
  const stage = root.querySelector(".cv-stage");
  if (!stage || root.classList.contains("cv-live")) return;
  const W = parseFloat(stage.dataset.w), H = parseFloat(stage.dataset.h);
  let s = 1, x = 0, y = 0, touched = false;
  root.classList.add("cv-live");
  root.scrollTo(0, 0);
  const draw = () => { stage.style.transform = `translate(${x}px,${y}px) scale(${s})`; };
  const fit = () => {
    const w = root.clientWidth, h = root.clientHeight;
    if (!w || !h) return;
    s = Math.max(0.03, Math.min(1, w / W, h / H));
    x = (w - W * s) / 2;
    y = (h - H * s) / 2;
    draw();
  };
  const zoom = (f, cx, cy) => {
    touched = true;
    const n = Math.max(0.03, Math.min(4, s * f));
    x = cx - (cx - x) * (n / s);
    y = cy - (cy - y) * (n / s);
    s = n;
    draw();
  };
  const mid = (f) => zoom(f, root.clientWidth / 2, root.clientHeight / 2);
  const tools = document.createElement("div");
  tools.className = "cv-tools";
  for (const [text, label, fn] of [
    ["+", "Vergrößern", () => mid(1.3)],
    ["−", "Verkleinern", () => mid(1 / 1.3)],
    ["⤢", "Alles zeigen", () => { touched = false; fit(); }],
  ]) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = text;
    b.title = label;
    b.setAttribute("aria-label", label);
    b.addEventListener("click", fn);
    tools.appendChild(b);
  }
  root.appendChild(tools);
  const mark = () => {
    for (const b of stage.querySelectorAll(".cv-body")) b.classList.toggle("cv-scroll", b.scrollHeight > b.clientHeight + 1);
  };
  mark();
  stage.addEventListener("load", mark, true);

  root.addEventListener("wheel", (e) => {
    // Karten mit Überlänge scrollen selbst; Strg/Pinch zoomt immer
    if (!e.ctrlKey && !e.metaKey && e.target.closest(".cv-scroll")) return;
    e.preventDefault();
    const r = root.getBoundingClientRect();
    const d = e.deltaY * (e.deltaMode === 1 ? 16 : 1);
    zoom(Math.exp(-Math.max(-100, Math.min(100, d)) * (e.ctrlKey ? 0.01 : 0.002)), e.clientX - r.left, e.clientY - r.top);
  }, { passive: false });

  const pts = new Map();
  let moved = false;
  root.addEventListener("pointerdown", (e) => {
    if (e.target.closest(".cv-tools") || (e.pointerType === "mouse" && e.button !== 0)) return;
    if (!pts.size) moved = false;
    pts.set(e.pointerId, { x: e.clientX, y: e.clientY, sx: e.clientX, sy: e.clientY });
  });
  root.addEventListener("pointermove", (e) => {
    const p = pts.get(e.pointerId);
    if (!p) return;
    if (!moved && pts.size === 1 && Math.hypot(e.clientX - p.sx, e.clientY - p.sy) < 5) return;
    if (!moved) {
      moved = true;
      touched = true;
      root.classList.add("cv-drag");
    }
    // Erst ab echter Bewegung einfangen, sonst gingen Klicks auf Links verloren
    if (!root.hasPointerCapture(e.pointerId)) root.setPointerCapture(e.pointerId);
    const other = [...pts.entries()].find(([id]) => id !== e.pointerId);
    if (other) {
      const o = other[1], r = root.getBoundingClientRect();
      const before = Math.hypot(p.x - o.x, p.y - o.y), after = Math.hypot(e.clientX - o.x, e.clientY - o.y);
      x += (e.clientX - p.x) / 2;
      y += (e.clientY - p.y) / 2;
      if (before > 0 && after > 0) zoom(after / before, (e.clientX + o.x) / 2 - r.left, (e.clientY + o.y) / 2 - r.top);
    } else {
      x += e.clientX - p.x;
      y += e.clientY - p.y;
      draw();
    }
    p.x = e.clientX;
    p.y = e.clientY;
  });
  const end = (e) => { pts.delete(e.pointerId); if (!pts.size) root.classList.remove("cv-drag"); };
  root.addEventListener("pointerup", end);
  root.addEventListener("pointercancel", end);
  root.addEventListener("dragstart", (e) => e.preventDefault());
  root.addEventListener("click", (e) => {
    if (moved && !e.target.closest(".cv-tools")) { e.preventDefault(); e.stopPropagation(); }
    moved = false;
  }, true);
  fit();
  new ResizeObserver(() => { if (!touched) fit(); mark(); }).observe(root);
};
