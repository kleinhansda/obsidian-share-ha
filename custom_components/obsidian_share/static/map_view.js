// Karten (Leaflet) für <div class="osmap" data-map="…">. Texte aus der Notiz
// landen nur über textContent im DOM, nie als HTML.
globalThis.obsidianShareMaps = (root) => {
  const L = globalThis.L;
  if (!L) return;
  for (const el of root.querySelectorAll(".osmap:not(.leaflet-container)")) {
    let data;
    try { data = JSON.parse(el.dataset.map); } catch (_) { continue; }
    const map = L.map(el, { scrollWheelZoom: false, attributionControl: false });
    L.control.attribution({ prefix: false }).addTo(map);
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a>-Mitwirkende',
      // OpenStreetMap verlangt einen Referer; gesendet wird nur die Domain, nie der Freigabe-Link
      referrerPolicy: "strict-origin-when-cross-origin",
    }).addTo(map);
    const text = (value) => {
      const span = document.createElement("span");
      span.textContent = value;
      return span;
    };
    const all = L.featureGroup();
    for (const shape of data.shapes) {
      const p = shape.properties;
      const layer = L.geoJSON(shape, {
        style: () => ({ color: p.color || "#3388ff", weight: p.weight ?? 3, opacity: p.opacity ?? 0.9 }),
        pointToLayer: (_f, at) => L.circleMarker(at, { radius: 7 }),
      });
      if (p.name) layer.bindPopup(() => text(p.name));
      layer.addTo(all);
    }
    for (const [lat, lng, name] of data.markers) {
      const m = L.circleMarker([lat, lng], { radius: 9, color: "#fff", weight: 2, fillColor: "#7c3aed", fillOpacity: 1 });
      if (name) m.bindPopup(() => text(name)).bindTooltip(() => text(name), { direction: "top", offset: [0, -8] });
      m.addTo(all);
    }
    all.addTo(map);
    const fit = () => {
      if (data.fit) map.fitBounds(all.getBounds(), { padding: [30, 30], maxZoom: 15, animate: false });
      else map.setView(data.center, data.zoom, { animate: false });
    };
    fit();
    // Mausrad zoomt erst nach einem Klick, sonst bleibt man beim Scrollen hängen
    let touched = false;
    map.on("click", () => map.scrollWheelZoom.enable());
    map.on("mouseout", () => map.scrollWheelZoom.disable());
    map.on("dragstart", () => { touched = true; });
    el.addEventListener("pointerdown", () => { touched = true; });
    new ResizeObserver(() => { map.invalidateSize(); if (!touched) fit(); }).observe(el);
  }
};
globalThis.obsidianShareMaps(document);
