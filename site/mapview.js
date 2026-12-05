/** Map of target stations near TÜV SÜD: the selected one, its drive-time area (isochrone), TÜV SÜD and other targets within the limit. */

import { h, clear } from "./dom.js";
import { TUEV } from "./model.js";

/** Straight-line search radius used by the collector for OSM surroundings (NEARBY_RADIUS_KM). */
export const RADIUS_KM = 15;
const ORG_COLORS = { "GTÜ": "#1f5fbf", "KÜS": "#2e9e5b", "FSP": "#7b4fbf", "TÜV NORD": "#e08a1e" };
const TARGET_COLOR = "#d6342c";
const TUEV_COLOR = "#00549f";

/** Public Valhalla server of FOSSGIS (OpenStreetMap data, no traffic); at most one request per second. */
const ISOCHRONE_URL = "https://valhalla1.openstreetmap.de/isochrone";
const areas = new Map();
let lastRequest = 0;

/** Drive-time area as GeoJSON, cached per station and minutes; requests are spaced at least one second apart. */
async function driveArea(lat, lon, minutes) {
  const key = `${lat},${lon},${minutes}`;
  if (!areas.has(key)) {
    const wait = Math.max(0, lastRequest + 1000 - Date.now());
    lastRequest = Date.now() + wait;
    const query = JSON.stringify({ locations: [{ lat, lon }], costing: "auto", contours: [{ time: minutes }], polygons: true });
    areas.set(key, new Promise((r) => setTimeout(r, wait))
      .then(() => fetch(`${ISOCHRONE_URL}?json=${encodeURIComponent(query)}`))
      .then((response) => { if (!response.ok) throw new Error(`HTTP ${response.status}`); return response.json(); })
      .catch((error) => { areas.delete(key); throw error; }));
  }
  return areas.get(key);
}

const number = (value) => (value === "" || value == null ? NaN : Number(value));

/** Places of one category seen from the selected station: inside / beyond the limit (raw minutes) and without a route. */
export function stationsAround(rows, minutes, category = "network_station") {
  const own = rows.filter((r) => r.nb_category === category);
  const routed = own.filter((r) => !Number.isNaN(number(r.drive_minutes))).sort((a, b) => number(a.drive_minutes) - number(b.drive_minutes));
  return {
    inside: routed.filter((r) => number(r.drive_minutes) <= minutes),
    beyond: routed.filter((r) => number(r.drive_minutes) > minutes),
    noRoute: own.filter((r) => Number.isNaN(number(r.drive_minutes))),
  };
}

