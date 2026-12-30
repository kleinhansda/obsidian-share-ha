"""Obsidian-Canvas (JSON Canvas) → sicheres HTML mit absolut positionierten Karten.

Texte laufen durch denselben Markdown-Renderer wie Notizen (html=False). Zahlen,
Farben und URLs aus der Datei werden geprüft, bevor sie ins HTML gelangen.
"""

from __future__ import annotations

from collections.abc import Callable
import json
import math
import posixpath
import re
from typing import Any

from .render import (
    MODE_PUBLIC,
    RenderContext,
    Rendered,
    _img_html,
    _note_ref,
    esc,
    render_body,
    slugify,
)
from .vault import CANVAS_SUFFIX, IMAGE_TYPES, NOTE_SUFFIX, PDF_SUFFIX, FileIndex, split_frontmatter

MAX_NODES = 2000
MAX_EDGES = 5000
PADDING = 60

_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_PRESETS = {
    "1": "#e93147", "2": "#ec7500", "3": "#e0ac00",
    "4": "#08b94e", "5": "#00bfbc", "6": "#7852ee",
}
_SIDES = {"top": (0, -1), "bottom": (0, 1), "left": (-1, 0), "right": (1, 0)}
_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*$")
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


class CanvasError(ValueError):
    """Datei ist kein lesbares Canvas."""


