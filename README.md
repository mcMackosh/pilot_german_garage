# Stations

Пілот збору станцій GTÜ, KÜS, FSP і TÜV NORD біля Regensburg.
Фази 0–4 перевірено з обмеженнями покриття. Фото працюють у пам'яті.
Код оркестратора та оточення реалізовано; Фаза 5 НЕ прийнята: Hertel не
передав submit_result у бюджеті. Жива перевірка Фази 6 ще не виконана.

Потрібні Python 3.14+ та `uv`. Встановлення й перевірка:

```sh
uv sync --locked
uv run stations --help
uv run pytest
```

Команди (`serve` ще не реалізовано):

```sh
uv run stations collect --limit 1
uv run stations collect --resume
uv run stations clean
uv run stations serve --port 8000
```

Discovery частковий: GTÜ (міста в sitemap), TÜV NORD; KÜS недоступний,
FSP адаптер ще не підтримано. Зараз знайдено лише 2 target у радіусі 40 км.
Явний сайт: `--limit 1 --website URL --location-id ID` та `--organization`,
`--catalog-url`, `--address`, `--lat`, `--lon` із каталогу.
Ліміти: `--max-turns`, `--max-pages`, `--max-images`, `--max-tokens`.
Оточення додається після збору; `--skip-nearby` вимикає його,
`collect --nearby-only --limit 1` запускає лише Overpass/OSRM без Claude.
Перед живим оточенням перевірити політику сервера; `--osrm-url` змінює endpoint.
Рівно 15:00 включається у фільтр; радіус 15 км — окрема відстань по прямій.
Без `--yes` програма лише показує ліміти й оцінку витрат, API не викликає.
`--resume` пропускає завершені компанії, невдалі збирає повторно.

Ключ зберігати лише в `.env` за зразком `.env.example`. Живий збір платний,
виконується тільки після погодження вартості. Дані створюватиме лише програма
в `data/stations.csv`; ручне редагування заборонене. CSV: UTF-8 BOM, кома;
в Excel імпортувати через «Дані → З тексту/CSV», не подвійним кліком.

Джерело вимог: [PDF](docs/request.pdf), [звірка PDF та API](docs/phase-0.md).
Google, реєстри та незалежна перевірка не входять в обсяг; клієнтські файли
TÜV SÜD ще не передані. Вебінтерфейс буде англійською.
