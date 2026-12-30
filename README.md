# Obsidian Share für Home Assistant

Custom Integration, die Notizen aus einem Obsidian-Vault auf dem Home-Assistant-Host

- als **öffentlichen Nur-Lese-Link** teilt (optional mit Ablaufdatum) und
- in einem **Seitenleisten-Panel** lesbar und bearbeitbar macht (hinter dem HA-Login, mit Rechten pro Nutzer).

Gedacht als selbst gehostete Alternative zu Share-Diensten: kein zusätzlicher Container, kein Reverse Proxy, die Links laufen über die externe URL von Home Assistant.

## Funktionen

- Freigabe per Frontmatter `ha_share: true`. Flag entfernen beendet die Freigabe sofort.
- Kurze Links (`/api/o/` plus zwölf zufällige Zeichen). Pfad und Ablauf liegen in Home Assistant und sind im Link nicht sichtbar.
- Aktion `obsidian_share.rotate_key` widerruft alle Links auf einmal.
- Aktion `obsidian_share.get_link` für Automationen und Skripte (liefert die URL als Antwort).
- Panel: Notizbaum mit Suche, gerenderte Ansicht mit Inhaltsverzeichnis, Callouts, Wikilinks, eingebetteten Bildern und Aufgaben, Editor mit Konflikterkennung.
- Rechte: Admins dürfen alles, weitere Nutzer als „bearbeiten“ oder „nur lesen“ eintragbar, alle anderen haben keinen Zugriff.

## Architektur

```mermaid
flowchart TD
  A["Öffentlicher Link<br>/api/o/id"] -->|"GET, ohne Login"| B["PublicNoteView<br>PublicImageView"]
  P["Panel<br>static/panel.js"] -->|"HA-Token"| D["TreeView, NoteView<br>ShareView, FileView"]
  B --> R["runtime.py<br>Rechte, Links, Rendern"]
  D --> R
  R --> T["share_token.py<br>Link-IDs, alte Token"]
  R --> M["render.py<br>Markdown zu HTML"]
  R --> V["vault.py<br>Dateizugriff, ETag, Frontmatter"]
  V --> F[("Vault-Ordner")]
  T -.-> K[(".storage/obsidian_share.key")]
```

| Modul | Aufgabe |
| :-- | :-- |
| `__init__.py` | Einrichtung, Aktionen `get_link` und `rotate_key`, Panel- und Static-Registrierung |
| `config_flow.py` | Vault-Pfad beim Einrichten, Optionen für Rechte und externe URL |
| `views.py` | HTTP-Endpunkte: zwei öffentliche (Notiz, Bild), vier mit HA-Login (Baum, Notiz, Freigabe, Datei) |
| `runtime.py` | Rechteprüfung, Link-Erzeugung, Rendern für Panel und öffentliche Seite |
| `share_token.py` | Zufällige Link-IDs; liest außerdem die verschlüsselten Token alter Links |
| `vault.py` | Abgeschotteter Dateizugriff, atomares Schreiben mit ETag, Frontmatter |
| `render.py` | Obsidian-Markdown zu HTML ohne Roh-HTML, plus öffentliche Seite |
| `static/panel.js` | Seitenleisten-Panel als Web Component, ohne Build-Schritt |

Die Links liegen in `.storage/obsidian_share.links`, der Schlüssel für Links aus Versionen vor 0.3 in `.storage/obsidian_share.key`, beides nicht im Integrationsordner. Ein Update per HACS lässt Links daher gültig, `rotate_key` oder das Entfernen der Integration macht sie ungültig.

## Installation (HACS)

1. HACS → Menü (⋮) → **Benutzerdefinierte Repositories** → `https://github.com/kleinhansda/obsidian-share-ha`, Typ **Integration**.
2. „Obsidian Share“ installieren und Home Assistant neu starten.
3. Einstellungen → Geräte & Dienste → Integration hinzufügen → **Obsidian Share** → Vault-Pfad angeben (Standard `/share/syncthing/obsidian_vault`).
4. Optional in den Optionen: Bearbeiter, Leser und eine abweichende externe URL für Links.

