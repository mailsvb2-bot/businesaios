# Deploy (Canonical)

See `docs/DEPLOYMENT_CONTRACT.md` for the deployment source of truth.

## Linux systemd — canonical production server path

Assume the repository is in `/opt/businesaios`, the virtualenv is `/opt/businesaios/.venv`, and production environment files live under `/etc/businesaios/`.

The mandatory core profiles are:

- `APP_PROFILE=api` → `businesaios-api.service`
- `APP_PROFILE=worker` → `businesaios-worker.service`

Core runtime:

```bash
sudo APP_DIR=/opt/businesaios deploy/systemd/install.sh
```

This installs and restarts both mandatory services above.

Enable the optional Telegram long-polling connector only when that provider is actually used (`APP_PROFILE=telegram`):

```bash
sudo ENABLE_TELEGRAM_CONNECTOR=1 APP_DIR=/opt/businesaios deploy/systemd/install.sh
```

Useful checks:

```bash
systemctl --no-pager --full status businesaios-api.service businesaios-worker.service
curl -fsS http://127.0.0.1:${API_PORT:-8000}/health
curl -fsS http://127.0.0.1:${API_PORT:-8000}/readyz
curl -fsS http://127.0.0.1:${WORKER_HEALTH_PORT:-8087}/health
curl -fsS http://127.0.0.1:${WORKER_HEALTH_PORT:-8087}/ready
journalctl -u businesaios-api.service -n 200 --no-pager
journalctl -u businesaios-worker.service -n 200 --no-pager
```

The installer records deployment state under `/opt/businesaios/data/deployment/release_state.json` by default and removes the historical `businesaios-telegram.service` / `businesaios-evolution.service` units after the canonical core is installed successfully.

## Docker Compose

Put a production-compatible `.env` next to `deploy/docker-compose.yml` and start the channel-agnostic core:

```bash
docker compose -f deploy/docker-compose.yml up -d --build businesaios_api businesaios_worker
```

Check:

```bash
docker compose -f deploy/docker-compose.yml ps
curl -fsS http://127.0.0.1:${API_PORT:-8000}/readyz
curl -fsS http://127.0.0.1:${WORKER_HEALTH_PORT:-8087}/ready
```

If Telegram long polling is required, enable its explicit Compose profile:

```bash
docker compose -f deploy/docker-compose.yml --profile telegram up -d --build
```

Webhook-based providers remain attached to the API/provider-webhook runtime; do not create an always-on service for each messenger.

## Серверы генерации и мост UCR

Это отдельные контейнеры рядом с приложением. По умолчанию не запускаются, наружу порты не открывают.

```bash
cp deploy/gateways.env.example deploy/gateways.env && chmod 600 deploy/gateways.env
```

Заполните ключи и запустите:

```bash
docker compose -f deploy/gateways.compose.yml --env-file deploy/gateways.env --profile visual up -d --build
```

В настройках приложения укажите `VISUAL_GATEWAY_URL=http://127.0.0.1:8096` и тот же `VISUAL_GATEWAY_TOKEN`.

- Яндекс: вместо ключа API можно положить ключ сервисного аккаунта в `deploy/gateway-secrets/authorized-key.json` и задать `YANDEX_ART_AUTHORIZED_KEY_FILE`. Тогда токены обновляются сами.
- Переезд с сервера ClientPlatform: остановите старый контейнер, укажите его каталог в `VISUAL_PROVIDER_DATA_DIR` и `VISUAL_GATEWAY_UPSTREAM_CLIENT_ID=clientplatform`. История заданий и защита от повторной оплаты сохранятся.
- Мост UCR запускается так же с `--profile ucr` и слушает `http://127.0.0.1:8098`. Настройки на стороне приложения: `docs/PORT_CUTOVER_RUNBOOK_V1.md`.

## Российские сертификаты

Сертификаты Минцифры лежат в `deploy/certs`. Доверие включается только для нужного сервиса, а не для всего сервера:

- MAX: приложению нужен путь к `russian_trusted_root_ca.crt` (имя настройки — в `docs/PORT_CUTOVER_RUNBOOK_V1.md`).
- GigaChat: серверу генерации уже подключён `russian_trusted_ca.pem` (корневой и промежуточный).

Промежуточный сертификат действует до 6 марта 2027 года. Тест начнёт падать за 30 дней до срока.

## Release acceptance

A server release is accepted only when:

1. the deployed Git SHA/tag is the intended release;
2. migrations complete successfully;
3. `businesaios-api.service` and `businesaios-worker.service` are active (or their Compose equivalents are healthy);
4. API `/health` and `/readyz` are successful;
5. worker `/health` and `/ready` are successful;
6. recent service logs contain no startup crash loop;
7. the canonical post-deploy smoke/user journey succeeds.

Do not use the historical `RUN_MODE=telegram/evolution` pair as the platform deployment model. Those names remain only as internal compatibility implementation details behind `scripts.server.run_profile`.

## Резервные копии

1. На другом компьютере выполните `age-keygen -o businesaios-backup.key`. Закрытый ключ храните там: на сервере он не нужен, без него копию не прочитать.
2. В `/opt/businesaios/.env` впишите открытый ключ `BAI_BACKUP_AGE_RECIPIENT=age1...` и, для второго места хранения, `BAI_BACKUP_S3_URL=https://сервер/бакет` с ключами доступа.
3. Установите с `ENABLE_BACKUPS=1`. Копия создаётся каждый час, свежесть проверяется каждые 15 минут: `systemctl status businesaios-backup businesaios-backup-freshness`.

Копия содержит базу PostgreSQL (если задан `POSTGRES_DSN`) и каталог данных. Локальные копии старше 14 дней удаляются только после новой успешной; срок хранения в S3 задаётся в самом бакете.

Проверка восстановления (раз в месяц, с закрытым ключом): `BAI_BACKUP_AGE_IDENTITY_FILE=путь scripts/server/encrypted_backup.sh restore-check`. Настоящее восстановление: `age -d -i ключ файл.tar.age | tar x`, затем `pg_restore` в пустую базу и возврат каталога `data`.
