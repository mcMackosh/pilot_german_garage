/** Stations tab: filters, list and the evidence-first detail panel. */

import { add, h, link, clear } from "./dom.js";
import { PDF_FIELDS, SOURCE_LABEL, coverage, heroPhoto, quality, score } from "./model.js";

const Q_LABEL = { found: "Found", estimate: "Estimate (from photo)", notfound: "Not found", error: "Collection error" };
const ORGS = ["GTÜ", "KÜS", "FSP", "TÜV NORD"];
const HINTS = {
  "# Standorte": "Number of locations of the company", PTI: "Prüfgeschäft: periodic inspection (HU)",
  SGA: "Schaden-/Wertgutachten: damage and value appraisals", GGA: "Gerichtsgutachten: court expert work, forensics",
  "# Mitarbeiter": "Number of employees", "# Gassen": "Number of inspection lanes",
};
const EVIDENCE_FIELDS = [["company_name", "Company name"], ["n_locations", "Locations"], ["address", "Address"], ["pti", "PTI"],
  ["sga", "SGA"], ["gga", "GGA"], ["employees", "Employees"], ["lanes", "Inspection lanes"], ["phone", "Phone"],
  ["email", "Email"], ["opening_hours", "Opening hours"], ["legal_form", "Legal form"],
  ["register_entry", "Register entry"], ["founded", "Founded"]];
/** Fields without a basis: a value with a source is "found". */
const PLAIN_FIELDS = new Set(["phone", "email", "opening_hours", "legal_form", "register_entry", "founded"]);

/** f.tsd "" keeps only stations with a TÜV SÜD station within f.mm minutes (the PDF's 15-minute filter); "all" keeps every station. */
export function matches(row, f, searchable, tuevMin = Infinity) {
  const text = f.q.trim().toLowerCase();
  const sc = score(row).points;
  return (!text || searchable(row).includes(text))
    && (!f.org || row.organization === f.org)
    && (!f.status || row.collection_status === f.status)
    && (!f.svc || row[f.svc] === "yes")
    && sc >= Number(f.score || 0)
    && (f.tsd === "all" || tuevMin <= f.mm);
}

const searchText = (row) => [row.company_name, row.address, row.location_id, row.organization, row.company_id].join(" ").toLowerCase();

/** Display value of a PDF field; unknown stays visibly unknown, never 0 or "No". */
export function display(row, field) {
  const q = quality(row, field);
  if (q === "error") return h("span", { class: "muted" }, "Error");
  if (q === "notfound") return h("span", { class: "muted" }, "No data");
  const value = row[field] === "yes" ? "Yes" : row[field];
  if (q !== "estimate") return h("span", {}, value);
  const atLeast = /at least/i.test(row[`${field}_note`] || "");
  return h("span", {}, h("span", { title: atLeast ? "Lower bound from a photo" : "Estimate from a photo", class: "approx" },
    atLeast ? "≥ " : "≈ "), value);
}

function tuevLine(min) {
  return h("span", { class: "tsd-line" }, h("span", { class: "tsd-mark", "aria-hidden": "true" }),
    Number.isFinite(min) ? `Nearest TÜV SÜD: ${min.toFixed(1)} min` : "No TÜV SÜD station with a route");
}

function photoUrl(photo) {
  return /^photos\/[\w.-]+\/[\w.-]+\.jpg$/.test(photo.photo_file) ? `data/${photo.photo_file}` : null;
}

