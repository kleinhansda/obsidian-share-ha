"""Tests für Token, Vault-Abschottung, Frontmatter und Rendering."""

from __future__ import annotations

import html
import json
import os
import re

import pytest

from obsidian_share import canvas, maps, render, share_token, vault as v


# -- Token -----------------------------------------------------------------


def test_token_roundtrip_and_expiry():
    key = share_token.new_key()
    tok = share_token.encode(key, "Ordner/Notiz.md", 1000)
    assert "Notiz" not in tok
    assert share_token.decode(key, tok, 999) == ("Ordner/Notiz.md", 1000, "")
    assert share_token.decode(key, tok, 1001) is None


def test_token_no_expiry_and_wrong_key():
    key = share_token.new_key()
    tok = share_token.encode(key, "a.md", None)
    assert share_token.decode(key, tok, 10**12) == ("a.md", None, "")
    assert share_token.decode(share_token.new_key(), tok, 0) is None


@pytest.mark.parametrize("bad", ["", "x", "!!!!", "A" * 3000])
def test_token_garbage(bad):
    assert share_token.decode(share_token.new_key(), bad, 0) is None


def test_short_id():
    ids = {share_token.new_id() for _ in range(1000)}
    assert len(ids) == 1000
    assert all(len(i) == share_token.ID_LEN and i.isalnum() for i in ids)


def test_token_tampered():
    key = share_token.new_key()
    tok = share_token.encode(key, "a.md", None)
    flipped = tok[:-2] + ("A" if tok[-2] != "A" else "B") + tok[-1]
    assert share_token.decode(key, flipped, 0) is None


# -- Vault -----------------------------------------------------------------


@pytest.fixture
def vault(tmp_path):
    (tmp_path / "Ordner").mkdir()
    (tmp_path / "Ordner" / "Notiz.md").write_text("---\nha_share: true\n---\n# Titel\n", "utf-8")
    (tmp_path / "Ordner" / "bild.png").write_bytes(b"\x89PNG")
    (tmp_path / ".obsidian").mkdir()
    (tmp_path / ".obsidian" / "geheim.md").write_text("x", "utf-8")
    (tmp_path.parent / "draussen.md").write_text("x", "utf-8")
    os.symlink(tmp_path.parent / "draussen.md", tmp_path / "link.md")
    return v.Vault(str(tmp_path))


@pytest.mark.parametrize(
    "rel",
    ["../draussen.md", "/etc/passwd.md", ".obsidian/geheim.md", "Ordner/../../draussen.md",
     "link.md", "Ordner/bild.png", "", "a\x00.md"],
)
def test_vault_rejects(vault, rel):
    with pytest.raises(v.NotFound):
        vault.read_note(rel)


def test_vault_lists_only_visible(vault):
    paths = [n["path"] for n in vault.list_notes()]
    assert "Ordner/Notiz.md" in paths
    assert not any(p.startswith(".obsidian") for p in paths)
    assert next(n for n in vault.list_notes() if n["path"] == "Ordner/Notiz.md")["shared"]


def test_vault_write_conflict(vault):
    text, etag = vault.read_note("Ordner/Notiz.md")
    new_etag = vault.write_note("Ordner/Notiz.md", text + "neu\n", etag)
    assert new_etag != etag
    with pytest.raises(v.Conflict):
        vault.write_note("Ordner/Notiz.md", "alt", etag)
    leftovers = [p for p in os.listdir(vault.root / "Ordner") if p.endswith(v.TMP_SUFFIX)]
    assert leftovers == []


# -- Frontmatter -----------------------------------------------------------


def test_share_flag_roundtrip():
    text = "---\ntags: [a]\n---\nBody\n"
    on = v.set_share_flag(text, True)
    assert v.is_shared(v.split_frontmatter(on)[0])
    assert "tags: [a]" in on and on.endswith("Body\n")
    off = v.set_share_flag(on, False)
    assert off == text


def test_share_flag_without_frontmatter():
    on = v.set_share_flag("Body\n", True)
    assert on.startswith("---\nha_share: true\n---\n")
    assert v.set_share_flag(on, False) == "Body\n"


# -- Rendering -------------------------------------------------------------


def _render(text, mode=render.MODE_PUBLIC, files=("Ordner/Notiz.md", "Ordner/bild.png", "Andere.md")):
    index = v.FileIndex()
    for rel in files:
        index.all.add(rel)
        index.by_name.setdefault(rel.rsplit("/", 1)[-1].lower(), []).append(rel)
    return render.render_note(
        text, note_rel="Ordner/Notiz.md", index=index, mode=mode, image_url=lambda i, r: f"/img/{i}"
    )


def test_render_no_raw_html():
    out = _render("<script>alert(1)</script>\n\n<img src=x onerror=alert(1)>").html
    assert "<script" not in out and "<img src=x" not in out


