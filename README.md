# Stations

Пілот збору станцій GTÜ, KÜS, FSP і TÜV NORD біля Regensburg.
Фази 0–1 завершено. Текстовий субагент Фази 2 перевірений на моках;
жива перевірка очікує погодження витрат. Фото (Фаза 3) ще не підключено.

Потрібні Python 3.14+ та `uv`. Встановлення й перевірка:

```sh
uv sync --locked
uv run stations --help
uv run pytest
```

Команди (`serve` ще не реалізовано; discovery з'явиться у Фазі 4):

```sh
uv run stations collect --limit 1
uv run stations collect --resume
uv run stations clean
uv run stations serve --port 8000
```

До готовності discovery збір потребує `--limit 1 --website URL --location-id ID`
та `--organization`, `--catalog-url`, `--address`, `--lat`, `--lon` із каталогу.
Без `--yes` програма лише показує ліміти й оцінку витрат, API не викликає.
`--resume` пропускає завершені компанії, невдалі збирає повторно.

Ключ зберігати лише в `.env` за зразком `.env.example`. Живий збір платний,
виконується тільки після погодження вартості. Дані створюватиме лише програма
в `data/stations.csv`; ручне редагування заборонене. CSV: UTF-8 BOM, кома;
в Excel імпортувати через «Дані → З тексту/CSV», не подвійним кліком.

Джерело вимог: [PDF](docs/request.pdf), [звірка PDF та API](docs/phase-0.md).
Google, реєстри та незалежна перевірка не входять в обсяг; клієнтські файли
TÜV SÜD ще не передані. Вебінтерфейс буде англійською.
