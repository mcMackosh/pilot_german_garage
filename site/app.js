/** Entry point: loads data/stations.csv, keeps state in the URL fragment and wires the two tabs. */

import { parseCsv, toCsv } from "./csv.js";
import { h, clear } from "./dom.js";
import { buildModel } from "./model.js";
import { initStations, matches } from "./stations.js";
import { initMap, RADIUS_KM } from "./mapview.js";
import { renderQuality } from "./quality.js";

const TABS = [["stations", "Stations"], ["stats", "Stats"]];
const KEYS = ["tab", "id", "q", "org", "status", "svc", "score", "mm", "ring", "tsd"];
/** Old links: the map is now part of the stations page, quality is called stats. */
const OLD_TABS = { map: "stations", quality: "stats" };
const $ = (id) => document.getElementById(id);

const readHash = () => {
  const params = new URLSearchParams(location.hash.slice(1));
  const state = Object.fromEntries(KEYS.map((k) => [k, params.get(k) ?? ""]));
  state.tab = OLD_TABS[state.tab] ?? state.tab;
  return { ...state, tab: TABS.some(([t]) => t === state.tab) ? state.tab : "stations", mm: Number(state.mm) || 15 };
};

const state = readHash();

function writeHash() {
  const params = new URLSearchParams();
  for (const key of KEYS) if (state[key] && !(key === "tab" && state[key] === "stations") && !(key === "mm" && state[key] === 15)) params.set(key, state[key]);
  history.replaceState(null, "", params.size ? `#${params}` : location.pathname + location.search);
}

function showError(text) {
  const box = $("status");
  box.hidden = false;
  box.textContent = text;
}

async function load() {
  const response = await fetch("data/stations.csv", { cache: "no-store" });
  if (response.status === 404) throw new Error("No data yet: run `uv run stations collect`, then reload.");
  if (!response.ok) throw new Error(`Could not load data/stations.csv (HTTP ${response.status}).`);
  const rows = parseCsv(await response.text());
  if (!rows.length) throw new Error("data/stations.csv has no rows.");
  return rows;
}

function header(model) {
  const meta = model.meta;
  const date = (meta.collected_at || "").slice(0, 10);
  $("meta").textContent = `Run ${meta.run_id || "?"} · collected ${date || "?"} · model ${meta.model || "?"} · nearby radius ${RADIUS_KM} km`;
  const kpis = $("kpis");
  clear(kpis);
  kpis.append(...[["Stations", model.stations.length], ["Companies", model.companies.size],
    ["Collected OK", model.stations.filter((r) => r.collection_status === "ok").length],
    ["With errors", model.stations.filter((r) => r.collection_status === "error").length]]
    .map(([label, value]) => h("div", { class: "kpi-top" }, h("strong", {}, value), h("span", {}, label))));
}

function main(model) {
  header(model);
  const filtered = () => model.stations.filter((r) => matches(r, state, (x) => [x.company_name, x.address, x.location_id, x.organization, x.company_id].join(" ").toLowerCase(), model.tuevMin.get(r.location_id)));
  const actions = {
    filter(key, value) {
      state[key] = value;
      if (state.id && !filtered().some((r) => r.location_id === state.id)) state.id = "";
      commit();
    },
    reset() { Object.assign(state, { q: "", org: "", status: "", svc: "", score: "", tsd: "" }); commit(); },
    visible: () => filtered(),
    select(id) { state.id = id; commit(); actions.live(`Selected ${model.stations.find((r) => r.location_id === id)?.company_name ?? id}`); },
    mapState(patch) {
      Object.assign(state, patch);
      if (state.id && !filtered().some((r) => r.location_id === state.id)) state.id = "";
      commit();
    },
    live(text) { $("live").textContent = text; },
    exportFiltered() {
      const columns = Object.keys(model.rows[0]);
      const blob = new Blob(["﻿", toCsv(columns, filtered())], { type: "text/csv;charset=utf-8" });
      const a = h("a", { href: URL.createObjectURL(blob), download: "stations-filtered.csv" });
      a.click();
      URL.revokeObjectURL(a.href);
    },
  };
  const stations = initStations($("panel-stations"), model, state, actions);
  // One page: the map sits above the station card, next to the station list.
  const detail = $("station-detail");
  const mapSection = h("section", { class: "map-section", "aria-label": "Map and drive times" });
  const column = h("div", { class: "main-col" });
  detail.before(column);
  column.append(mapSection, detail);
  const map = initMap(mapSection, model, state, actions);
  const tabs = $("tabs");
  for (const [id, label] of TABS) {
    tabs.append(h("button", { role: "tab", id: `tab-${id}`, "aria-controls": `panel-${id}`, onclick: () => { state.tab = id; commit(); },
      onkeydown: (e) => {
        const i = TABS.findIndex(([t]) => t === state.tab);
        const n = TABS.length;
        const next = { ArrowRight: (i + 1) % n, ArrowLeft: (i + n - 1) % n, Home: 0, End: n - 1 }[e.key];
        if (next == null) return;
        e.preventDefault();
        state.tab = TABS[next][0]; commit(); $(`tab-${state.tab}`).focus();
      } }, label));
  }

  function commit() {
    writeHash();
    render();
  }

  function render() {
    for (const [id, label] of TABS) {
      const on = state.tab === id;
      const tab = $(`tab-${id}`);
      tab.setAttribute("aria-selected", String(on));
      tab.tabIndex = on ? 0 : -1;
      $(`panel-${id}`).hidden = !on;
    }
    if (state.tab === "stations") { stations.render(); map.show(); }
    else renderQuality($("panel-stats"), model, state, actions);
  }

  addEventListener("hashchange", () => { Object.assign(state, readHash()); render(); });
  render();
}

load().then((rows) => main(buildModel(rows))).catch((error) => showError(error.message));
