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
- Приоритет берётся из `/queues/{id}/jobs` (раньше часто был medium)
- Фильтр InQueue через `/awaiting-launch-resources`
- Сохранены колонки Description и Queue
- `N` — inline-дерево нод у выбранной задачи
- `</>` — сортировка по числу GPU
- Меню Enter показывает status/priority/queue/GPUs/nodes

### Nodes (2) + Jupyter (3)
- Вместо одноразового free-nodes report — вкладки Nodes / Jupyter
- Cluster snapshot с раздельным кэшем capacity/inventory
- Nodes: фильтры all/used/full/partial/free, тип Job/Jupyter, очередь, поиск, details
- Scope по очередям, выбранным на Jobs (Tab), а не по всей аллокации подряд
- Jupyter: полный список (`running` по умолчанию / `all`), description/теги из notebooks API
- Пустой description показывается как `MISSING` красным (проверка биллинг-тегов)
- Enter на Jupyter: details + Pause/Resume
- `</>` сортировка по GPU на обеих вкладках
- Полоска occupancy: jobs / jupyter / reclaimable shared / effective free

### API / data layer
- `get_job_nodes`, enrich priorities, awaiting-launch-resources
- `get_cluster_snapshot`, list workspace notebooks, pause/resume notebook
- Таймауты запросов, аккуратнее JSON/ошибки, generation в кэшах против stale updates
- Путь `token.json` относительно корня проекта

### Docs / tests
- Обновлены README и agents/PROJECT.md
- Юнит-тесты: filters, priorities, cluster snapshot, cache utils

## Keybindings (новое/изменённое)

| Клавиша | Действие |
|---------|----------|
| `1` / `2`/`Q` / `3` / `4` / `5` / `6` | Jobs / Queue / Jupyter / Nodes / Tags / Settings |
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

- **Список задач** — отображает имя, статус, приоритет, очередь, описание, время создания, число GPU, среднюю утилизацию GPU за последний час (**Utlz**), тип инстанса и время работы
- **Выбор воркспейса, аллокации и очереди при старте** — если значения не заданы в `config.toml`, MTOP предлагает выбрать их в меню и сохраняет выбор в конфиг
- **Фильтрация** — фильтр по статусам и очередям, переключение аллокации
- **Поиск** — поиск по имени/описанию/статусу/типу инстанса
- **Загрузка GPU** — текущая и суммарная утилизация GPU для аллокации и выбранной очереди; отдельно показываются вытесняемые shared-ресурсы
- **Ноды** — список нод выбранных через Tab очередей с фильтрами all/used/full/partial/free, типом нагрузки, поиском и деталями
- **Jupyter** — отдельный список notebook-серверов выбранных очередей с нодой, GPU и владельцем
- **Tags** — сводка по тегам (`#ID1234`) из описаний задач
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

Внутри Jupyter Server в MLSpace `workspace_api_key` и `workspace_id` можно оставить пустыми: они берутся из переменных окружения, которые выставляет образ (`GWAPI_KEY` и `WORKSPACE_ID`/`MLS_NTB_WORKSPACE_ID`/третий сегмент `NB_PREFIX` — те же, что читает `client_lib`); значение из файла всегда приоритетнее. У `client_id`/`client_secret` аналогов в окружении нет, а публичное API без Bearer-токена запросы не принимает.

### Gateway mode (без client_id/client_secret)

Если `client_id`/`client_secret` не заданы, но в окружении есть `GWAPI_ADDR`, `GWAPI_KEY` и `NAMESPACE` (то есть mtop запущен внутри Jupyter Server в MLSpace), mtop не падает, а переключается на внутренний gateway — то самое API, с которым работает `client_lib` (`http://$GWAPI_ADDR`, заголовки `X-Api-Key` + `X-Namespace`, без токена). Запросы к gateway всегда идут напрямую, минуя `http_proxy` (это адрес внутри кластера).

Что работает: список задач, логи через API, логи с NFS, SSH на rank 0, остановка, перезапуск, список нод задачи.

Чего у gateway просто нет (поэтому это скрыто, а не показано пустым):

| Возможность | Причина |
|-------------|---------|
| Вкладки Queue, Jupyter, Nodes, Tags | нужны allocations/queues/pods из публичного API |
| Бар GPU и занятость очереди | нет `resources_status` и `/nodes` |
| Колонки `P`, Description, Queue, GPUs, Utlz, Instance Type | в списке задач gateway только `job_name`, `status`, `created_at` |
| Поля Allocation и Queue в Settings | нечего перечислять |
| Статус Starting и Utlz | Monitoring API требует Bearer-токен и `project_id` |

Duration считается для живых задач (сейчас минус время создания); у завершённых gateway не отдаёт время окончания, поэтому колонка пустая. Логи живой задачи gateway отдаёт потоком и не закрывает соединение — чтение ограничено (25 с, 20000 строк, 5 с простоя), последняя строка сообщает, почему чтение остановилось. При старте в stderr печатается, каких ключей не хватает и что режим ограничен.


3. Активируйте своё conda окружение `conda activate your_env`
4. `pip install -e .`
5. `mtop`

Тесты: `pytest tests -q` (или `uv sync` и `uv run pytest` — pytest объявлен dev-зависимостью, пакет ставится в `.venv` из `src/`). Именно pytest, а не `python -m unittest discover`: `tests/conftest.py` фиксирует бэкенд (публичное API) для всех тестов, иначе на машине с пустым `creds.toml` они пойдут в gateway. Тесту, который проверяет gateway, флаг переключает сам тест.

Линт: `ruff check src/ tests/` (конфиг в `pyproject.toml`)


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
| `2` / `Q` | Очередь (free-nodes сводка по `queue_name`) |
| `3` | Jupyter |
| `4` | Ноды |
| `5` | Теги |
| `6` | Настройки |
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
