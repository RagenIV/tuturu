# tuturu

Поиск маршрутов по России только на пригородных поездах (электрички и Ласточки) на данных tutu.ru.
План работ и принятые решения — в [PLAN.md](PLAN.md).

## Структура

- `pipeline/` — сбор и обработка данных (Python 3.10+, только стандартная библиотека)
  - `tuturu/fetch.py` — загрузчик: кэш ответов, 5 с между запросами, повторы при сбоях, остановка на капче
  - `tuturu/parse.py` — разбор JSON-API станции и страницы поезда `view.php`
  - `tuturu/timeline.py` — привязка времён «ЧЧ:ММ» к датам с переходом через полночь
  - `tuturu/db.py` — схема SQLite
  - `tuturu/crawl.py` — обход сети
  - `tuturu/osm.py`, `tuturu/geo.py` — станции из OpenStreetMap и сопоставление со станциями tutu
  - `tuturu/node.py` — узел целиком (Москва): станции из справочника направлений, остановки поездов из недельных расписаний станций, перевозчик — с одной страницы поезда на пару концов маршрута
  - `tuturu/weekly.py` — календарь коридора: недельное расписание станции + запросы по дате только при изменениях
  - `tuturu/runs.py` — рейсы по дням: шаблон со страницы поезда + время из расписаний станций на дату
  - `tuturu/prices.py` — сбор цен из поиска tutu по паре станций, `tuturu/fares.py` — модель цен участков, `tuturu/fare_refs.py` — общие опорные концы, чтобы короткие поезда считать по ценам длинных
  - `tuturu/export.py` — выгрузка сети в JSON для сайта
  - `tests/` — тесты на сохранённых ответах tutu
- `web/` — сайт и движок поиска (TypeScript): `src/engine/network.ts` — модель сети, `src/engine/raptor.ts` — поиск (McRAPTOR: время, цена, пересадки), `src/engine/planner.ts` — подбор дня и времени поездки, `src/engine/tracks.ts` — путь экспресса по карте через станции, которые он проезжает, `src/pricing.ts` — скидки и цена билета, `src/map.ts` — карта (MapLibre, подложка OpenFreeMap), `src/main.ts` — форма и выдача, `history.html` + `src/history-data.ts` — история ППК с источниками
- `data/` — кэш и база (в git не попадает)

## Запуск

Из папки `pipeline`:

```powershell
python -m unittest discover -s tests -t .
```

```powershell
python -m tuturu station 69510 --date 2026-12-15
```

```powershell
python -m tuturu pilot --date 2026-12-15
```

Базовая неделя Московского узла (все направления из Москвы, МЦД и пилотный коридор): обычное расписание
станций по дням недели, затем координаты и выгрузка, которая повторяет эту неделю на любую дату.
Первый раз обход идёт около 3 часов. `--probe` добавляет поезда, которых недельное расписание ещё не знает:
полезно вскоре после смены графика в декабре.

```powershell
python -m tuturu --interval 6 node --wait-hours 12 --probe 2026-12-15 2026-12-19
```

Вся Россия: стартовые станции регионов (списки направлений и подсказчик поиска, `tuturu/regions.py`), дальше
обход сам находит станции по маршрутам поездов. Скачанное по Москве берётся из кэша. При продолжении после
остановки `--base` должен быть тем же:

```powershell
python -m tuturu --interval 6 russia --base 2026-12-14 --probe 2026-12-15 2026-12-19 --wait-hours 48
```

Станции OpenStreetMap для `geocode` лежат в `data/osm_stations.json`. Новый регион добавляется из выгрузки
Geofabrik (сейчас загружены все округа России и Беларусь); сам `.osm.pbf`
потом можно удалить:

```powershell
python -m tuturu osm-stations region.osm.pbf --add
```

```powershell
python -m tuturu geocode
```

```powershell
python -m tuturu export --date 2026-12-15 --weekly
```

Точные рейсы на конкретные даты, с учётом изменений, собирает `calendar` (только для пилотного коридора;
`--mode daily` спрашивает каждый день по дате). Выгрузка для них — без `--weekly`, только на эти дни:

```powershell
python -m tuturu calendar --date 2026-12-15 --days 7 --wait-hours 12
```

Повторный запуск берёт уже скачанное из кэша `data/cache.sqlite`, в сеть идут только новые запросы.

Цены базовой недели (после `node` и `geocode`; около 6000 пар — 12–18 часов, уже собранные пары
пропускаются) и проверка модели цен на случайных участках. После сбора выгрузку надо повторить:

```powershell
python -m tuturu --interval 6 prices --date 2026-12-15 --week --wait-hours 12
```

```powershell
python -m tuturu fare-check --date 2026-12-15 --sample 30
```

Выгрузить сеть для сайта и поискать маршрут (из папки `web`, после `npm install`):

```powershell
cd ..\pipeline; python -m tuturu export --date 2026-12-15 --weekly; cd ..\web
```

```powershell
npx vite-node scripts/route.ts "Тверь" "Бологое-Московское" 05:00 6
```

Без скидок (по умолчанию в скрипте — полная цена; `DISCOUNT=100` — льготник):

```powershell
$env:DISCOUNT = "0"; npx vite-node scripts/route.ts "Москва Ленинградская" "Тверь" 06:00 6
```

```powershell
npx vitest run
```

Сайт локально (из папки `web`), откроется на http://localhost:5173:

```powershell
npm run dev
```

Собрать статический сайт в `web/dist` и проверить сборку на http://localhost:4173:

```powershell
npm run build; npm run preview
```
