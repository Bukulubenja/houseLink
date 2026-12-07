// Leaflet maps: the full map of homes, and the small "approximate area" map on a home's page.
// Every circle is an approximate area; exact locations never reach the browser.
(function () {
  "use strict";
  if (!window.L) return;
  const TILES = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
  const ATTRIBUTION = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';
  const GREEN = "#116149";
  const GOLD = "#cf9536";

  function base(el, lat, lng, zoom, interactive) {
    const map = L.map(el, { scrollWheelZoom: false, dragging: interactive, tap: false })
      .setView([lat, lng], zoom);
    // OSM requires a Referer; send only our origin (never the page path) for tiles.
    L.tileLayer(TILES, { maxZoom: 18, attribution: ATTRIBUTION, referrerPolicy: "strict-origin-when-cross-origin" }).addTo(map);
    return map;
  }

  function popup(point) {
    // Built with DOM nodes, never innerHTML: titles are user-entered text.
    const card = document.createElement("a");
    card.className = "map-card";
    card.href = point.url;
    if (point.photo) {
      const img = document.createElement("img");
      img.src = point.photo; img.alt = "";
      card.appendChild(img);
    }
    const text = document.createElement("span");
    const title = document.createElement("strong");
    title.textContent = point.title;
    const meta = document.createElement("span");
    meta.textContent = point.area + " · " + point.rent + (point.sample ? " · Sample" : "");
    text.append(title, meta);
    card.appendChild(text);
    return card;
  }

  const full = document.getElementById("homes-map");
  if (full) {
    const points = JSON.parse(document.getElementById("map-points").textContent);
    const map = base(full, +full.dataset.lat, +full.dataset.lng, +full.dataset.zoom, true);
    const radius = +full.dataset.radius;
    const bounds = [];
    points.forEach((p) => {
      const colour = p.sample ? GOLD : GREEN;
      L.circle([p.lat, p.lng], { radius, color: colour, fillColor: colour, fillOpacity: 0.25, weight: 2 })
        .addTo(map).bindPopup(popup(p), { minWidth: 220 });
      bounds.push([p.lat, p.lng]);
    });
    if (bounds.length > 1) map.fitBounds(bounds, { padding: [40, 40], maxZoom: 15 });
  }

  const mini = document.getElementById("home-map");
  if (mini) {
    const lat = +mini.dataset.lat, lng = +mini.dataset.lng;
    const map = base(mini, lat, lng, 14, true);
    L.circle([lat, lng], { radius: +mini.dataset.radius, color: GREEN, fillColor: GREEN, fillOpacity: 0.2, weight: 2 }).addTo(map);
  }
})();
