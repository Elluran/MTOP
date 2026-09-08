# MTOP

**M**lspace **TOP**

Когда-то мне надоело, что меня постоянно вылогинивает из web ui mlspace, поэтому я решил сделать свой с блэкджеком и ии-вайфу. Для этого я вооружился слопусом, gemini, публичным api клауда и пошёл вайбкодить

## Summary

Предлагаю набор улучшений поверх текущего MTOP: стабильность TUI, корректные приоритеты/InQueue, вкладки Nodes/Jupyter, realtime-фильтры и удобный просмотр тегов проектов у Jupyter.

## Motivation

На практике не хватало:
- корректного приоритета (часто всегда medium);
- понимания, какие ноды занимает задача;
- отдельного обзора Jupyter и их нод;
- актуальной сводки по занятости очереди;
- быстрых фильтров без лишних Esc;
- проверки, что у Jupyter заполнены проектные теги (тарификация).

## Changes

### Stabilnost / UX
- Более безопасная работа curses: timeout/nodelay, проверка размера терминала, меньше падений на Esc/resize
- Esc больше не выходит из приложения (сбрасывает поиск / закрывает модалки); выход через Ctrl+C
- Убран `q` как quit (конфликт с `Q` = Nodes)
- Фильтры: Enter переключает пункт сразу, Esc закрывает; статусы/очереди применяются в realtime
- Setup (`S`): устойчивый выбор workspace → allocation → queue со сбросом кэшей

### Jobs (вкладка 1)
- API-запрос ограничивается выбранными статусами; `Starting`/`InQueue` корректно
  запрашиваются как `Pending`. Ответ больше не обрезается на первых 500 jobs:
  MTOP запрашивает до 6000 строк за страницу и собирает все страницы.
- Приоритет берётся из `/queues/{id}/jobs` (раньше часто был medium)
- Фильтр InQueue через `/awaiting-launch-resources`
- Сохранены колонки Description и Queue
- `N` — inline-дерево нод у выбранной задачи
- `</>` — сортировка по числу GPU
- Меню Enter показывает status/priority/queue/GPUs/nodes

### Nodes (2) + Jupyter (3)
- Вместо одноразового free-nodes report — вкладки Nodes / Jupyters
- Cluster snapshot с раздельным кэшем capacity/inventory
- Nodes: фильтры all/used/full/partial/free, тип Job/Jupyter, очередь, поиск, details
- Scope по очередям, выбранным на Jobs (Tab), а не по всей аллокации подряд
- Дополнительные собственные очереди задаются в `config.toml` через
  `additional_queues = ["audio-editing"]` рядом с `queue_name = "nnmusic-multi"`.
  Они видны в фильтрах даже без Jobs, входят в Nodes/Jupyters и общий GPU-счётчик
  в TUI и Telegram. Считается объединение физических нод: workload может быть
  отправлен в одну очередь, а размещён на ноде другой, без двойного учёта.
  При смене workspace/allocation/основной очереди список дополнительных сбрасывается.
- Jupyters: полный список (`running` по умолчанию / `all`), description/теги из notebooks API
- В Jupyters `Queue` — очередь workload, а `Node Queue` — физическая очередь
  ноды. Например, `default → nnmusic-multi` возможно и не переименовывается.
- Пустой description показывается как `MISSING` красным (проверка биллинг-тегов)
- Enter на Jupyter: details + Pause/Resume
- `</>` сортировка по GPU на обеих вкладках
- Полоска occupancy: jobs / jupyter / reclaimable shared / effective free
- `shared` учитывается только на тех нодах, где pod действительно размещён;
  после вычитания jobs и shared оставшаяся интерактивная загрузка относится к
  Jupyter. Фиктивные владельцы `?` в интерфейс не добавляются.

### API / data layer
- `get_job_nodes`, enrich priorities, awaiting-launch-resources
- `get_cluster_snapshot`, list workspace notebooks, pause/resume notebook
- Таймауты запросов, аккуратнее JSON/ошибки, generation в кэшах против stale updates
- Путь `token.json` относительно корня проекта
- Allocation-wide `Who`, workspace и ноды jobs/Jupyter сначала берутся из
  `mls_kube_pod_status_phase`. Если `/allocations/.../nodes` показывает больше
  allocated GPU, чем покрыла Monitoring-метрика, пробел заполняется из
  `/queues/{id}/pods` для owner/default/shared. Эти ответы кэшируются на 5 минут,
  а последние достоверные владельцы сохраняются на диск для переживания 429.

