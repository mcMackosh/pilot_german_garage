# Stations

Навчальний проєкт: збір станцій GTÜ, KÜS, FSP і TÜV NORD біля Regensburg
(Claude-субагент на сайт оператора), фото з сайтів, Google Places і Street View,
оточення з OpenStreetMap та сайт для перегляду. План і правила: [CLAUDE.md](CLAUDE.md).

Потрібні Python 3.14+ та `uv`:

```sh
uv sync --locked
uv run pytest
```

Головна команда - увесь конвеєр (каталоги, розвідник, сайти, OpenRegister, реєстр, оточення):

```sh
uv run stations run --limit 20        # без --yes: план кроків і безкоштовний пошук, без платних викликів
uv run stations run --limit 20 --yes  # усе доступне; вже зібрані компанії лишаються, помилкові збираються знову
uv run stations serve --port 8000     # сайт на http://127.0.0.1:8000/
uv run stations clean                 # видаляє data/stations.csv і data/photos/ (кеші лишаються)
```

Окремі кроки: `collect` (лише каталоги й сайти; `--redo`, `--nearby-only --refresh-nearby`),
`scout --yes` (перегляд розвідника), `registry --openregister` / `registry --yes`.
Ключі лише в `.env` (див. `.env.example`): `ANTHROPIC_API_KEY` (або шлюз: `ANTHROPIC_BASE_URL` + `ANTHROPIC_AUTH_TOKEN`),
`GOOGLE_MAPS_API_KEY`, `OPENREGISTER_API_KEY`. Відповіді Google і OpenRegister кешуються в `cache/` назавжди.

Дані створює лише програма: `data/stations.csv` (UTF-8 BOM, кома; в Excel імпортувати
через «Дані → З тексту/CSV») і `data/photos/`. Ручне редагування заборонене.
Сайт читає тільки ці дані. Інтерфейс англійською.

Станції - з офіційних каталогів KÜS, GTÜ, TÜV NORD і розвідника (FSP та інші; недетермінований). Станції TÜV SÜD - з OSM (неповно),
час їзди - Valhalla без трафіку. Клієнтські файли TÜV SÜD відсутні; дані з сайтів і фото не перевірялися іншими джерелами.
Джерело вимог: [PDF](docs/request.pdf), [Google](docs/google-notes.md).
