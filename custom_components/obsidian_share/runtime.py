"""Laufzeitobjekt pro Config-Eintrag: Rechte, Links, Rendern."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import hashlib
from pathlib import Path
import posixpath
import re
import secrets
import time
from urllib.parse import quote

from homeassistant.auth.models import User
from homeassistant.components.http.auth import async_sign_path
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import share_token
from .canvas import CANVAS_CSS, CanvasError, render_canvas, render_image
from .const import API_BASE, CONF_EDITORS, CONF_EXTERNAL_URL, CONF_IMAGE_HOSTS, CONF_READERS, SHORT_BASE
from .render import MODE_PANEL, MODE_PUBLIC, Rendered, canvas_page, esc, public_page, render_note
from .vault import NotFound, Vault, VaultError, file_kind, is_shared, split_frontmatter

PANEL_IMAGE_TTL = timedelta(hours=2)
EMBED_CACHE_TTL = 120
EMBED_CACHE_MAX = 64

# Beim Import gelesen (HA importiert Integrationen im Executor). Der Hash erlaubt
# in der CSP genau dieses eine Skript.
CANVAS_SCRIPT = (
    (Path(__file__).parent / "static" / "canvas_view.js").read_text(encoding="utf-8")
    + '\ndocument.querySelectorAll(".cv").forEach((el) => globalThis.obsidianShareCanvas(el));\n'
)
CANVAS_SCRIPT_HASH = base64.b64encode(
    hashlib.sha256(CANVAS_SCRIPT.encode("utf-8")).digest()
).decode("ascii")


@dataclass
class ShareRuntime:
    """Alles, was Views und Aktionen brauchen."""

    hass: HomeAssistant
    entry: ConfigEntry
    vaults: dict[str, Vault]  # "" = Haupt-Vault, sonst Ordnername
    key: bytes
    store: Store
    link_store: Store
    links: dict[str, dict]  # Kurz-ID → {"v": Vault, "p": Pfad, "e": Ablauf}
    canvas_store: Store
    # Freigaben aller Dateien ohne Frontmatter (Canvas, PDF, Bild)
    canvas_shares: dict[str, dict[str, dict]]  # Vault → Pfad → {"embed": bool}
    _embed_cache: dict[str, tuple[float, list[str]]] = field(default_factory=dict)

    # -- Vaults ------------------------------------------------------------

    def vault_id(self, name: str | None) -> str:
        """Angabe aus API/Aktion in die interne Vault-ID übersetzen."""
        if not name or name == self.vaults[""].name:
            return ""
        if name not in self.vaults:
            raise NotFound
        return name

    def list_vaults(self) -> list[dict[str, str]]:
        return [{"id": vid, "name": vault.name} for vid, vault in self.vaults.items()]

    @property
    def image_hosts(self) -> tuple[str, ...]:
        """Server, von denen externe Bilder geladen werden dürfen."""
        return tuple(self.entry.options.get(CONF_IMAGE_HOSTS, []))

    # -- Freigabestatus ----------------------------------------------------

    def check_shared(self, vid: str, rel: str) -> bool:
        """Blockierend: Ist die Datei freigegeben? Wirft VaultError, wenn sie fehlt."""
        vault = self.vaults[vid]
        if file_kind(rel):
            vault.check_file(rel)
            return rel in self.canvas_shares.get(vid, {})
        text, _ = vault.read_note(rel)
        return is_shared(split_frontmatter(text)[0])

    async def async_set_file_share(self, vid: str, rel: str, enabled: bool, embed: bool) -> None:
        """Freigabe in HA speichern (die Datei selbst bleibt unverändert)."""
        shares = self.canvas_shares.setdefault(vid, {})
        if enabled:
            shares[rel] = {"embed": embed}
        else:
            shares.pop(rel, None)
        self._embed_cache.clear()
        await self.canvas_store.async_save(self.canvas_shares)

    def list_notes(self, vid: str) -> list[dict]:
        """Blockierend: Notizen und Dateien eines Vaults."""
        notes = self.vaults[vid].list_notes()
        shares = self.canvas_shares.get(vid, {})
        for note in notes:
            if note.get("kind"):
                note["shared"] = note["path"] in shares
        return notes

    # -- Rechte ------------------------------------------------------------

    def can_edit(self, user: User | None) -> bool:
        if user is None or not user.is_active:
            return False
        return user.is_admin or user.id in self.entry.options.get(CONF_EDITORS, [])

    def can_read(self, user: User | None) -> bool:
        if self.can_edit(user):
            return True
        return bool(user and user.is_active and user.id in self.entry.options.get(CONF_READERS, []))

    # -- Links -------------------------------------------------------------

    def base_url(self) -> str:
        if url := (self.entry.options.get(CONF_EXTERNAL_URL) or "").strip():
            return url.rstrip("/")
        try:
            return get_url(self.hass, prefer_external=True, allow_cloud=False).rstrip("/")
        except NoURLAvailableError:
            return ""

    async def async_make_link(self, vid: str, rel: str, days: int | None) -> tuple[str, int | None]:
        """Kurzlink anlegen; ein unbegrenzter Link wird je Datei wiederverwendet."""
        now = time.time()
        expires = int(now + days * 86400) if days else None
        for old in [i for i, link in self.links.items() if link["e"] and now > link["e"]]:
            del self.links[old]
        wanted = {"v": vid, "p": rel, "e": expires}
        link_id = next((i for i, link in self.links.items() if link == wanted), None)
        if link_id is None:
            link_id = share_token.new_id()
            self.links[link_id] = wanted
        await self.link_store.async_save(self.links)
        return f"{self.base_url()}{SHORT_BASE}/{link_id}", expires

    async def async_drop_links(self, vid: str, rel: str) -> None:
        """Alle Kurzlinks einer Datei löschen."""
        gone = [i for i, link in self.links.items() if link["v"] == vid and link["p"] == rel]
        for link_id in gone:
            del self.links[link_id]
        if gone:
            await self.link_store.async_save(self.links)

    def _decode(self, token: str) -> tuple[str, int | None, str] | None:
        """Kurz-ID oder alten Token auflösen → (Pfad, Ablauf, Vault)."""
        if link := self.links.get(token):
            if link["e"] and time.time() > link["e"]:
                return None
            return link["p"], link["e"], link["v"]
        return share_token.decode(self.key, token, time.time())

    async def async_rotate_key(self) -> None:
        """Alle Links widerrufen: kurze löschen, alte per neuem Schlüssel."""
        self.key = share_token.new_key()
        self.links.clear()
        await self.store.async_save({"key": self.key.hex()})
        await self.link_store.async_save(self.links)

    # -- Öffentlich --------------------------------------------------------

    def _note_reader(self, vault: Vault):
        def read(rel: str) -> str | None:
            try:
                return vault.read_note(rel)[0]
            except VaultError:
                return None

        return read

    def _open_public(self, token: str) -> tuple[str, str, int | None] | None:
        """Blockierend: Token und Freigabe prüfen → (Vault, Pfad, Ablauf)."""
        decoded = self._decode(token)
        if decoded is None:
            return None
        rel, expires, vid = decoded
        if vid not in self.vaults:
            return None
        try:
            shared = self.check_shared(vid, rel)
        except VaultError:
            return None
        return (vid, rel, expires) if shared else None

    def _load_public(self, token: str) -> tuple[str, Rendered, int | None] | None:
        """Blockierend: Token prüfen, Datei laden und rendern."""
        opened = self._open_public(token)
        if opened is None:
            return None
        vid, rel, expires = opened
        vault = self.vaults[vid]

        def image_url(i: int, _rel: str) -> str:
            return f"{API_BASE}/s/{token}/img/{i}"

        try:
            kind = file_kind(rel)
            if kind == "image":
                vault.check_file(rel)
                rendered = render_image(rel, image_url(0, rel))
            elif kind == "canvas":
                embed = self.canvas_shares.get(vid, {}).get(rel, {}).get("embed", False)
                rendered = render_canvas(
                    vault.read_canvas(rel)[0],
                    canvas_rel=rel,
                    index=vault.file_index(),
                    mode=MODE_PUBLIC,
                    image_url=image_url,
                    read_note=self._note_reader(vault) if embed else None,
                    image_hosts=self.image_hosts,
                )
            else:
                rendered = render_note(
                    vault.read_note(rel)[0],
                    note_rel=rel,
                    index=vault.file_index(),
                    mode=MODE_PUBLIC,
                    image_url=image_url,
                    image_hosts=self.image_hosts,
                )
        except (VaultError, CanvasError):
            return None
        # Bilderliste kurz merken, sonst würde jedes Bild alles neu rendern
        while len(self._embed_cache) >= EMBED_CACHE_MAX:
            self._embed_cache.pop(next(iter(self._embed_cache), None), None)
        self._embed_cache[token] = (time.monotonic(), rendered.embeds)
        return rel, rendered, expires

    def _load_public_pdf(self, token: str) -> tuple[str, bytes] | None:
        opened = self._open_public(token)
        if opened is None or file_kind(opened[1]) != "pdf":
            return None
        try:
            return opened[1], self.vaults[opened[0]].read_pdf(opened[1])
        except VaultError:
            return None

    async def async_public_pdf(self, token: str) -> tuple[str, bytes] | None:
        """(Pfad, Bytes), falls der Link auf ein PDF zeigt."""
        decoded = self._decode(token)
        if decoded is None or file_kind(decoded[0]) != "pdf":
            return None
        return await self.hass.async_add_executor_job(self._load_public_pdf, token)

    async def async_public_page(self, token: str) -> tuple[str, str] | None:
        """(HTML, Art der Seite: note, map oder canvas) oder None."""
        loaded = await self.hass.async_add_executor_job(self._load_public, token)
        if loaded is None:
            return None
        rel, rendered, expires = loaded
        expires_text = None
        if expires:
            expires_text = dt_util.as_local(
                datetime.fromtimestamp(expires, dt_util.UTC)
            ).strftime("%d.%m.%Y %H:%M")
        title = posixpath.splitext(posixpath.basename(rel))[0]
        if file_kind(rel):
            page = canvas_page(title, rendered, expires_text, CANVAS_CSS, CANVAS_SCRIPT)
            return page, "canvas"
        return public_page(title, rendered, expires_text), "map" if rendered.has_map else "note"

    def _load_public_image(self, token: str, idx: int) -> tuple[bytes, str] | None:
        # Freigabe bei jedem Abruf prüfen, auch wenn die Bilderliste gemerkt ist
        opened = self._open_public(token)
        if opened is None:
            return None
        cached = self._embed_cache.get(token)
        if cached and time.monotonic() - cached[0] < EMBED_CACHE_TTL:
            embeds = cached[1]
        else:
            loaded = self._load_public(token)
            if loaded is None:
                return None
            embeds = loaded[1].embeds
        if not 0 <= idx < len(embeds):
            return None
        try:
            return self.vaults[opened[0]].read_image(embeds[idx])
        except VaultError:
            return None

    async def async_public_image(self, token: str, idx: int) -> tuple[bytes, str] | None:
        return await self.hass.async_add_executor_job(self._load_public_image, token, idx)

    # -- Panel -------------------------------------------------------------

    def _signed_file(self, vid: str, rel: str) -> str:
        """Signierte URL, weil <img> und <iframe> keinen Auth-Header senden können."""
        query = f"path={quote(rel, safe='')}"
        if vid:
            query += f"&vault={quote(vid, safe='')}"
        return async_sign_path(self.hass, f"{API_BASE}/file?{query}", PANEL_IMAGE_TTL)

    async def async_panel_note(self, vid: str, rel: str) -> dict:
        """Notiz/Canvas fürs Panel: Rohtext, ETag, HTML. Wirft NotFound."""
        vault = self.vaults[vid]
        kind = file_kind(rel)
        canvas = kind == "canvas"
        if kind in ("pdf", "image"):
            await self.hass.async_add_executor_job(vault.check_file, rel)
            src = self._signed_file(vid, rel)
            if kind == "pdf":
                html = (
                    f'<p><a href="{esc(src)}" target="_blank" rel="noopener">PDF in neuem Tab öffnen</a></p>'
                    f'<iframe class="pdf" src="{esc(src)}" title="{esc(posixpath.basename(rel))}"></iframe>'
                )
            else:
                html = f"<style>{CANVAS_CSS}</style>{render_image(rel, src).html}"
            return {
                "path": rel, "text": "", "etag": "", "html": html, "toc": [],
                "kind": kind, "shared": rel in self.canvas_shares.get(vid, {}),
            }

        def load():
            text, etag = vault.read_canvas(rel) if canvas else vault.read_note(rel)
            return text, etag, vault.file_index()

        text, etag, index = await self.hass.async_add_executor_job(load)

        def image_url(_idx: int, img_rel: str) -> str:
            return self._signed_file(vid, img_rel)

        if canvas:
            # Liest eingebettete Notizen, deshalb im Executor. Bild-URLs erst danach
            # signieren: async_sign_path gehört in den Event-Loop.
            images: list[str] = []
            marker = secrets.token_hex(12)

            def placeholder(idx: int, img_rel: str) -> str:
                if idx == len(images):
                    images.append(img_rel)
                return f"{marker}-{idx}-"

            try:
                rendered = await self.hass.async_add_executor_job(
                    lambda: render_canvas(
                        text, canvas_rel=rel, index=index, mode=MODE_PANEL,
                        image_url=placeholder, read_note=self._note_reader(vault),
                        image_hosts=self.image_hosts,
                    )
                )
                body = re.sub(
                    rf"{marker}-(\d+)-",
                    lambda m: esc(image_url(0, images[int(m.group(1))])),
                    rendered.html,
                )
                html = f"<style>{CANVAS_CSS}</style>{body}"
            except CanvasError:
                html = '<p class="missing">Diese Canvas-Datei ist beschädigt und lässt sich nicht anzeigen.</p>'
            share = self.canvas_shares.get(vid, {}).get(rel)
            return {
                "path": rel, "text": "", "etag": etag, "html": html, "toc": [],
                "kind": "canvas", "shared": share is not None,
                "embed": bool(share and share.get("embed")),
            }

        rendered = render_note(
            text, note_rel=rel, index=index, mode=MODE_PANEL, image_url=image_url,
            image_hosts=self.image_hosts,
        )
        meta, _ = split_frontmatter(text)
        return {
            "path": rel,
            "text": text,
            "etag": etag,
            "html": rendered.html,
            "toc": rendered.toc,
            "shared": is_shared(meta),
        }


__all__ = ["NotFound", "ShareRuntime"]
