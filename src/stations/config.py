"""Параметри пілоту й обмеження одного сайту."""

MODEL = "claude-sonnet-5-5"  # рішення користувача 2026-12-04; STATIONS_MODEL у .env перевизначає
MAX_TURNS = 25
MAX_PAGES = 30
CRAWL_MAX_PAGES = 80  # read by code before the agent starts; outside the agent's page budget
MAX_IMAGES = 6
MAX_OUTPUT_TOKENS = 4096
MAX_SITE_TOKENS = 400_000  # history is resent each turn; up to 13 Google images per location (user 2026-12-05: Claude cost is no constraint)
INPUT_USD_PER_MILLION = 2  # Sonnet 5.5, орієнтовно; шлюз може мати інший тариф
OUTPUT_USD_PER_MILLION = 10
SUBAGENT_PROMPT = "subagent_v1.md"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
CENTER_PLZ = "93047"  # Regensburg; the KÜS partner API searches around a postcode.
TUEV_SUED_MARGIN_KM = 30  # TÜV SÜD stations are searched this far beyond the station radius (15 min of driving).
ROUTING_URL = "https://valhalla1.openstreetmap.de"  # Valhalla (FOSSGIS): same engine as the site's drive-time area.
NEARBY_RADIUS_KM = 15
MAX_DRIVE_MINUTES = 15
GOOGLE_PLACES_BATCH = 5  # first google_photos call; a second call (more=true) adds the rest up to GOOGLE_PLACES_MAX
GOOGLE_PLACES_MAX = 10  # Places API returns at most 10 photos per place (user decision 2026-12-05)
GOOGLE_STREETVIEW_MAX = 3
GOOGLE_MAX_IMAGE_REQUESTS = 260  # MAX_TARGETS (20) x (10 Places + 3 Street View)