### Docs / tests
- Обновлены README и agents/PROJECT.md
- Юнит-тесты: filters, priorities, cluster snapshot, cache utils

## Keybindings (новое/изменённое)

| Клавиша | Действие |
|---------|----------|
| `1` / `2`/`Q` / `3` | Jobs / Nodes / Jupyters |
| `N` | Раскрыть ноды задачи |
| Tab | Фильтры (realtime для status/queue) |
| `</>` | Сортировка по GPU asc/desc |
| `S` | Setup workspace/allocation/queue |
| Esc | Назад / закрыть (не quit) |
| Ctrl+C | Выход |

## Notes

- Смена **аллокации** в фильтре намеренно применяется по Esc (нужен reset кэшей), а не live.
- Для Resume Jupyter может понадобиться `workspace_ns` в `config.toml`, если namespace не пришёл из API.

## Что умеет

- **Список задач** — отображает имя, статус, приоритет, очередь, описание, время создания, число GPU, среднюю утилизацию GPU за последний час (**Utlz**) и тип инстанса
- **Выбор воркспейса, аллокации и очереди при старте** — если значения не заданы в `config.toml`, MTOP предлагает выбрать их в меню и сохраняет выбор в конфиг
- **Фильтрация** — фильтр по статусам и очередям, переключение аллокации
- **Поиск** — поиск по имени/описанию/статусу/типу инстанса
- **Загрузка GPU** — текущая и суммарная утилизация GPU для аллокации и выбранной очереди; отдельно показываются вытесняемые shared-ресурсы
- **Ноды** — список нод выбранных через Tab очередей с фильтрами all/used/full/partial/free, типом нагрузки, поиском и деталями
- **Jupyter** — отдельный список notebook-серверов выбранных очередей с нодой, GPU и владельцем
- **Действия над задачей** (Enter) — просмотр логов через API клауда (долго) и с NFS (быстро и более полно), SSH на rank 0 задачи, перезапуск и остановка задачи

## Установка и запуск

Тут надо один раз пережить процесс получения ключей в клауде
1. ```git clone https://github.com/Elluran/MTOP.git``` 
2. Создайте и заполните `creds.toml` в корне проекта. 

```
client_id = ""
client_secret = ""
workspace_api_key = ""
workspace_id = ""
```

Для этого надо открыть свой профиль в cloud.ru и перейти в "Ключи доступа", там создать ключ (можно нажать сюда https://console.cloud.ru/profile/apiKeys). Key ID (логин) — это client_id, а Key Secret (пароль) — это client_secret. 

Далее надо получить ключи для workspace. Distiruted Train -> Обзор -> Воркспейсы -> Нажать на название воркспейса -> API Keys Distributed Train. x-workspace-id — это workspace_id, x-api-key — это workspace_api_key


3. Активируйте своё conda окружение `conda activate your_env`
4. `pip install -e .`
5. `mtop`

Тесты: `PYTHONPATH=src python -m unittest discover -s tests -v`


## Клавиши

| Клавиша | Действие |
|---------|----------|
| ↑ / ↓ | Навигация по задачам |
| Enter | Меню действий над задачей |
| `N` | Показать/скрыть ноды выбранной задачи |
| `<` / `>` | Сортировка по GPU (возрастание / убывание) |
| Tab | Меню фильтров (статусы, очереди, аллокация) |
| `/` | Поиск |
| `1` | Задачи |
| `2` / `Q` | Ноды |
| `3` | Jupyter |
| `S` | Сменить workspace, аллокацию и очередь, для которой делается сводка |
| Esc | Назад / закрыть |
| Ctrl+C | Выход |

## Остальное

- Описание проекта для агентов [`agents/PROJECT.md`](agents/PROJECT.md)
- Код написан ллмками чуть более чем полностью, содержит баги
- Если нашли багу, то создавайте issue или mr

## Планы на когда-нибудь
- Добавить отображение ретрайев
- Сделать более удобный выбор файлов логов
- Поддержать выбор логов от разных ретрайев
- Поправить все баги

## Tg-bot
