/** Builds the linked model from CSV rows and derives quality indicators and the 0-5 score. */

/** Score thresholds: our own scale, not from the PDF (see CLAUDE.md, section 8). */
export const SCORE = { employees: 5, lanes: 2, locations: 2 };

export const PDF_FIELDS = [
  ["organization", "Überwachungsorganisation"], ["company_name", "Name (Betrieb)"], ["n_locations", "# Standorte"],
  ["address", "Adresse"], ["pti", "PTI"], ["sga", "SGA"], ["gga", "GGA"], ["employees", "# Mitarbeiter"], ["lanes", "# Gassen"],
];
const PHOTO_BASIS = new Set(["team_photo_count", "photo_estimate"]);

export function buildModel(rows) {
  const by = (type) => rows.filter((r) => r.row_type === type);
  const group = (list, key) => {
    const map = new Map();
    for (const item of list) (map.get(item[key]) ?? map.set(item[key], []).get(item[key])).push(item);
    return map;
  };
  // Most informative stations first: score, then filled PDF fields; ties keep CSV order.
  const stations = by("station").sort((a, b) => score(b).points - score(a).points || coverage(b) - coverage(a));
  const researched = stations.find((r) => ["ok", "partial"].includes(r.collection_status));
  const nearby = group(by("nearby"), "target_id");
  return {
    rows, stations,
    companies: group(stations, "company_id"),
    photos: group(by("photo"), "location_id"),
    people: group(by("person"), "company_id"),
    nearby,
    tuevSites: tuevSites(rows),
    tuevMin: new Map(stations.map((r) => [r.location_id, nearestTuev(nearby.get(r.location_id))])),
    meta: researched ?? stations[0] ?? rows[0] ?? {},
  };
}

/** Category of TÜV SÜD stations (OpenStreetMap) in nearby rows: the PDF's "TÜV SÜD Standorte im Umkreis". */
export const TUEV = "tuev_sued_osm";
const minutes = (r) => (r.drive_minutes === "" || r.drive_minutes == null ? Infinity : Number(r.drive_minutes));

/** Drive minutes from a station to its nearest TÜV SÜD station; Infinity without a route. */
function nearestTuev(rows = []) {
  return Math.min(Infinity, ...rows.filter((r) => r.nb_category === TUEV).map(minutes));
}

/** Each TÜV SÜD station once, with its position, from the drive-time rows. */
function tuevSites(rows) {
  const sites = new Map();
  for (const r of rows) if (r.row_type === "nearby" && r.nb_category === TUEV && !sites.has(r.nb_osm_ref))
    sites.set(r.nb_osm_ref, { id: r.nb_osm_ref, name: r.nb_name, address: r.nb_address, lat: Number(r.nb_lat), lon: Number(r.nb_lon) });
  return [...sites.values()].filter((s) => Number.isFinite(s.lat) && Number.isFinite(s.lon));
}

/** found | estimate | notfound | error for a PDF field of a station row. */
export function quality(row, field) {
  if (row.collection_status === "error") return "error";
  if (field === "organization") return row.organization ? "found" : "notfound";
  const value = row[field];
  if (!value) return "notfound";
  const basis = row[`${field}_basis`];
  return PHOTO_BASIS.has(basis) ? "estimate" : "found";
}

export function score(row) {
  const num = (field) => (row[field] === "" || row[field] == null ? null : Number(row[field]));
  const bool = (field) => (row[field] === "yes" ? true : null);
  const checks = [
    ["PTI offered (Hauptuntersuchung)", bool("pti"), "pti"],
    ["SGA offered (damage / value appraisals)", bool("sga"), "sga"],
    [`Staff of ${SCORE.employees} or more`, num("employees") == null ? null : num("employees") >= SCORE.employees, "employees"],
    [`${SCORE.lanes} or more inspection lanes`, num("lanes") == null ? null : num("lanes") >= SCORE.lanes, "lanes"],
    [`${SCORE.locations} or more locations`, num("n_locations") == null ? null : num("n_locations") >= SCORE.locations, "n_locations"],
  ];
  const failed = row.collection_status === "error";
  const criteria = checks.map(([label, met, field]) => ({
    label, field, state: failed || met == null ? "nodata" : met ? "met" : "unmet",
    approx: quality(row, field) === "estimate",
  }));
  return { points: criteria.filter((c) => c.state === "met").length, criteria };
}

/** Number of the nine PDF fields with a found value or estimate. */
export function coverage(row) {
  return PDF_FIELDS.filter(([field]) => ["found", "estimate"].includes(quality(row, field))).length;
}

export function heroPhoto(photos = []) {
  const useful = photos.filter((p) => p.photo_role !== "unrelated");
  return useful.find((p) => p.photo_role === "facade") ?? useful.find((p) => p.photo_role === "lanes") ?? useful[0] ?? null;
}


export const SOURCE_LABEL = { website: "Website", places: "Places photo", streetview: "Street View" };