def _num(value: Any, default: float = 0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    if not math.isfinite(value):
        return default
    return max(-1e6, min(1e6, value))


def _color(value: Any) -> str | None:
    value = str(value or "")
    return _PRESETS.get(value) or (value if _HEX_RE.match(value) else None)


def _fmt(value: float) -> str:
    return f"{value:.1f}".rstrip("0").rstrip(".")


def section(body: str, heading: str) -> str | None:
    """Nur den Abschnitt unter einer Überschrift liefern (None: nicht gefunden)."""
    want = slugify(heading.split("#")[-1])
    out: list[str] = []
    level = 0
    fence: str | None = None
    for line in body.splitlines(keepends=True):
        mark = _FENCE_RE.match(line)
        if mark:
            if fence is None:
                fence = mark.group(1)
            elif mark.group(1).startswith(fence):
                fence = None
        head = None if fence or mark else _HEADING_RE.match(line.rstrip("\r\n"))
        if level:
            if head and len(head.group(1)) <= level:
                break
            out.append(line)
        elif head and slugify(head.group(2)) == want:
            level = len(head.group(1))
            out.append(line)
    return "".join(out) if level else None


def _file_node(
    ctx: RenderContext, node: dict, read_note: Callable[[str], str | None] | None
) -> tuple[str, str]:
    """(Kartenklasse, HTML) für einen Datei-Knoten."""
    rel = str(node.get("file") or "")
    subpath = str(node.get("subpath") or "")
    stem, ext = posixpath.splitext(posixpath.basename(rel))
    ext = ext.lower()
    known = rel if rel in ctx.index.all else None
    if ext in IMAGE_TYPES:
        if known:
            return "cv-image", _img_html(ctx, rel, stem)
        return "cv-file", f'<span class="missing">{esc(stem + ext)}</span>'
    if ext != NOTE_SUFFIX:
        # Öffentlich nur der Name, im Panel ein Link zur Datei
        target = known if ext in (CANVAS_SUFFIX, PDF_SUFFIX) else None
        return "cv-file", f'<div class="cv-name">{_note_ref(ctx, target, "", stem + ext, "internal-link")}</div>'

    anchor = "" if subpath.startswith("#^") else slugify(subpath) if subpath else ""
    title = f'<div class="cv-name">{_note_ref(ctx, known, anchor, stem, "internal-link")}</div>'
    # Block-Verweise (#^id): nur Titel, sonst würde mehr gezeigt als im Canvas
    if known is None or read_note is None or subpath.startswith("#^"):
        return "cv-file", title
    text = read_note(rel)
    if text is None:
        return "cv-file", title
    _, body = split_frontmatter(text)
    if subpath:
        part = section(body, subpath)
        if part is None:
            return "cv-file", title
        body = part
    # Relative Links/Bilder der eingebetteten Notiz von deren Ordner aus auflösen
    outer, ctx.note_rel = ctx.note_rel, rel
    try:
        return "cv-note", title + render_body(body, ctx)
    finally:
        ctx.note_rel = outer


def _anchor(box: tuple[float, float, float, float], side: str) -> tuple[float, float]:
    x, y, w, h = box
    dx, dy = _SIDES[side]
    return x + w / 2 + dx * w / 2, y + h / 2 + dy * h / 2


def _auto_sides(a: tuple, b: tuple) -> tuple[str, str]:
    dx = (b[0] + b[2] / 2) - (a[0] + a[2] / 2)
    dy = (b[1] + b[3] / 2) - (a[1] + a[3] / 2)
    if abs(dx) > abs(dy):
        return ("right", "left") if dx > 0 else ("left", "right")
    return ("bottom", "top") if dy > 0 else ("top", "bottom")


def _arrow(x: float, y: float, side: str) -> str:
    dx, dy = _SIDES[side]
    size, half = 12, 6
    bx, by = x + dx * size, y + dy * size
    pts = ((x, y), (bx + dy * half, by + dx * half), (bx - dy * half, by - dx * half))
    points = " ".join(f"{_fmt(px)},{_fmt(py)}" for px, py in pts)
    return f'<polygon points="{points}"/>'


def _edge(edge: dict, boxes: dict[str, tuple]) -> tuple[str, str]:
    """(SVG, Beschriftungs-HTML) einer Verbindung."""
    a, b = boxes.get(str(edge.get("fromNode"))), boxes.get(str(edge.get("toNode")))
    if a is None or b is None:
        return "", ""
    auto_from, auto_to = _auto_sides(a, b)
    s1, s2 = str(edge.get("fromSide")), str(edge.get("toSide"))
    s1 = s1 if s1 in _SIDES else auto_from
    s2 = s2 if s2 in _SIDES else auto_to
    (x1, y1), (x2, y2) = _anchor(a, s1), _anchor(b, s2)
    pull = max(30.0, min(200.0, math.hypot(x2 - x1, y2 - y1) / 2))
    c1 = (x1 + _SIDES[s1][0] * pull, y1 + _SIDES[s1][1] * pull)
    c2 = (x2 + _SIDES[s2][0] * pull, y2 + _SIDES[s2][1] * pull)
    nums = " ".join(_fmt(v) for v in (*c1, *c2, x2, y2))
    color = _color(edge.get("color"))
    style = f' style="--n:{color}"' if color else ""
    svg = f'<g{style}><path d="M{_fmt(x1)} {_fmt(y1)} C{nums}"/>'
    if edge.get("fromEnd") == "arrow":
        svg += _arrow(x1, y1, s1)
    if edge.get("toEnd", "arrow") == "arrow":
        svg += _arrow(x2, y2, s2)
    svg += "</g>"
    label = str(edge.get("label") or "").strip()
    if not label:
        return svg, ""
    mx = (x1 + 3 * c1[0] + 3 * c2[0] + x2) / 8
    my = (y1 + 3 * c1[1] + 3 * c2[1] + y2) / 8
    return svg, (
        f'<div class="cv-label" style="left:{_fmt(mx)}px;top:{_fmt(my)}px">{esc(label)}</div>'
    )


def render_canvas(
    text: str,
    *,
    canvas_rel: str,
    index: FileIndex,
    mode: str,
    image_url: Callable[[int, str], str],
    read_note: Callable[[str], str | None] | None,
    image_hosts: tuple[str, ...] = (),
) -> Rendered:
    """Canvas rendern. read_note=None: eingebettete Notizen nur als Titel zeigen."""
    try:
        data = json.loads(text) if text.strip() else {}
    except (ValueError, RecursionError) as err:
        raise CanvasError from err
    if not isinstance(data, dict):
        raise CanvasError
    raw_nodes, raw_edges = data.get("nodes") or [], data.get("edges") or []
    if not isinstance(raw_nodes, list) or not isinstance(raw_edges, list):
        raise CanvasError
    nodes = [n for n in raw_nodes if isinstance(n, dict)][:MAX_NODES]
    edges = [e for e in raw_edges if isinstance(e, dict)][:MAX_EDGES]
    ctx = RenderContext(note_rel=canvas_rel, index=index, mode=mode, image_url=image_url,
                        image_hosts=image_hosts)
    if not nodes:
        return Rendered(html='<p class="missing">Dieses Canvas ist leer.</p>', toc=[], embeds=[])

    raw = [
        (_num(n.get("x")), _num(n.get("y")),
         max(20, _num(n.get("width"), 250)), max(20, _num(n.get("height"), 60)))
        for n in nodes
    ]
    left = min(b[0] for b in raw) - PADDING
    top = min(b[1] for b in raw) - PADDING
    width = max(b[0] + b[2] for b in raw) + PADDING - left
    height = max(b[1] + b[3] for b in raw) + PADDING - top
    boxes = [(x - left, y - top, w, h) for x, y, w, h in raw]
    by_id = {str(n.get("id")): box for n, box in zip(nodes, boxes, strict=True)}

    groups: list[str] = []
    cards: list[str] = []
    for node, (x, y, w, h) in zip(nodes, boxes, strict=True):
        color = _color(node.get("color"))
        style = f"left:{_fmt(x)}px;top:{_fmt(y)}px;width:{_fmt(w)}px;height:{_fmt(h)}px"
        cls = ""
        if color:
            style += f";--n:{color}"
            cls = " cv-colored"
        kind = node.get("type")
        if kind == "group":
            label = str(node.get("label") or "").strip()
            label_html = f'<div class="cv-group-label">{esc(label)}</div>' if label else ""
            groups.append(f'<div class="cv-group{cls}" style="{style}">{label_html}</div>')
            continue
        if kind == "file":
            extra, inner = _file_node(ctx, node, read_note)
        elif kind == "link":
            url = str(node.get("url") or "")
            extra = "cv-link"
            # Webseiten nicht einbetten (Datenschutz, CSP): nur verlinken
            inner = (
                f'<a href="{esc(url)}" target="_blank" rel="noopener noreferrer nofollow">{esc(url)}</a>'
                if url.lower().startswith(("http://", "https://"))
                else esc(url)
            )
        else:
            extra, inner = "cv-text", render_body(str(node.get("text") or ""), ctx)
        cards.append(
            f'<div class="cv-node {extra}{cls}" style="{style}"><div class="cv-body">{inner}</div></div>'
        )

    drawn = [_edge(e, by_id) for e in edges]
    size = f"{_fmt(width)}px"
    html = (
        f'<div class="cv"><div class="cv-stage" data-w="{_fmt(width)}" data-h="{_fmt(height)}" '
        f'style="width:{size};height:{_fmt(height)}px">{"".join(groups)}'
        f'<svg class="cv-edges" width="{_fmt(width)}" height="{_fmt(height)}" aria-hidden="true">'
        f'{"".join(d[0] for d in drawn)}</svg>{"".join(cards)}{"".join(d[1] for d in drawn)}</div></div>'
    )
    return Rendered(html=html, toc=[], embeds=ctx.embeds)


def render_image(rel: str, src: str) -> Rendered:
    """Einzelnes Bild auf einer großen Fläche: passt sich ein, bleibt zoombar."""
    html = (
        '<div class="cv"><div class="cv-stage cv-single" data-w="4000" data-h="3000" '
        f'style="width:4000px;height:3000px"><img src="{esc(src)}" '
        f'alt="{esc(posixpath.basename(rel))}"></div></div>'
    )
    return Rendered(html=html, toc=[], embeds=[rel])


# Farben: im Panel die HA-Variablen, auf der öffentlichen Seite die aus PUBLIC_CSS
CANVAS_CSS = """
.cv{--cfg:var(--primary-text-color,var(--fg));--cbg:var(--card-background-color,var(--bg));
--cline:var(--divider-color,var(--line));--cmuted:var(--secondary-text-color,var(--muted));
position:relative;overflow:auto;background:var(--primary-background-color,var(--code));color:var(--cfg);
font-size:16px;line-height:1.5}
.cv.cv-live{overflow:hidden;touch-action:none;cursor:grab;user-select:none;-webkit-user-select:none}
.cv.cv-live.cv-drag{cursor:grabbing}
.cv-stage{position:relative;transform-origin:0 0}
.cv-live .cv-stage{position:absolute;left:0;top:0}
.cv-node,.cv-group,.cv-label,.cv-edges{position:absolute}
.cv-node{border:2px solid var(--n,var(--cline));border-radius:8px;background:var(--cbg);overflow:hidden}
.cv-colored.cv-node::before,.cv-colored.cv-group::before{content:"";position:absolute;inset:0;
background:var(--n);opacity:.1;pointer-events:none}
.cv-body{position:relative;height:100%;overflow:auto;padding:8px 16px;overflow-wrap:break-word}
.cv-body>:first-child{margin-top:0}.cv-body>:last-child{margin-bottom:0}
.cv-live .cv-body.cv-scroll{touch-action:pan-y}
.cv-image .cv-body{padding:0;overflow:hidden}
.cv-image img{width:100%;height:100%;object-fit:contain;display:block}
.cv-single img{width:100%;height:100%;object-fit:contain;display:block}
.cv-file .cv-body,.cv-link .cv-body{display:flex;align-items:center;justify-content:center;text-align:center}
.cv-name{font-weight:600}
.cv-note .cv-name{font-size:.85em;color:var(--cmuted);margin-bottom:6px}
.cv-group{border:2px solid var(--n,var(--cline));border-radius:10px}
.cv-group-label{position:absolute;left:0;bottom:100%;margin-bottom:4px;font-size:20px;font-weight:600;
white-space:nowrap;color:var(--n,var(--cmuted))}
.cv-edges{left:0;top:0;overflow:visible;pointer-events:none}
.cv-edges path{fill:none;stroke:var(--n,var(--cmuted));stroke-width:3}
.cv-edges polygon{fill:var(--n,var(--cmuted))}
.cv-label{transform:translate(-50%,-50%);background:var(--cbg);padding:2px 8px;border-radius:6px;
font-size:14px;max-width:240px;text-align:center}
.cv-tools{position:absolute;right:10px;top:10px;display:flex;gap:4px;z-index:2}
.cv-tools button{width:38px;height:38px;border:1px solid var(--cline);border-radius:8px;background:var(--cbg);
color:var(--cfg);font-size:18px;cursor:pointer}
"""

__all__ = ["CANVAS_CSS", "CANVAS_SUFFIX", "MODE_PUBLIC", "CanvasError", "render_canvas", "render_image"]