def test_render_callout_wikilink_embed_comment():
    out = _render(
        "> [!warning]- Achtung\n> Inhalt\n\n[[Andere|Link]] ![[bild.png|200]] %%geheim%%\n\n# A\n## B\n## B"
    )
    assert 'data-callout="warning"' in out.html and "<details" in out.html
    assert "geheim" not in out.html
    assert 'src="/img/0"' in out.html and 'width="200"' in out.html
    assert out.embeds == ["Ordner/bild.png"]
    assert [t["id"] for t in out.toc] == ["a", "b", "b-1"]
    panel = _render("[[Andere]]", mode=render.MODE_PANEL).html
    assert 'data-note="Andere.md"' in panel


def test_render_external_image_not_loaded():
    out = _render("![x](https://example.com/a.png)").html
    assert "<img" not in out and 'rel="noopener noreferrer nofollow"' in out


def test_render_frontmatter_hidden():
    out = _render("---\nha_share: true\n---\nText").html
    assert "ha_share" not in out


# -- Mehrere Vaults --------------------------------------------------------


def test_token_carries_vault():
    key = share_token.new_key()
    tok = share_token.encode(key, "a.md", None, "family-tree")
    assert share_token.decode(key, tok, 0) == ("a.md", None, "family-tree")


def test_vault_reads_canvas_only_as_canvas(tmp_path):
    (tmp_path / "Baum.canvas").write_text("{}", "utf-8")
    vault = v.Vault(str(tmp_path))
    assert vault.read_canvas("Baum.canvas")[0] == "{}"
    with pytest.raises(v.NotFound):
        vault.read_note("Baum.canvas")
    assert vault.list_notes() == [{"path": "Baum.canvas", "shared": False, "kind": "canvas"}]


# -- Canvas ----------------------------------------------------------------


def _canvas(nodes, edges=(), read=None, mode=render.MODE_PUBLIC):
    index = v.FileIndex()
    for rel in ("P/Oma.md", "P/oma.png"):
        index.all.add(rel)
        index.by_name.setdefault(rel.rsplit("/", 1)[-1].lower(), []).append(rel)
    return canvas.render_canvas(
        json.dumps({"nodes": nodes, "edges": list(edges)}), canvas_rel="Baum.canvas",
        index=index, mode=mode, image_url=lambda i, r: f"/img/{i}", read_note=read,
    )


def _node(**kw):
    return {"id": "a", "type": "text", "x": 0, "y": 0, "width": 100, "height": 50, **kw}


def test_canvas_escapes_everything():
    evil = '"><script>alert(1)</script>'
    out = _canvas(
        [
            _node(text=evil, color=evil, x=evil),
            _node(id="b", type="group", label=evil),
            _node(id="c", type="link", url="javascript:alert(1)"),
            _node(id="d", type="file", file=evil),
            _node(id="e", type="link", url="https://x/" + evil),
        ],
        [{"fromNode": "a", "toNode": "b", "label": evil, "color": evil, "fromSide": evil}],
    ).html
    assert "<script" not in out and 'href="javascript' not in out


def test_canvas_negative_coordinates_and_edges():
    out = _canvas(
        [_node(x=-500, y=-300), _node(id="b", x=100, y=200)],
        [{"fromNode": "a", "fromSide": "bottom", "toNode": "b", "toSide": "top"},
         {"fromNode": "a", "toNode": "fehlt"}],
    ).html
    assert "left:60px;top:60px" in out and "left:660px;top:560px" in out
    assert out.count("<path") == 1 and out.count("<polygon") == 1


def test_canvas_notes_title_only_unless_allowed():
    text = "---\nx: 1\n---\ngeheim ![[oma.png]]\n## Leben\nteil\n## Rest\nmehr"
    node = _node(type="file", file="P/Oma.md")
    closed = _canvas([node])
    assert "Oma" in closed.html and "geheim" not in closed.html and closed.embeds == []
    opened = _canvas([node], read=lambda rel: text)
    assert "geheim" in opened.html and opened.embeds == ["P/oma.png"]
    part = _canvas([{**node, "subpath": "#Leben"}], read=lambda rel: text)
    assert "teil" in part.html and "geheim" not in part.html and "mehr" not in part.html
    block = _canvas([{**node, "subpath": "#^abc"}], read=lambda rel: text)
    assert "geheim" not in block.html


@pytest.mark.parametrize("bad", ["{", "[]", '{"nodes": 1}'])
def test_canvas_invalid(bad):
    with pytest.raises(canvas.CanvasError):
        canvas.render_canvas(bad, canvas_rel="x.canvas", index=v.FileIndex(),
                             mode="public", image_url=lambda i, r: "", read_note=None)


# -- PDF und Bilder --------------------------------------------------------


