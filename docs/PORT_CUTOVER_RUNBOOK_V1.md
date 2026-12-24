# Cutover ClientPlatform → BusinesAIOS (волна 12) — runbook

Статус: документ и флаги. Реальный cutover в рамках порта **не выполнялся**:
он требует операционных доказательств с прода (остановленный legacy-воркер,
токен в vault, готовый ingress), которых в песочнице нет.

## Флаги (все по умолчанию выключены, fail-closed)
| Флаг | Значение | Где читается |
|---|---|---|
| `BUSINESAIOS_ALLOW_NETWORK` | `1` — разрешить сетевые эффекты | runtime/_internal/http_transport.py |
| `BUSINESAIOS_UCR_GATEWAY_ENABLED` | `1` — включить клиент UCR /v1 | interfaces/ucr/gateway.py |
| `BUSINESAIOS_UCR_GATEWAY_URL` | https://… (http только loopback) | interfaces/ucr/gateway.py |
| `BUSINESAIOS_UCR_GATEWAY_TOKEN_REFERENCE` | `env:ИМЯ` (vault: не поддержан) | interfaces/ucr/gateway.py |
| `BUSINESAIOS_UCR_GATEWAY_TIMEOUT_SEC`, `_MAX_RESPONSE_BYTES` | лимиты | interfaces/ucr/gateway.py |
| `BUSINESAIOS_UCR_GATEWAY_URL` для своего моста | `http://127.0.0.1:8098` (контейнер из `deploy/gateways.compose.yml`, профиль `ucr`) | gateways/ucr_sidecar |
| `BUSINESAIOS_MAX_CA_FILE` | путь к `deploy/certs/russian_trusted_root_ca.crt` | runtime/business_autonomy/provider_transport_bindings.py |
| `BAI_MEDIA_LINK_SECRET` | Секрет не короче 32 знаков для личных ссылок на файлы уроков. Нужен и боту, и API, одинаковый. Вместе с `PUBLIC_BASE_URL` (https) включает выдачу файлов; пусто — урок с загруженным файлом не отправляется. Смена секрета отключает старые ссылки | application/business_flows/media_library.py |
| `BAI_RESOURCE_ALERT_CHAT_IDS` | Чаты Telegram через запятую, куда идут предупреждения о лимитах генерации, сбоях сервисов и балансе Яндекса. Пусто — монитор выключен. Нужны также `BAI_BUSINESS_AUTOMATION_ENABLED=1` и `VISUAL_GATEWAY_URL`. Команда `/resources` работает и без этого, только для администратора платформы | runtime/integration/business_automation_loop.py |
| `BAI_RESOURCE_WATCH_INTERVAL_S` | Как часто проверять ресурсы, секунд. По умолчанию 300, не чаще 60 | runtime/integration/business_automation_loop.py |
| `BAI_BALANCE_ALERT_THRESHOLDS` | Пороги баланса Yandex Cloud для предупреждений, по умолчанию `5000,2000,1000,500,100,0` | runtime/handler_impl/domains/user_ops.py |
| `BAI_PARTNER_DISCOVERY_ENABLED` | `1` — `/partner_campaign Название \| N \| слова` ищет открытые сообщества ВКонтакте и готовит предложения. Никому не пишет. По умолчанию выключено | runtime/_internal/effects_domains/marketing.py |
| `BAI_VK_SEARCH_ACCESS_TOKEN` | Ключ пользователя ВКонтакте для поиска. Если не задан, берётся ключ подключённого сообщества; ВКонтакте может отказать ему в поиске | runtime/_internal/effects_domains/marketing.py |
| `BAI_PUBLIC_WEB_ENABLED` | `1` — процесс бота сам отдаёт публичные страницы, архив личных данных и Mini App на порту `TELEGRAM_HEALTH_PORT` (8088). Работает и при длинном опросе, и при webhook. Прокси должен направлять на этот порт пути `/clientplatform/`, `/e/` и адрес webhook. Без `PUBLIC_BASE_URL` с HTTPS не включается. По умолчанию выключено | runtime/entrypoints/telegram_longpoll.py |
| `BAI_TELEGRAM_MINI_APP_ENABLED` | `1` — кабинет внутри Telegram: кнопка в главном меню кабинета и адрес `/clientplatform/cockpit`. Нужен `BAI_PUBLIC_WEB_ENABLED=1`. По умолчанию выключено | runtime/integration/telegram_mini_app.py |

Транспорт UCR внедряется исполнителем: `runtime/_internal/effects_clients/ucr_gateway_transport.py`
(внутри запечатанного сетевого периметра, переиспользует `sync_request`).

## Порядок переключения (по одному каналу)
1. Остановить legacy-воркер и polling канала в ClientPlatform; зафиксировать доказательство.
2. Положить новый credential в хранилище секретов (ProviderAdmin), не меняя бот/группу.
3. Поднять ingress BusinesAIOS, проверить callback-хост.
4. Прогнать `runtime/business_autonomy/messenger_cutover_admission.check_cutover_admission`
   с реальными `ChannelTransferEvidence` для выбранного провайдера. Только `allowed` → дальше.
5. Включить `BUSINESAIOS_ALLOW_NETWORK=1`, регистрировать webhook через ProviderWebhookReconciler.
6. Smoke: `/start`, `/cockpit`, `/series`, `/leads` в боте; проверить журнал фактов.
7. Откат: выключить флаг, вернуть legacy-воркер (данные в ClientPlatform не удалялись).

## Миграция данных
Автоматического переноса БД ClientPlatform нет (SQL-курсоры донора помечены obsolete
в parity.json). Перенос записей — отдельная задача с выгрузкой и replay в факты.