export function initMap(root, model, state, actions) {
  const byId = new Map(model.stations.map((r) => [r.location_id, r]));
  const located = (r) => !Number.isNaN(number(r.lat)) && !Number.isNaN(number(r.lon));
  const mapBox = h("div", { id: "map", role: "region", "aria-label": "Map of target stations and TÜV SÜD stations" });
  const message = h("p", { class: "alert", hidden: true });
  const results = h("div", { class: "results" });
  const slider = h("input", { type: "range", id: "m-min", min: 5, max: 60, step: 1, oninput: (e) => actions.mapState({ mm: Number(e.target.value) }) });
  const sliderLabel = h("output", { for: "m-min" });
  const ring = h("input", { type: "checkbox", id: "m-ring", onchange: (e) => actions.mapState({ ring: e.target.checked ? "" : "off" }) });
  const areaNote = h("p", { class: "muted small", "aria-live": "polite" });
  root.append(h("div", { class: "map-controls" },
    h("label", { class: "field" }, "Max drive time (minutes) ", sliderLabel, slider),
    h("label", { class: "field check" }, ring, ` Show ${RADIUS_KM} km straight-line radius`)),
    message, areaNote,
    h("div", { class: "map-grid" }, mapBox, results),
    h("p", { class: "warning" }, "Only target stations with a TÜV SÜD station within the chosen drive time are shown (filter \"TÜV SÜD nearby\"). ",
      "TÜV SÜD stations (blue squares) come from OpenStreetMap, which may miss some; TÜV SÜD's own site list is not connected yet. ",
      "Minutes and the shaded area both come from Valhalla (FOSSGIS, OpenStreetMap roads, no live traffic). ",
      "The dashed ring is straight-line distance, not drive time."));

  let map = null, layer = null, areaLayer = null, picked = null, fitted = null, areaTimer = null;
  const markers = new Map();

  function ensureMap() {
    if (map) return true;
    if (typeof L === "undefined") {
      message.hidden = false;
      message.textContent = "The map library could not be loaded (offline?). The lists still work.";
      return false;
    }
    map = L.map(mapBox).setView([49.0134, 12.1016], 9);
    const tiles = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, attribution: "© OpenStreetMap contributors (ODbL) · drive times and area: Valhalla / FOSSGIS" }).addTo(map);
    tiles.once("tileerror", () => { message.hidden = false; message.textContent = "Map tiles could not be loaded. The lists still work."; });
    areaLayer = L.layerGroup().addTo(map);
    layer = L.layerGroup().addTo(map);
    return true;
  }

  function pick(id) {
    picked = id;
    draw();
    document.querySelector(`[data-ref="${CSS.escape(id)}"]`)?.scrollIntoView({ block: "nearest" });
    if (markers.has(id)) { map?.panTo(markers.get(id).getLatLng()); markers.get(id).openPopup(); }
  }

  function card(r) {
    const tuev = r.nb_category === TUEV;
    const other = byId.get(r.nb_osm_ref) ?? {};
    const minutes = number(r.drive_minutes);
    return h("div", { class: "nb" + (r.nb_osm_ref === picked ? " on" : ""), "data-ref": r.nb_osm_ref },
      tuev ? h("span", { class: "tsd-mark", "aria-hidden": "true" }) : h("span", { class: "dot", style: `background:${ORG_COLORS[other.organization] ?? "#999"}` }),
      h("button", { class: "nb-main linkish", onclick: () => pick(r.nb_osm_ref) },
        h("strong", {}, r.nb_name || r.nb_osm_ref), h("small", {}, `${tuev ? "TÜV SÜD · OpenStreetMap" : other.organization ?? ""} · ${r.nb_address || "no address"}`)),
      h("span", { class: "nb-time" }, Number.isNaN(minutes) ? "no route" : `${minutes.toFixed(1)} min`,
        h("small", {}, Number.isNaN(number(r.drive_km)) ? "" : `${number(r.drive_km).toFixed(1)} km`),
        tuev ? null : h("button", { class: "ghost small", onclick: () => actions.select(r.nb_osm_ref) }, "Open")));
  }

  function tuevMarker(site, strong) {
    const icon = L.divIcon({ className: "tsd-icon" + (strong ? "" : " faint") + (site.id === picked ? " on" : ""), iconSize: [14, 14] });
    const m = L.marker([site.lat, site.lon], { icon, keyboard: false, title: site.name || "TÜV SÜD" })
      .bindPopup(h("div", {}, h("strong", {}, site.name || "TÜV SÜD"), h("br"), site.address || "no address in OpenStreetMap", h("br"), h("small", {}, "© OpenStreetMap contributors")))
      .addTo(layer);
    markers.set(site.id, m);
  }

  function marker(row, style, popup) {
    const m = L.circleMarker([number(row.lat), number(row.lon)], style).bindPopup(popup).addTo(layer);
    markers.set(row.location_id, m);
    return m;
  }

  function draw() {
    const target = byId.get(state.id);
    const around = target ? model.nearby.get(target.location_id) ?? [] : [];
    const { inside, beyond, noRoute } = stationsAround(around, state.mm);
    const tuev = stationsAround(around, state.mm, TUEV);
    const visible = actions.visible().filter(located);
    sliderLabel.textContent = `${state.mm} min${state.mm === 15 ? " (PDF default)" : ""}`;
    slider.value = state.mm;
    ring.checked = state.ring !== "off";
    clear(results);
    if (!target) results.append(h("p", { class: "empty" }, `${visible.length} target stations have a TÜV SÜD station within ${state.mm} min. `,
      "Pick one to see the TÜV SÜD stations and other targets within the drive-time limit."));
    else {
      results.append(h("h3", {}, `${tuev.inside.length} TÜV SÜD stations within ${state.mm} min`),
        tuev.inside.length ? h("div", {}, tuev.inside.map(card)) : h("p", { class: "empty" }, "No TÜV SÜD station in OpenStreetMap is inside this limit."),
        h("h3", {}, `${inside.length} other target stations within ${state.mm} min`, beyond.length ? h("small", { class: "muted" }, ` · ${beyond.length} farther`) : null),
        inside.length ? h("div", {}, inside.map(card)) : h("p", { class: "empty" }, "None of the other target stations is inside this limit."));
      if (noRoute.length + tuev.noRoute.length) results.append(h("h3", {}, `${noRoute.length + tuev.noRoute.length} without a route`), h("div", {}, [...tuev.noRoute, ...noRoute].map(card)));
    }
    if (!ensureMap()) return;
    layer.clearLayers(); markers.clear();
    const shown = new Set(inside.map((r) => r.nb_osm_ref));
    const tuevShown = new Set(tuev.inside.map((r) => r.nb_osm_ref));
    for (const site of model.tuevSites) tuevMarker(site, !target || tuevShown.has(site.id));
    for (const row of target ? visible.filter((r) => shown.has(r.location_id)) : visible) {
      if (row.location_id === state.id) continue;
      const near = !target || shown.has(row.location_id);
      marker(row, { radius: row.location_id === picked ? 9 : 7, color: ORG_COLORS[row.organization] ?? "#999", weight: row.location_id === picked ? 3 : 1, fillOpacity: near ? 0.85 : 0.2 },
        h("div", {}, h("strong", {}, row.company_name || row.location_id), h("br"), row.organization)).on("click", () => (target ? pick(row.location_id) : actions.select(row.location_id)));
    }
    if (!target) {
      areaLayer.clearLayers(); areaNote.textContent = "";
      if (fitted !== "all" && visible.length) { map.fitBounds(L.latLngBounds(visible.map((r) => [number(r.lat), number(r.lon)])), { padding: [30, 30] }); fitted = "all"; }
      return;
    }
    const center = [number(target.lat), number(target.lon)];
    marker(target, { radius: 11, color: TARGET_COLOR, fillColor: TARGET_COLOR, fillOpacity: 0.9 }, h("strong", {}, target.company_name || target.location_id));
    if (state.ring !== "off") L.circle(center, { radius: RADIUS_KM * 1000, color: TARGET_COLOR, weight: 2, fill: false, dashArray: "6 6" })
      .bindTooltip(`${RADIUS_KM} km straight-line`).addTo(layer);
    showArea(center, state.mm);
    if (fitted !== target.location_id) { map.fitBounds(L.latLng(center).toBounds(RADIUS_KM * 2000), { padding: [20, 20] }); fitted = target.location_id; picked = null; }
  }

  /** Debounced so dragging the slider sends one request, not one per step. */
  function showArea([lat, lon], minutes) {
    clearTimeout(areaTimer);
    areaTimer = setTimeout(async () => {
      areaNote.textContent = `Loading the ${minutes}-minute drive-time area…`;
      try {
        const geojson = await driveArea(lat, lon, minutes);
        if (state.mm !== minutes || number(byId.get(state.id)?.lat) !== lat) return;
        areaLayer.clearLayers();
        L.geoJSON(geojson, { style: { color: TARGET_COLOR, weight: 2, fillColor: TARGET_COLOR, fillOpacity: 0.12 } })
          .bindTooltip(`Reachable within ${minutes} min by car (no traffic)`).addTo(areaLayer);
        areaNote.textContent = `Shaded: area reachable within ${minutes} min by car · routing © Valhalla / FOSSGIS, OpenStreetMap data`;
      } catch (error) {
        areaLayer.clearLayers();
        areaNote.textContent = `The drive-time area could not be loaded (${error.message}). The list still works.`;
      }
    }, 400);
  }

  return { render: draw, show: () => { if (map) map.invalidateSize(); draw(); } };
}
