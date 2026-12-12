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
  - `tuturu/weekly.py` — базовая неделя: недельное расписание станции + запросы по дате только при изменениях
  - `tuturu/runs.py` — рейсы по дням: шаблон со страницы поезда + время из расписаний станций на дату
  - `tuturu/prices.py` — сбор цен из поиска tutu по паре станций, `tuturu/fares.py` — модель цен участков
  - `tuturu/export.py` — выгрузка сети в JSON для сайта
  - `tests/` — тесты на сохранённых ответах tutu
- `web/` — сайт и движок поиска (TypeScript): `src/engine/network.ts` — модель сети, `src/engine/raptor.ts` — поиск (McRAPTOR: время, цена, пересадки), `src/engine/planner.ts` — подбор дня и времени поездки, `src/pricing.ts` — скидки и цена билета, `src/map.ts` — карта (MapLibre, подложка OpenFreeMap), `src/main.ts` — форма и выдача, `history.html` + `src/history-data.ts` — история ППК с источниками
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

Базовая неделя: обычное расписание станций по дням недели (один запрос на станцию; по дате — только дни,
о которых tutu предупреждает «Изменения на…», и 5% дней для сверки), затем выгрузка, которая повторяет
эту неделю на любую дату:

```powershell
python -m tuturu calendar --date 2026-12-15 --days 7 --wait-hours 12
python -m tuturu export --date 2026-12-15 --weekly
```

С `--mode weekly` в базу пишутся и изменения на даты (выгрузка без `--weekly`, только на эти дни),
с `--mode daily` — каждый день спрашивается по дате, как раньше.

Повторный запуск берёт уже скачанное из кэша `data/cache.sqlite`, в сеть идут только новые запросы.

Цены (после обхода; ~1300 пар для пилота, 7 с между запросами — около 2,5 ч) и проверка модели цен
на случайных участках:

```powershell
python -m tuturu --interval 7 prices --date 2026-12-15 --ends --wait-hours 12
```

```powershell
python -m tuturu fare-check --date 2026-12-15 --sample 30
```

Выгрузить сеть для сайта и поискать маршрут (из папки `web`, после `npm install`):

```powershell
cd ..\pipeline; python -m tuturu export --date 2026-12-15 --days 7; cd ..\web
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
