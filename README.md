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
  - `tuturu/export.py` — выгрузка сети в JSON для сайта
  - `tests/` — тесты на сохранённых ответах tutu
- `web/` — сайт и движок поиска (TypeScript): `src/engine/network.ts` — модель сети, `src/engine/raptor.ts` — поиск, `src/map.ts` — карта (MapLibre, подложка OpenFreeMap), `src/main.ts` — форма и выдача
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

Повторный запуск берёт уже скачанное из кэша `data/cache.sqlite`, в сеть идут только новые запросы.

Выгрузить сеть для сайта и поискать маршрут (из папки `web`, после `npm install`):

```powershell
cd ..\pipeline; python -m tuturu export --date 2026-12-15; cd ..\web
```

```powershell
npx vite-node scripts/route.ts "Тверь" "Бологое-Московское" 05:00 6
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
