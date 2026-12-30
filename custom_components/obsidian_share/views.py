"""HTTP-Endpunkte: öffentlicher Lese-Link und Panel-API."""

from __future__ import annotations

from http import HTTPStatus
import posixpath
from typing import Any
from urllib.parse import quote

from aiohttp import web
import voluptuous as vol

from homeassistant.components.http import KEY_HASS_USER, HomeAssistantView
from homeassistant.core import HomeAssistant

from .const import API_BASE, DOMAIN, MAX_SHARE_DAYS, SHORT_BASE, VERSION
from .render import NOT_FOUND_PAGE
from .runtime import CANVAS_SCRIPT_HASH, ShareRuntime
from .vault import Conflict, NotFound, TooLarge, VaultError, file_kind, is_shared, set_share_flag, split_frontmatter

PUBLIC_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}
CANVAS_HEADERS = {
    **PUBLIC_HEADERS,
    "Content-Security-Policy": (
        PUBLIC_HEADERS["Content-Security-Policy"] + f"; script-src 'sha256-{CANVAS_SCRIPT_HASH}'"
    ),
}
# Karten: Leaflet aus der Integration, Kacheln direkt von OpenStreetMap
MAP_HEADERS = {
    **PUBLIC_HEADERS,
    "Content-Security-Policy": (
        "default-src 'none'; img-src 'self' data: https://tile.openstreetmap.org; "
        "style-src 'self' 'unsafe-inline'; script-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}
PAGE_HEADERS = {"note": PUBLIC_HEADERS, "canvas": CANVAS_HEADERS, "map": MAP_HEADERS}
# SVG kann Skripte enthalten: beim direkten Aufruf durch CSP-Sandbox entschärfen
IMAGE_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


# Ohne CSP-Sandbox: die eingebauten PDF-Betrachter der Browser laden darin nicht
PDF_HEADERS = {
    "Content-Security-Policy": "frame-ancestors 'self'",
    "X-Content-Type-Options": "nosniff",
    "X-Robots-Tag": "noindex, nofollow",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def _page_headers(kind: str, image_hosts: tuple[str, ...]) -> dict[str, str]:
    headers = dict(PAGE_HEADERS[kind])
    if image_hosts:
        allowed = " ".join(f"https://{host}" for host in image_hosts)
        csp = headers["Content-Security-Policy"]
        headers["Content-Security-Policy"] = csp.replace("img-src 'self'", f"img-src 'self' {allowed}", 1)
    return headers


def _pdf_response(rel: str, data: bytes) -> web.Response:
    name = quote(posixpath.basename(rel), safe="")
    return web.Response(
        body=data, content_type="application/pdf",
        headers={**PDF_HEADERS, "Content-Disposition": f"inline; filename*=UTF-8''{name}"},
    )


def _runtime(hass: HomeAssistant) -> ShareRuntime | None:
    return hass.data.get(DOMAIN)


def _not_found() -> web.Response:
    return web.Response(
        text=NOT_FOUND_PAGE,
        content_type="text/html",
        status=HTTPStatus.NOT_FOUND,
        headers=PUBLIC_HEADERS,
    )


class _Base(HomeAssistantView):
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass


class PublicNoteView(_Base):
    """Öffentlich: eine freigegebene Notiz, nur lesen."""

    url = f"{API_BASE}/s/{{token}}"
    name = "api:obsidian_share:public"
    requires_auth = False

    async def get(self, request: web.Request, token: str) -> web.Response:
        runtime = _runtime(self.hass)
        if runtime and (pdf := await runtime.async_public_pdf(token)):
            return _pdf_response(*pdf)
        page = await runtime.async_public_page(token) if runtime else None
        if page is None:
            return _not_found()
        html, kind = page
        return web.Response(
            text=html, content_type="text/html",
            headers=_page_headers(kind, runtime.image_hosts),
        )


class ShortNoteView(PublicNoteView):
    """Kurzer Link auf dieselbe Seite.

    Liegt unter /api, weil der Service Worker des HA-Frontends andere Pfade
    zwischenspeichert und beendete Freigaben dann noch zeigen könnte.
    """

    url = f"{SHORT_BASE}/{{token}}"
    name = "api:obsidian_share:short"


class PublicImageView(_Base):
    """Öffentlich: ein Bild, das die freigegebene Notiz selbst einbettet."""

    url = f"{API_BASE}/s/{{token}}/img/{{idx:\\d{{1,4}}}}"
    name = "api:obsidian_share:public_image"
    requires_auth = False

    async def get(self, request: web.Request, token: str, idx: str) -> web.Response:
        runtime = _runtime(self.hass)
        image = await runtime.async_public_image(token, int(idx)) if runtime else None
        if image is None:
            return _not_found()
        data, ctype = image
        return web.Response(body=data, content_type=ctype, headers=IMAGE_HEADERS)


class _PanelView(_Base):
    requires_auth = True

    def _ctx(self, request: web.Request, *, edit: bool = False):
        runtime = _runtime(self.hass)
        if runtime is None:
            raise web.HTTPServiceUnavailable
        user = request[KEY_HASS_USER]
        allowed = runtime.can_edit(user) if edit else runtime.can_read(user)
        if not allowed:
            raise web.HTTPForbidden
        return runtime, user

    @staticmethod
    def _error(err: VaultError) -> web.Response:
        if isinstance(err, Conflict):
            return HomeAssistantView.json(
                {"error": "conflict", "etag": err.etag}, HTTPStatus.CONFLICT
            )
        if isinstance(err, TooLarge):
            return HomeAssistantView.json({"error": "too_large"}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        return HomeAssistantView.json({"error": "not_found"}, HTTPStatus.NOT_FOUND)

    @staticmethod
    async def _body(request: web.Request, schema: vol.Schema) -> dict[str, Any]:
        try:
            return schema(await request.json())
        except (ValueError, vol.Invalid) as err:
            raise web.HTTPBadRequest(text=str(err)) from err


class TreeView(_PanelView):
    """Alle Notizen mit Freigabestatus."""

    url = f"{API_BASE}/tree"
    name = "api:obsidian_share:tree"

    async def get(self, request: web.Request) -> web.Response:
        runtime, user = self._ctx(request)
        try:
            vid = runtime.vault_id(request.query.get("vault"))
        except VaultError as err:
            return self._error(err)
        notes = await self.hass.async_add_executor_job(runtime.list_notes, vid)
        return self.json(
            {
                "notes": notes,
                "can_edit": runtime.can_edit(user),
                "vault": vid,
                "vaults": runtime.list_vaults(),
                "version": VERSION,
            }
        )


SAVE_SCHEMA = vol.Schema({vol.Required("path"): str, vol.Required("text"): str, vol.Required("etag"): str, vol.Optional("vault", default=""): str})
SHARE_SCHEMA = vol.Schema(
    {
        vol.Required("path"): str,
        vol.Required("enabled"): bool,
        vol.Optional("vault", default=""): str,
        vol.Optional("embed", default=False): bool,
        vol.Optional("etag"): vol.Any(None, str),
        vol.Optional("days"): vol.Any(None, vol.All(int, vol.Range(min=1, max=MAX_SHARE_DAYS))),
    }
)


class NoteView(_PanelView):
    """Notiz lesen (gerendert + roh) und speichern."""

    url = f"{API_BASE}/note"
    name = "api:obsidian_share:note"

    async def get(self, request: web.Request) -> web.Response:
        runtime, user = self._ctx(request)
        try:
            vid = runtime.vault_id(request.query.get("vault"))
            data = await runtime.async_panel_note(vid, request.query.get("path", ""))
        except VaultError as err:
            return self._error(err)
        data["can_edit"] = runtime.can_edit(user)
        return self.json(data)

    async def put(self, request: web.Request) -> web.Response:
        runtime, _ = self._ctx(request, edit=True)
        body = await self._body(request, SAVE_SCHEMA)
        try:
            vault = runtime.vaults[runtime.vault_id(body["vault"])]
            etag = await self.hass.async_add_executor_job(
                vault.write_note, body["path"], body["text"], body["etag"]
            )
        except VaultError as err:
            return self._error(err)
        return self.json({"etag": etag})


class ShareView(_PanelView):
    """Freigabe setzen/beenden und Link erzeugen."""

    url = f"{API_BASE}/share"
    name = "api:obsidian_share:share"

    async def post(self, request: web.Request) -> web.Response:
        runtime, _ = self._ctx(request, edit=True)
        body = await self._body(request, SHARE_SCHEMA)
        path, enabled = body["path"], body["enabled"]

        try:
            vid = runtime.vault_id(body["vault"])
        except VaultError as err:
            return self._error(err)
        vault = runtime.vaults[vid]

        def apply() -> str:
            if file_kind(path):
                vault.check_file(path)
                return ""
            text, etag = vault.read_note(path)
            if body.get("etag") and body["etag"] != etag:
                raise Conflict(etag)
            meta, _ = split_frontmatter(text)
            if is_shared(meta) == enabled:
                return etag
            return vault.write_note(path, set_share_flag(text, enabled), etag)

        try:
            etag = await self.hass.async_add_executor_job(apply)
        except VaultError as err:
            return self._error(err)
        if file_kind(path):
            await runtime.async_set_file_share(vid, path, enabled, body["embed"])
        result: dict[str, Any] = {"etag": etag, "shared": enabled}
        if enabled:
            result["url"], result["expires"] = await runtime.async_make_link(
                vid, path, body.get("days")
            )
        else:
            await runtime.async_drop_links(vid, path)
        return self.json(result)


class FileView(_PanelView):
    """Bild oder PDF für das Panel (per signierter URL)."""

    url = f"{API_BASE}/file"
    name = "api:obsidian_share:file"

    async def get(self, request: web.Request) -> web.Response:
        runtime, _ = self._ctx(request)
        try:
            vault = runtime.vaults[runtime.vault_id(request.query.get("vault"))]
            path = request.query.get("path", "")
            if file_kind(path) == "pdf":
                data = await self.hass.async_add_executor_job(vault.read_pdf, path)
                return _pdf_response(path, data)
            data, ctype = await self.hass.async_add_executor_job(vault.read_image, path)
        except (NotFound, VaultError):
            raise web.HTTPNotFound from None
        headers = {**IMAGE_HEADERS, "Cache-Control": "private, max-age=600"}
        return web.Response(body=data, content_type=ctype, headers=headers)


ALL_VIEWS = (PublicNoteView, ShortNoteView, PublicImageView, TreeView, NoteView, ShareView, FileView)