> [!WARNING]
> Wenn die Integration vorher manuell nach `/config/custom_components/obsidian_share/` kopiert wurde, ersetzt HACS diesen Ordner vollständig. Vorher ein HA-Backup anlegen. Links und Schlüssel liegen in `.storage` und bleiben erhalten, bestehende Links funktionieren also weiter.

## Mehrere Vaults

Einstellungen → Geräte & Dienste → Obsidian Share → **Konfigurieren** → „Weitere Vaults“: je Eintrag ein vollständiger Ordnerpfad. Im Panel erscheint dann oben links eine Vault-Auswahl.

- Die Rechte (Bearbeiter, Leser) gelten für **alle** Vaults.
- Der Ordnername ist die Kennung des Vaults in den Links: Er muss eindeutig sein, und nach einem Umbenennen des Ordners sind dessen Links ungültig.
- Bestehende Links aus älteren Versionen zeigen weiter auf den Haupt-Vault.

## Canvas

`.canvas`-Dateien werden im Panel und über öffentliche Links angezeigt: Text-, Datei-, Link- und Gruppen-Elemente, Farben, Verbindungen mit Beschriftung, Verschieben und Zoomen (Maus und Touch). Nur Anzeige, keine Bearbeitung.

- Die Freigabe liegt in Home Assistant (`.storage/obsidian_share.canvas_shares`), die Canvas-Datei bleibt unverändert.
- Eingebettete Notizen erscheinen öffentlich nur mit Titel. Ihr Inhalt wird erst mit der Option „Inhalte … mit veröffentlichen“ im Freigabe-Dialog sichtbar, auch ohne `ha_share: true` in diesen Notizen. Eingebettete Bilder sind immer sichtbar.
- Webseiten-Elemente werden als Link gezeigt, PDFs und andere Dateien nur mit Namen.
- Öffentliche Canvas-Seiten enthalten ein eigenes Skript für Zoom und Verschieben; die CSP erlaubt per Hash nur dieses.

## Karten

Blöcke des Plugins Map View werden in Notizen als Karte angezeigt, im Panel und über öffentliche Links: `mapview`, `geojson` und `[Name](geo:lat,lng) tag:abc`.

