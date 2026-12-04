"""Параметри пілоту й обмеження одного сайту."""

MODEL = "claude-opus-5-5"
MAX_TURNS = 25
MAX_PAGES = 30
MAX_IMAGES = 6
MAX_OUTPUT_TOKENS = 4096
MAX_SITE_TOKENS = 150_000
INPUT_USD_PER_MILLION = 4
OUTPUT_USD_PER_MILLION = 20
SUBAGENT_PROMPT = "subagent_v1.md"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
OSRM_URL = "https://routing.openstreetmap.de/routed-car"
NEARBY_RADIUS_KM = 15
MAX_DRIVE_MINUTES = 15