export function initStations(root, model, state, actions) {
  const input = h("input", { type: "search", id: "f-q", placeholder: "Search firm, address or ID", value: state.q,
    oninput: (e) => actions.filter("q", e.target.value) });
  const select = (id, label, options, key) => h("label", { class: "field" }, label,
    h("select", { id, onchange: (e) => actions.filter(key, e.target.value) },
      options.map(([value, text]) => h("option", { value, selected: state[key] === value }, text))));
  const chips = h("div", { class: "chips", role: "group", "aria-label": "Inspection organisation" });
  const list = h("div", { class: "list", id: "station-list" });
  const count = h("p", { class: "muted", id: "list-count" });
  const detail = h("article", { class: "detail", id: "station-detail", "aria-live": "polite" });
  root.append(
    h("aside", { class: "side" },
      h("label", { class: "sr-only", for: "f-q" }, "Search"), input, chips,
      h("div", { class: "filters" },
        select("f-status", "Status", [["", "Any"], ["ok", "OK"], ["partial", "Partial"], ["no_website", "No website"], ["error", "Error"]], "status"),
        select("f-svc", "Service", [["", "Any"], ["pti", "PTI"], ["sga", "SGA"], ["gga", "GGA"]], "svc"),
        select("f-score", "Min score", [0, 1, 2, 3, 4, 5].map((n) => [String(n || ""), n ? `${n}+` : "Any"]), "score"),
        select("f-tsd", "TÜV SÜD nearby", [["", "Within max drive time"], ["all", "Any distance"]], "tsd")),
      h("button", { class: "ghost", onclick: actions.reset }, "Reset filters"), count, list),
    detail);
  const dialog = document.getElementById("viewer");

  function renderChips(filtered) {
    clear(chips);
    const counts = (org) => model.stations.filter((r) => !org || r.organization === org).length;
    for (const org of ["", ...ORGS]) {
      chips.append(h("button", { class: "chip" + (state.org === org ? " on" : ""), "aria-pressed": String(state.org === org),
        onclick: () => actions.filter("org", state.org === org ? "" : org) }, `${org || "All"} `, h("b", {}, counts(org))));
    }
  }

  function renderList(filtered) {
    clear(list);
    count.textContent = `${filtered.length} of ${model.stations.length} stations`;
    if (!filtered.length) list.append(h("p", { class: "empty" }, "No stations match the filters."));
    for (const row of filtered) {
      const on = row.location_id === state.id;
      list.append(h("button", { class: "item" + (on ? " selected" : ""), "aria-pressed": String(on), onclick: () => actions.select(row.location_id) },
        h("span", { class: "item-head" }, h("strong", {}, row.company_name || "(name not found)"),
          h("span", { class: `score s${score(row).points}`, title: "Score 0-5" }, score(row).points)),
        h("span", { class: "muted" }, `${row.address || row.location_id} · ${row.organization}`),
        tuevLine(model.tuevMin.get(row.location_id)),
        h("span", { class: "metrics" }, ["employees", "lanes", "n_locations"].map((f, i) =>
          h("span", {}, h("small", {}, ["Staff", "Lanes", "Sites"][i]), display(row, f)))),
        row.collection_status !== "ok" ? h("span", { class: `badge st-${row.collection_status}` }, row.collection_status.replace("_", " ")) : null));
    }
  }

  function thumb(photo, tags = []) {
    const src = photoUrl(photo);
    if (!src) return null;
    return h("button", { class: "thumb" + (tags.length ? " evidence" : ""), onclick: () => openPhoto(photo),
      "aria-label": `Open photo: ${photo.photo_description || photo.photo_role}` },
      h("img", { src, alt: photo.photo_description || photo.photo_role, loading: "lazy" }),
      h("span", { class: `badge src-${photo.photo_source}` }, SOURCE_LABEL[photo.photo_source] ?? photo.photo_source),
      tags.map((t) => h("span", { class: "tag" }, t)));
  }

  function openPhoto(photo) {
    const body = dialog.querySelector(".viewer-body");
    clear(body);
    body.append(h("img", { src: photoUrl(photo), alt: photo.photo_description }),
      h("p", {}, photo.photo_description || "No description."),
      h("dl", { class: "kv" }, ...[["Source", SOURCE_LABEL[photo.photo_source]], ["Role", photo.photo_role], ["Captured", photo.photo_captured],
        ["Attribution", photo.photo_attribution], ["Retrieved", photo.photo_retrieved_at]].filter(([, v]) => v).flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, v)])),
      photo.photo_src_url ? h("p", {}, link(photo.photo_src_url, "Original source")) : null);
    dialog.showModal();
  }

  function kpi(label, content, note) {
    return h("div", { class: "kpi" }, h("small", {}, label), h("strong", {}, content), note ? h("span", { class: "muted" }, note) : null);
  }

  function pdfTable(rows) {
    const company = rows[0];
    const span = { rowspan: rows.length };
    const th = PDF_FIELDS.map(([, label]) => h("th", { title: HINTS[label] ?? "" }, label));
    const body = rows.map((row, i) => h("tr", { class: row.location_id === state.id ? "current" : "" },
      i === 0 ? h("td", span, display(company, "organization")) : null,
      i === 0 ? h("td", span, company.company_name || h("span", { class: "muted" }, "No data")) : null,
      i === 0 ? h("td", span, display(company, "n_locations")) : null,
      h("td", {}, row.address || h("span", { class: "muted" }, "No data")),
      ["pti", "sga", "gga"].map((f) => h("td", {}, display(row, f))),
      i === 0 ? h("td", span, display(company, "employees")) : null,
      h("td", {}, display(row, "lanes"))));
    return h("div", { class: "scroll" }, h("table", { class: "pdf" }, h("thead", {}, h("tr", {}, th)), h("tbody", {}, body)));
  }

  function evidence(row, photos) {
    return EVIDENCE_FIELDS.map(([field, label]) => {
      const q = PLAIN_FIELDS.has(field) ? (row[field] ? "found" : "notfound") : quality(row, field);
      const note = row[`${field}_note`], basis = row[`${field}_basis`], conf = row[`${field}_confidence`], src = row[`${field}_src`];
      const quote = row[`${field}_quote`];
      return h("details", { class: "ev" },
        h("summary", {}, h("span", {}, label),
          PLAIN_FIELDS.has(field) ? h("span", row[field] ? {} : { class: "muted" }, row[field] || "No data") : display(row, field),
          h("span", { class: `badge q-${q}` }, Q_LABEL[q])),
        h("dl", { class: "kv" },
          [["Collected", row.collected_at], ["Source", src ? link(src) : null], ["Quote", quote], ["Basis", basis], ["Confidence", conf],
            ["Note", note]].filter(([, v]) => v).flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, v)])),
        !src && q === "notfound" ? h("p", { class: "muted" }, "Nothing was found on the sites that were read. This does not prove it does not exist.") : null);
    });
  }

  function gallery(row, photos) {
    const lanes = new Set((row.lanes_photo_ids || "").split(";").filter(Boolean));
    const staff = new Set((row.employees_photo_ids || "").split(";").filter(Boolean));
    const make = (list) => list.map((p) => thumb(p, [lanes.has(p.photo_id) ? "LANES" : null, staff.has(p.photo_id) ? "STAFF" : null].filter(Boolean)));
    const main = photos.filter((p) => !["surroundings", "unrelated"].includes(p.photo_role));
    const around = photos.filter((p) => p.photo_role === "surroundings");
    const other = photos.filter((p) => p.photo_role === "unrelated");
    const group = (title, list) => list.length ? h("details", { class: "more" }, h("summary", {}, `${title} (${list.length})`), h("div", { class: "thumbs" }, make(list))) : null;
    return [h("div", { class: "thumbs" }, make(main)), !main.length ? h("p", { class: "muted" }, "No photos for this location.") : null,
      row.lanes_note && lanes.size ? h("p", { class: "estimate" }, h("b", {}, "Visual estimate: "), row.lanes_note) : null,
      main.length ? h("p", { class: "muted small" }, "A blue frame marks a photo used for an estimate.") : null,
      group("Surroundings", around), group("Other photos (not this station)", other)];
  }

  function renderDetail(row) {
    clear(detail);
    if (!row) {
      detail.append(h("div", { class: "placeholder" }, h("h2", {}, "Pick a station"), h("p", {}, "Select a station on the left to see its evidence, photos and score.")));
      return;
    }
    const rows = model.companies.get(row.company_id) ?? [row];
    const photos = model.photos.get(row.location_id) ?? [];
    const hero = heroPhoto(photos);
    const sc = score(row);
    const people = model.people.get(row.company_id) ?? [];
    add(detail,
      h("div", { class: "hero" }, hero && photoUrl(hero) ? h("img", { src: photoUrl(hero), alt: hero.photo_description || "Station photo" }) : null,
        h("div", { class: "hero-text" },
          h("span", { class: "badge" }, row.organization), " ", h("span", { class: `badge st-${row.collection_status}` }, row.collection_status.replace("_", " ")),
          h("h2", {}, row.company_name || "(name not found)"),
          h("p", {}, row.address || "Address not found", " ", row.website ? link(row.website, new URL(row.website).hostname) : null))),
      /^Archived copy of/.test(row.notes || "") ? h("p", { class: "alert" }, `${row.notes.split("\n")[0]} Sources link to that snapshot.`) : null,
      row.collection_status === "error" ? h("p", { class: "alert" }, `Collection failed: ${row.error || "unknown error"}. This is not the same as "not found".`) : null,
      h("div", { class: "kpis" }, kpi("Employees", display(row, "employees"), row.employees_confidence ? `confidence: ${row.employees_confidence}` : ""),
        kpi("Inspection lanes", display(row, "lanes"), row.lanes_confidence ? `confidence: ${row.lanes_confidence}` : ""),
        kpi("Locations", display(row, "n_locations")), kpi("Data coverage", `${coverage(row)}/9`, "PDF fields with a value"),
        kpi("Score", h("span", { class: `score big s${sc.points}` }, `${sc.points}/5`), "our scale, lower bound")),
      h("section", {}, h("h3", {}, `Why score ${sc.points}`),
        h("ul", { class: "criteria" }, sc.criteria.map((c) => h("li", { class: c.state },
          h("span", { class: "mark" }, { met: "✓", unmet: "✗", nodata: "?" }[c.state]), `${c.label}${c.approx ? " (≈ from a photo)" : ""}`,
          h("small", {}, { met: "met", unmet: "not met", nodata: "no data, counts as 0" }[c.state])))),
        h("p", { class: "muted small" }, "The 0-5 score is our own scale (one point per criterion), not from the PDF. Missing data scores 0, so it is a lower bound.")),
      h("section", {}, h("h3", {}, "Company table (PDF layout)"), pdfTable(rows)),
      h("section", {}, h("h3", {}, "Photos"), gallery(row, photos)),
      h("section", {}, h("h3", {}, "Evidence per field"), evidence(row, photos)),
      h("section", {}, h("h3", {}, `People named on open pages · ${people.length}`),
        people.length ? h("ul", { class: "people" }, people.map((p) => h("li", {}, h("strong", {}, p.person_name), " ", h("span", { class: "muted" }, p.person_role),
          " ", h("span", { class: `badge conf-${p.person_confidence}` }, p.person_confidence), " ", link(p.person_src, "source"),
          p.person_quote ? h("blockquote", {}, p.person_quote) : null)))
          : h("p", { class: "muted" }, "No named people found."),
        h("p", { class: "muted small" }, "Only people named next to a job title in page text are listed; the real headcount may be higher.")),
      row.place_match_note ? h("section", {}, h("h3", {}, "Google place match"), h("p", {}, row.place_match_note)) : null,
      row.notes ? h("section", {}, h("h3", {}, "Notes"), h("pre", {}, row.notes)) : null,
      rows.length > 1 ? h("section", {}, h("h3", {}, "Other locations of this company"),
        h("ul", {}, rows.map((r) => h("li", {}, h("button", { class: "linkish", onclick: () => actions.select(r.location_id) }, r.address || r.location_id))))) : null);
  }

  return {
    render() {
      const filtered = model.stations.filter((r) => matches(r, state, searchText, model.tuevMin.get(r.location_id)));
      renderChips(filtered);
      renderList(filtered);
      renderDetail(model.stations.find((r) => r.location_id === state.id));
      input.value = state.q;
      for (const [id, key] of [["f-status", "status"], ["f-svc", "svc"], ["f-score", "score"]]) root.querySelector(`#${id}`).value = state[key] ?? "";
      return filtered;
    },
  };
}