- Abfragen: `tag`, `path`, `name`, `AND`, `OR`, `NOT` und Klammern. Andere Operatoren werden mit einem Hinweis übersprungen.
- Gezeigt werden nur Orte aus der Notiz selbst, damit eine freigegebene Notiz keine Orte aus privaten Notizen verrät.
- Die Kartenkacheln lädt der Browser direkt von OpenStreetMap. OpenStreetMap sieht dabei die IP-Adresse des Betrachters, den Kartenausschnitt und die Domain, aber nicht den Freigabe-Link.
- Die Kartenbibliothek [Leaflet](https://leafletjs.com) (BSD-2-Clause) liegt der Integration bei.

## Externe Bilder

Externe Bilder (`![](https://…)`) erscheinen standardmäßig nur als Link. Unter **Konfigurieren** → „Erlaubte Bild-Server“ lassen sich Server eintragen, deren Bilder angezeigt werden, z. B. eine eigene Fotoverwaltung. Das gilt auch für öffentliche Links: Der Browser des Betrachters lädt die Bilder direkt von dort, ohne Referer. Nur https.

## PDFs und Bilder

PDFs und Bilder (SVG, PNG, JPG, GIF, WebP) aus dem Vault lassen sich im Panel ansehen und einzeln freigeben. Bilder erscheinen im Notizbaum erst mit „Bilder anzeigen“, freigegebene immer.

- **PDF:** Der Link liefert das PDF selbst, angezeigt vom Browser. Browser ohne PDF-Ansicht laden es herunter. Maximal 50 MB.
- **Bild:** Der Link öffnet eine Seite mit Zoom und Verschieben. Maximal 15 MB.
- PDFs, die in einer freigegebenen Notiz oder einem Canvas eingebettet sind, bleiben öffentlich nur mit Namen sichtbar. Sie müssen eigens freigegeben werden.
- Wird eine Datei unter demselben Namen ersetzt, zeigt der bestehende Link die neue Fassung.

## Benutzung

Im Panel „Obsidian“ eine Notiz öffnen → **Teilen …** → Gültigkeit wählen → Link kopieren.

Per Aktion:

```yaml
action: obsidian_share.get_link
data:
  path: Projekte/Beispiel.md
  days: 30
response_variable: link
```

Die Notiz muss dafür `ha_share: true` im Frontmatter haben.

## Sicherheit

Der öffentliche Endpunkt `/api/obsidian_share/s/<token>` ist ohne Login erreichbar. Deshalb:

- nur GET, nur Notizen mit `ha_share: true` und in Home Assistant freigegebene Dateien (Canvas, PDF, Bild)
- Pfade strikt auf den Vault begrenzt, versteckte Ordner (`.obsidian`, `.trash`, `.stfolder`) und Symlinks nach außen unsichtbar
- ungültige, abgelaufene und nicht freigegebene Links liefern dieselbe 404-Seite
- Bilder nur, wenn die freigegebene Notiz sie selbst einbettet, adressiert per Index
- Roh-HTML in Notizen wird nie ausgegeben, `%%Kommentare%%` werden entfernt, externe Bilder nur von ausdrücklich erlaubten Servern geladen
- CSP ohne Skripte (Ausnahmen: Canvas-, Bild- und Kartenseiten, siehe oben; PDFs werden ohne Sandbox ausgeliefert, damit die Browser sie anzeigen), SVGs in einer CSP-Sandbox, `Referrer-Policy: no-referrer`, `noindex`

## Hinweise zu Syncthing

Beim Speichern schreibt die Integration atomar über eine Temp-Datei `.os-*.tmp` im selben Ordner. Damit Syncthing diese nicht mitsynchronisiert, in die `.stignore` des Vaults eintragen:

```
.os-*.tmp
```

Empfohlen außerdem: Dateiversionierung für den Vault-Ordner in Syncthing aktivieren.

## Entwicklung

```bash
pip install pytest pyyaml cryptography markdown-it-py mdit-py-plugins
pytest -q tests
```

Die Tests decken Token, Vault-Abschottung, Frontmatter und Rendering ab und laufen ohne Home Assistant.

## Umsetzungsstand

Version 0.6.0, Stand 30.12.2026.

**Erledigt**

- Alle Module, Panel, Optionen für Rechte und externe URL, Aktionen `get_link` und `rotate_key`, Übersetzungen (de, en), HACS-Struktur.
- 46 automatische Tests für `share_token`, `vault`, `render` und `canvas` (Token-Manipulation, Pfad-Ausbrüche, Symlinks, ETag-Konflikt, Frontmatter, XSS-Schutz, Callouts, Wikilinks). Sie laufen in der CI ohne Home Assistant.
- Panel-Logik in einem simulierten HA (jsdom) durchgespielt: Notizbaum, Öffnen, Teilen, Speichern mit ETag, Wikilink-Navigation.

**Offen**

- [ ] Installation und Test auf einem echten Home Assistant (2026.x): Config Flow, Panel-Registrierung, öffentlicher Link von außen.
- [ ] Integrationstests in die CI aufnehmen. Version 0.6.0 wurde lokal gegen Home Assistant 2026.2.3 durchgespielt (Optionen, Panel-API, Links, Widerruf), der Test liegt noch nicht im Repo.
- [ ] Sichtprüfung des Panels im echten Frontend, Desktop und Handy.
- [ ] Repo-Topics auf GitHub setzen (z. B. `home-assistant`, `hacs`, `obsidian`), sonst schlägt der HACS-Check fehl.
- [ ] Release `v0.6.0` anlegen, damit HACS Versionen anbietet statt des letzten Commits.
- [ ] Brand-Icons für die Home-Assistant-Brands-Anzeige (im HACS-Check derzeit ignoriert).
- [ ] Betrieb: `.os-*.tmp` in die `.stignore` des Vaults und Syncthing-Dateiversionierung aktivieren (siehe oben).

## Lizenz

MIT