def test_vault_files(tmp_path):
    (tmp_path / "a.PDF").write_bytes(b"%PDF-1.4")
    (tmp_path / "b.svg").write_text("<svg/>", "utf-8")
    (tmp_path / "c.txt").write_text("x", "utf-8")
    vault = v.Vault(str(tmp_path))
    assert [(n["path"], n["kind"]) for n in vault.list_notes()] == [("a.PDF", "pdf"), ("b.svg", "image")]
    assert vault.read_pdf("a.PDF") == b"%PDF-1.4"
    for bad in ("c.txt", "fehlt.pdf", "../a.pdf"):
        with pytest.raises(v.NotFound):
            vault.check_file(bad)


def test_embedded_pdf_stays_private():
    files = ("Ordner/Notiz.md", "x.pdf")
    public = _render("![[x.pdf]] [[x.pdf]]", files=files)
    assert public.embeds == [] and "href" not in public.html
    assert _render("![[x.pdf]]", mode=render.MODE_PANEL, files=files).html.count('data-note="x.pdf"') == 1


# -- Karten ----------------------------------------------------------------

MAP_NOTE = '''---
tags: [Reise]
---
- [Dom](geo:47.79,13.04) tag:stadt
- [See](geo:47.80,13.27) tag:umland

```geojson
{"type":"Feature","properties":{"name":"Weg","color":"#5b9bd5","x":"<b>"},"geometry":{"type":"LineString","coordinates":[[13.04,47.79],[13.27,47.80]]}}
```
tag:umland

```mapview
{"query": "%s", "autoFit": true, "embeddedHeight": 450}
```
'''


def _maps(query):
    out = _render(MAP_NOTE % query.replace('"', '\\"')).html
    found = re.findall(r'data-map="([^"]*)"', out)
    return out, [json.loads(html.unescape(blob)) for blob in found]


@pytest.mark.parametrize(
    ("query", "names", "shapes"),
    [
        ('path:"Ordner/Notiz" AND tag:#umland', ["See"], 1),
        ("tag:#stadt OR name:see", ["Dom", "See"], 0),
        ("NOT (tag:#stadt)", ["See"], 1),
        ("tag:#Reise", ["Dom", "See"], 1),
        ("tag:#um*", ["See"], 1),
        ("", ["Dom", "See"], 1),
        ('path:"$filename$"', ["Dom", "See"], 1),
    ],
)
def test_map_query(query, names, shapes):
    out, (data,) = _maps(query)
    assert [m[2] for m in data["markers"]] == names and len(data["shapes"]) == shapes
    assert "height:450px" in out and "tag:" not in re.sub(r'data-map="[^"]*"', "", out)


def test_map_messages():
    assert "nicht unterstützt" in _maps("linkedto:x")[0]
    assert "nicht unterstützt" in _maps("tag:#a AND")[0]
    assert "Keine passenden Orte" in _maps("tag:#reise")[0]  # Groß-/Kleinschreibung zählt
    assert "kein gültiges JSON" in _render("```mapview\n{\n```").html
    assert _render("```python\nx\n```").html.startswith("<pre>")


def test_map_is_escaped_and_cleaned():
    evil = '"><script>alert(1)</script>'
    out = _render(f"[{evil}](geo:1,2)\n\n```mapview\n{{}}\n```").html
    assert "<script" not in out
    bad = {"type": "Feature", "properties": {"color": evil, "onclick": "x"},
           "geometry": {"type": "Point", "coordinates": [1, 2]}}
    assert maps.clean_geojson(bad)[0]["properties"] == {}
    for geometry in ({"type": "Point", "coordinates": ["a"]}, {"type": "X"}, {"type": "Point", "coordinates": [1, 999]}):
        assert maps.clean_geojson(geometry) == []


def test_geojson_alone_becomes_map():
    text = MAP_NOTE.split("```mapview")[0]
    assert _render(text).html.count('class="osmap"') == 1
    assert "openstreetmap.org/?mlat=47.79" in _render(text).html


# -- Externe Bilder --------------------------------------------------------


def test_clean_host():
    assert render.clean_host(" https://Fotos.example.org/x?y ") == "fotos.example.org"
    assert render.clean_host("a.example:8443") == "a.example:8443"
    for bad in ("", "http://a.example", "*", "*.example.org", "a.example; script-src *", "a b", "user@a.example"):
        assert render.clean_host(bad) is None


def test_external_images_only_from_allowed_hosts():
    def out(src):
        return render.render_note(
            f"![Foto]({src})", note_rel="n.md", index=v.FileIndex(), mode=render.MODE_PUBLIC,
            image_url=lambda i, r: "", image_hosts=("fotos.example.org",),
        ).html

    assert '<img src="https://fotos.example.org/a?s=1&amp;key=x"' in out("https://fotos.example.org/a?s=1&key=x")
    for src in (
        "http://fotos.example.org/a", "https://evil.example/a", "https://fotos.example.org.evil.example/a",
        "https://fotos.example.org@evil.example/a", "https://evil.example/?fotos.example.org",
        "https://evil.example\\\\@fotos.example.org/a",
    ):
        assert "<img" not in out(src)
    assert "<img" not in _render("![Foto](https://fotos.example.org/a)").html
