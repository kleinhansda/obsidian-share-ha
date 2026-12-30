"""Karten aus dem Plugin Map View: Orte, GeoJSON und Abfragen einer Notiz.

Ausgewertet wird nur die Notiz selbst, nie der übrige Vault: Sonst könnte eine
Kartenabfrage in einer freigegebenen Notiz Orte aus privaten Notizen zeigen.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import html
import json
import math
import re
from typing import Any

_NUM = r"[+-]?(?:\d*\.)?\d+"
_TAG = r"[\w/\-\u2600-\u27bf\U0001f000-\U0001faff\ufe00-\ufe0f]+"
TAGS = rf"(?:tag:{_TAG}(?:[\s,.]+|$))"
_GEO_LINK_RE = re.compile(
    rf"\[([^\]]*)\]\(geo:({_NUM}),({_NUM})[^)]*\)[ \t]*({TAGS}*)"
)
_GEOJSON_RE = re.compile(rf"^```geojson[ \t]*\n(.*?)^```[ \t]*\n?({TAGS}*)", re.DOTALL | re.MULTILINE)
_GEO_HREF_RE = re.compile(rf"^geo:({_NUM}),({_NUM})")
_TAG_RE = re.compile(rf"tag:({_TAG})")
_BODY_TAG_RE = re.compile(rf"(?:^|\s)#({_TAG})")
_FENCED_RE = re.compile(r"^(```|~~~).*?^\1", re.DOTALL | re.MULTILINE)
_COLOR_RE = re.compile(r"^(?:#[0-9a-fA-F]{3,8}|[a-zA-Z]{3,20})$")
_QUERY_RE = re.compile(
    r'\s*(?:(\(|\))|(AND|OR|NOT)\b|(tag|path|name):(?:"((?:[^"\\]|\\.)*)"|([^\s()]+)))'
)
MAX_POINTS = 50_000


@dataclass
class MapData:
    """Alles Kartierbare einer Notiz."""

    path: str
    markers: list[dict] = field(default_factory=list)  # lat, lng, name, tags
    shapes: list[dict] = field(default_factory=list)  # geo, tags


class QueryError(ValueError):
    """Abfrage enthält etwas, das hier nicht ausgewertet wird."""


def _point(lat: str, lng: str) -> tuple[float, float] | None:
    a, b = float(lat), float(lng)
    return (a, b) if abs(a) <= 90 and abs(b) <= 180 else None


def geo_href(href: str) -> tuple[float, float] | None:
    """Koordinaten aus einem geo:-Link."""
    match = _GEO_HREF_RE.match(href)
    return _point(*match.groups()) if match else None


def osm_url(lat: float, lng: float) -> str:
    return f"https://www.openstreetmap.org/?mlat={lat}&mlon={lng}#map=16/{lat}/{lng}"


def _coords(value: Any, depth: int, budget: list[int]) -> list:
    """GeoJSON-Koordinaten prüfen und auf [lng, lat] kürzen."""
    if not isinstance(value, list):
        raise ValueError
    if depth == 0:
        budget[0] -= 1
        lng, lat = float(value[0]), float(value[1])
        if budget[0] < 0 or not (math.isfinite(lng) and math.isfinite(lat)):
            raise ValueError
        if abs(lat) > 90 or abs(lng) > 180:
            raise ValueError
        return [lng, lat]
    return [_coords(item, depth - 1, budget) for item in value]


_DEPTH = {
    "Point": 0, "MultiPoint": 1, "LineString": 1,
    "MultiLineString": 2, "Polygon": 2, "MultiPolygon": 3,
}


def clean_geojson(data: Any) -> list[dict]:
    """GeoJSON auf bekannte Geometrien und Stilangaben reduzieren."""
    budget = [MAX_POINTS]
    out: list[dict] = []

    def walk(node: Any, props: dict, level: int) -> None:
        if not isinstance(node, dict) or level > 5:
            raise ValueError
        kind = node.get("type")
        if kind == "FeatureCollection":
            for item in node.get("features") or []:
                walk(item, {}, level + 1)
        elif kind == "Feature":
            if node.get("geometry"):
                raw = node.get("properties")
                walk(node["geometry"], raw if isinstance(raw, dict) else {}, level + 1)
        elif kind == "GeometryCollection":
            for item in node.get("geometries") or []:
                walk(item, props, level + 1)
        elif kind in _DEPTH:
            clean: dict[str, Any] = {}
            if props.get("name"):
                clean["name"] = str(props["name"])[:200]
            color = props.get("color") or props.get("stroke")
            if isinstance(color, str) and _COLOR_RE.match(color):
                clean["color"] = color
            for key, top in (("weight", 20), ("opacity", 1)):
                val = props.get(key)
                if isinstance(val, (int, float)) and not isinstance(val, bool) and 0 <= val <= top:
                    clean[key] = val
            geometry = {"type": kind, "coordinates": _coords(node.get("coordinates"), _DEPTH[kind], budget)}
            out.append({"type": "Feature", "properties": clean, "geometry": geometry})
        else:
            raise ValueError

    try:
        walk(data, {}, 0)
    except (ValueError, TypeError, IndexError, KeyError, OverflowError):
        return []
    return out


def parse_geojson(text: str) -> list[dict]:
    try:
        return clean_geojson(json.loads(text))
    except (ValueError, RecursionError):
        return []


def collect(body: str, meta: dict, path: str) -> MapData:
    """Orte und GeoJSON einer Notiz samt Tags einsammeln."""
    raw = meta.get("tags") or meta.get("tag") or []
    if isinstance(raw, str):
        raw = re.split(r"[,\s]+", raw)
    file_tags = [str(t).lstrip("#") for t in raw if t] if isinstance(raw, list) else []
    file_tags += _BODY_TAG_RE.findall(_FENCED_RE.sub("", body))
    data = MapData(path=path)
    for name, lat, lng, tags in _GEO_LINK_RE.findall(body):
        if point := _point(lat, lng):
            data.markers.append(
                {"lat": point[0], "lng": point[1], "name": name, "tags": _TAG_RE.findall(tags) + file_tags}
            )
    for text, tags in _GEOJSON_RE.findall(body):
        for geo in parse_geojson(text):
            data.shapes.append({"geo": geo, "tags": _TAG_RE.findall(tags) + file_tags})
    loc = meta.get("location")
    if isinstance(loc, list) and len(loc) == 1:
        loc = loc[0]
    if isinstance(loc, list) and len(loc) == 2:
        loc = f"{loc[0]},{loc[1]}"
    if isinstance(loc, str) and (point := geo_href("geo:" + loc.replace(" ", ""))):
        title = path.rsplit("/", 1)[-1].removesuffix(".md")
        data.markers.append({"lat": point[0], "lng": point[1], "name": title, "tags": file_tags})
    return data


def _compile(query: str):
    """Abfrage in eine Testfunktion übersetzen: AND, OR, NOT, Klammern, tag/path/name."""
    tokens, pos = [], 0
    query = query.strip()
    while pos < len(query):
        match = _QUERY_RE.match(query, pos)
        if not match:
            raise QueryError
        paren, oper, key, quoted, plain = match.groups()
        tokens.append(paren or oper or (key, quoted.replace('\\"', '"') if quoted is not None else plain))
        pos = match.end()
        while pos < len(query) and query[pos].isspace():
            pos += 1
    idx = 0

    def peek():
        return tokens[idx] if idx < len(tokens) else None

    def term(depth: int):
        nonlocal idx
        tok = peek()
        if tok is None or tok in ("AND", "OR", ")") or depth > 50:
            raise QueryError
        idx += 1
        if tok == "NOT":
            inner = term(depth + 1)
            return lambda item: not inner(item)
        if tok == "(":
            inner = either(depth + 1)
            if peek() != ")":
                raise QueryError
            idx += 1
            return inner
        key, value = tok
        if key == "tag":
            # Wie im Plugin: Groß-/Kleinschreibung zählt, * ist Platzhalter
            pattern = re.compile(".*".join(re.escape(p) for p in value.lstrip("#").split("*")))
            return lambda item: any(pattern.fullmatch(t) for t in item["tags"])
        needle = value.lower()
        return lambda item: needle in item[key].lower()

    def both(depth: int):
        nonlocal idx
        parts = [term(depth)]
        while peek() == "AND":
            idx += 1
            parts.append(term(depth))
        return lambda item: all(p(item) for p in parts)

    def either(depth: int):
        nonlocal idx
        parts = [both(depth)]
        while peek() == "OR":
            idx += 1
            parts.append(both(depth))
        return lambda item: any(p(item) for p in parts)

    if not tokens:
        return lambda item: True
    test = either(0)
    if idx != len(tokens):
        raise QueryError
    return test


def _html(payload: dict, height: int) -> str:
    blob = html.escape(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    return f'<div class="osmap" style="height:{height}px" data-map="{blob}"></div>\n'


def geojson_html(shapes: list[dict]) -> str:
    return _html({"markers": [], "shapes": shapes, "fit": True}, 400)


def mapview_html(source: str, data: MapData) -> str:
    """Einen mapview-Block rendern."""
    try:
        state = json.loads(source)
    except (ValueError, RecursionError):
        state = None
    if not isinstance(state, dict):
        return '<p class="missing">Karte: Der mapview-Block ist kein gültiges JSON.</p>\n'
    query = str(state.get("query") or "").replace("$filename$", data.path)
    try:
        test = _compile(query)
    except QueryError:
        return (
            '<p class="missing">Karte: Diese Abfrage wird hier nicht unterstützt '
            "(möglich sind tag, path, name, AND, OR, NOT).</p>\n"
        )
    markers = [m for m in data.markers if test({**m, "path": data.path})]
    shapes = [
        s["geo"] for s in data.shapes
        if test({"tags": s["tags"], "path": data.path, "name": s["geo"]["properties"].get("name", "")})
    ]
    if not markers and not shapes:
        return '<p class="missing">Karte: Keine passenden Orte in dieser Notiz.</p>\n'
    payload: dict[str, Any] = {
        "markers": [[m["lat"], m["lng"], m["name"]] for m in markers],
        "shapes": shapes,
        "fit": True,
    }
    center, zoom = state.get("mapCenter"), state.get("mapZoom")
    if not state.get("autoFit") and isinstance(center, dict) and isinstance(zoom, (int, float)):
        point = geo_href(f"geo:{center.get('lat')},{center.get('lng')}")
        if point and 0 <= zoom <= 19:
            payload |= {"fit": False, "center": point, "zoom": zoom}
    height = state.get("embeddedHeight")
    if isinstance(height, bool) or not isinstance(height, (int, float)) or not 100 <= height <= 1500:
        height = 400
    return _html(payload, int(height))
