/** Stats tab: coverage per PDF field, organisations, errors, photos and materials. */

import { h, link, clear } from "./dom.js";
import { PDF_FIELDS, quality } from "./model.js";

const COMPANY_LEVEL = new Set(["company_name", "n_locations", "employees"]);

/** Counts per quality class; company-level fields use one row per company. */
export function coverageTable(model) {
  const firstPerCompany = [...model.companies.values()].map((rows) => rows[0]);
  return PDF_FIELDS.map(([field, label]) => {
    const rows = COMPANY_LEVEL.has(field) ? firstPerCompany : model.stations;
    const counts = { found: 0, estimate: 0, notfound: 0, error: 0 };
    for (const row of rows) counts[quality(row, field)]++;
    return { field, label, total: rows.length, unit: COMPANY_LEVEL.has(field) ? "companies" : "locations", ...counts };
  });
}

export function byOrganisation(model) {
  const result = new Map();
  for (const row of model.stations) {
    const item = result.get(row.organization) ?? { organization: row.organization, stations: 0, companies: new Set(), ok: 0, partial: 0, no_website: 0, error: 0 };
    item.stations++; item.companies.add(row.company_id); item[row.collection_status] = (item[row.collection_status] ?? 0) + 1;
    result.set(row.organization, item);
  }
  return [...result.values()];
}

export function photoStats(model) {
  const photos = model.rows.filter((r) => r.row_type === "photo");
  const count = (source) => photos.filter((p) => p.photo_source === source).length;
  return { total: photos.length, website: count("website"), places: count("places"), streetview: count("streetview"),
    unrelated: photos.filter((p) => p.photo_role === "unrelated").length, locations: new Set(photos.map((p) => p.location_id)).size };
}

function table(head, rows) {
  return h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, head.map((t) => h("th", {}, t)))),
    h("tbody", {}, rows.map((r) => h("tr", {}, r.map((c) => h("td", {}, c)))))));
}

export function renderQuality(root, model, state, actions) {
  clear(root);
  const meta = model.meta;
  const photos = photoStats(model);
  const errors = model.stations.filter((r) => r.collection_status === "error");
  const noSite = model.stations.filter((r) => r.collection_status === "no_website");
  root.append(
    h("section", {}, h("h2", {}, "Coverage of the PDF fields"),
      table(["Field", "Found", "Estimate (photo)", "Not found", "Error", "Out of"],
        coverageTable(model).map((r) => [r.label, r.found, r.estimate, r.notfound, r.error, `${r.total} ${r.unit}`])),
      h("p", { class: "muted" }, "The number of records proves neither completeness nor accuracy. Not found is not the same as absent, and an error is not the same as not found.")),
    h("section", {}, h("h2", {}, "By organisation"),
      table(["Organisation", "Stations", "Companies", "OK", "Partial", "No website", "Errors"],
        byOrganisation(model).map((o) => [o.organization, o.stations, o.companies.size, o.ok, o.partial, o.no_website, o.error]))),
    h("section", {}, h("h2", {}, "Collection problems"),
      h("p", {}, `${errors.length} collection errors, ${noSite.length} stations without a website.`),
      errors.length || noSite.length ? h("ul", {}, [...errors, ...noSite].map((r) => h("li", {}, `${r.company_name || r.location_id} (${r.organization}): `,
        r.error || r.collection_status.replace("_", " ")))) : null),
    h("section", {}, h("h2", {}, "Photos"),
      table(["Source", "Photos"], [["Company websites", photos.website], ["Google Places", photos.places], ["Google Street View", photos.streetview],
        ["Marked not this station", photos.unrelated], ["Locations with photos", `${photos.locations} of ${model.stations.length}`]]),
      h("p", { class: "muted" }, "Google images count against a per-location limit of 3 Places photos and 3 Street View shots. Locations without an accepted Google place got none.")),
    h("section", {}, h("h2", {}, "Materials"),
      h("p", {}, h("a", { href: "data/stations.csv", download: "stations.csv" }, "Download data/stations.csv"), " (UTF-8 with BOM; in Excel use Data → From Text/CSV)."),
      h("p", {}, h("button", { onclick: actions.exportFiltered }, "Export the filtered stations as CSV"), " Generated in the browser; nothing is written to disk on the server.")),
    h("section", {}, h("h2", {}, "Method"),
      h("p", {}, "Sources: inspection-organisation catalogues, operator websites (read and quoted by Claude, model ", h("code", {}, meta.model || "unknown"),
        "), Google Places and Street View photos, OpenStreetMap for the surroundings, Valhalla (FOSSGIS) for drive times. Nothing was cross-checked against another source. ",
        "Estimates from photos are marked ≈. People and contacts come from page text only. Map data © OpenStreetMap contributors (ODbL); photos from Google are attributed per image.")));
}
