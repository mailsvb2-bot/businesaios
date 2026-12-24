# Что осталось перенести из ClientPlatform (сверка с PR #615)

Дата: 24.12.2026. Это снимок, а не доказательство паритета.

- Донор: `mailsvb2-bot/clientplatform` @ `b2fdf2d0` (весь репозиторий, не только `application/`).
- Цель: ветка PR #615 @ `1190bad6`.
- Метод: опись функций, таблиц и модулей скриптом; затем поиск по смыслу и чтение кода по пунктам ниже. Тесты не запускались, внешние сервисы не вызывались.
- «Не найдено» означает: нет ни по имени, ни по характерным вызовам API в рабочем коде (без `tests/`, `canon/`).

## Коротко

1. Кода перенесено много, но 9 модулей числятся перенесёнными и **никем не вызываются** (раздел 1).
2. Настоящих пробелов немного, но они крупные: запуск и остановка рекламы, автоматические отправки, перенос данных, мини-приложение, серверы генерации, резервные копии (раздел 2).
3. **Запас по строкам равен нулю**: 447148 из 447148 (`tests/arch/test_canon_collapse_principles.py`). Файлов 6009 из 6012. Любой новый код требует такого же сокращения или решения владельца о лимите.

## Что закрыто в ветке `claude/clientplatform-full-transfer`

- Реклама: бюджет, модерация, остановка, черновики, видео, отчёты из настоящего кабинета. Дублирующий «пробный» контур удалён.
- Плановые запуски: через DecisionCore, по умолчанию выключены.
- Кабинет внутри Telegram (Mini App): все экраны кабинета и формы. Нажатие становится обычным обновлением Telegram и идёт через тот же приём, DecisionCore и исполнитель. По умолчанию выключен.
- Веб-вход бота: публичные страницы, архив личных данных и Mini App обслуживает сам процесс бота (`BAI_PUBLIC_WEB_ENABLED=1`, `build_web_app` в `runtime/entrypoints/telegram_longpoll.py`), и при длинном опросе, и при webhook. До этого они были подключены к приложению `build_telegram_webhook_app`, которое рабочий запуск не использовал. Там же исправлена ошибка построения состояния; рабочий приём (длинный опрос) ею не затрагивался.
- Личные данные: полный архив по одноразовой ссылке на 15 минут; удаление стирает события, архив решений, снимки, отправленные сообщения и точки восстановления, работает и на PostgreSQL (раньше на нём не работало). Остаются учёт бизнеса и отказы от рассылок.
- Объединение аккаунтов: `/accountreview КОД merge …`, только администратор платформы, после двух подтверждений; передаются роли и открытые заявки.
- Назначение сотрудников на заявки уже есть: `/lead_assign`, `/lead_claim`; теперь только из команды этого бизнеса.
- Кабинет, цены, платежи, услуги и правила автоматизации работают с выбранным бизнесом, если у владельца их несколько.
- Серверы генерации, оформления и мост UCR: `gateways/`, запуск через `deploy/gateways.compose.yml`. Обновление IAM-токенов Яндекса внутри сервера генерации. Старый формат задания (`VISUAL_PROMPT_MODE=legacy`, около 1300 строк) не перенесён: приложение его не создаёт.
- Монитор ресурсов: `/resources` для администратора платформы и предупреждения в чаты `BAI_RESOURCE_ALERT_CHAT_IDS` (лимиты, сервисы, баланс Яндекс Облака).
- Файлы: владелец присылает в Telegram файл до 20 МБ с подписью-командой: урок (`/programs add`), материал урока (`attach`), картинка и ролик объявления
  (`/ad_creative`, `/ad_video`), визуал мероприятия (`/event_asset`). Участник получает личную подписанную ссылку; доступ и оплата проверяются при каждом открытии.
  Готовое изображение студии, макет или заказанный ролик уходит в объявление без скачивания (`gen:`, `layout:`, `video:`).
  Файлы лежат в каталоге данных и попадают в шифрованную копию. Отдельное S3-хранилище донора не перенесено: файлы больше 20 МБ бот из Telegram получить не может, они идут внешней ссылкой.
- Картинки и ролики серии встреч уходят клиенту перед текстом (раньше сохранялись, но не отправлялись; нужен `BAI_PHOTO_DELIVERY_ENABLED`).
- Одновременная работа бота и API: одна операция с расходами на бизнес, «стоп» во время запуска выполняется до снятия блокировки; записи клиентов
  читаются в порядке сохранения. Проверено двумя писателями на SQLite и PostgreSQL (`tests/integration/test_two_writer_races.py`).
- ИИ (только YandexGPT или GigaChat): идеи сцен в `/studio`, черновик анонса `/announce N ии описание`. Без него — готовые шаблоны.
- Мероприятия: источники участников и возврат рекламы по подтверждённому расходу на экране события, `/event_paid код | номер платежа`.
- Намеренное отличие: донор стирал тексты сообщений клиентов из воронки через 168 часов. Здесь журнал событий не переписывается;
  данные человека удаляет `/delete_my_data`. Срок хранения — решение владельца.
- Лимит строк поднят владельцем 24.12.2026 с 447148 до 462000. Лимит файлов прежний.
- 8 из 9 модулей раздела 1 подключены к владельцам или заменены их кодом: `/ad_report`, `/ad_trial_*` (лиды и записи считаются из своих фактов), `admin:kpi`,
  экран мессенджеров, совет в черновике ИИ, `/partner_email`, `/partner_stats`, `/attendance N ucr …`, `/xp_attendance`.
- Мероприятия: напоминания за сутки, 3 часа и 15 минут и извещение о переносе уходят всем, кто сам подключил мессенджер (плановые запуски или `/event_notices`). ВКонтакте и MAX идут через согласование; каждое сообщение перепроверяется прямо перед отправкой.
- Поиск партнёров во ВКонтакте: `/partner_campaign Название | N | слова` (`BAI_PARTNER_DISCOVERY_ENABLED`, по умолчанию выключен). Готовит предложения, никому не пишет.
- Черновики ИИ на входящие обращения готовит плановый цикл (`business_automation_loop`), одно обращение за проход.
- Почта бизнеса: проверка и отправка с собственного ящика (раньше исполнитель этого не умел).

- Публичные страницы: `/clientplatform/b/…` с формой заявки, `/clientplatform/acquire`, `/e/…` → страница события на сайте (`BAI_PUBLIC_SITE_URL`).

- Перенос данных: `scripts/migration/donor_import.py --donor env:ИМЯ_ПЕРЕМЕННОЙ` читает рабочий PostgreSQL одним снимком только на чтение (34 таблицы). Отказы от сообщений и согласия записываются одной операцией вместе с мероприятиями и регистрациями; при противоречии в согласиях импорт останавливается целиком. `--with-customers` создаёт карточки клиентов, страницы мероприятий, программы и записи на них. Прогресс уроков, история продаж и расходы на рекламу не переносятся и видны в отчёте или остаются в исходной базе.
- Зашифрованные резервные копии: `scripts/server/encrypted_backup.sh`, таймеры systemd, инструкция в `deploy/README_DEPLOY.md` (включаются `ENABLE_BACKUPS=1`).

Осталось: разделы 2 и далее. Таблицы ниже описывают состояние до этой ветки.

## 1. Код есть, но не подключён

Имя модуля не встречается ни в одном другом рабочем файле, только в тестах. Все лежат в `application/business_flows/`.

| Модуль | Строк | Что не работает для пользователя |
|---|---|---|
| `sales_orchestration` | 286 | план продаж, передача человеку, выбор ступени предложения |
| `customer_activity` | 175 | сводка активности клиентов |
| `partner_outreach` | 162 | очередь обращений к партнёрам и разбор ответов |
| `capability_parity` | 154 | сводка доступности мессенджеров и Директа |
| `yandex_campaign_diagnostics` | 149 | диагностика кампаний Директа |
| `creative_growth_outcomes` | 135 | результаты креативов и рекомендации по ним |
| `ucr_attendance_pilot` | 129 | посещаемость из UCR |
| `promotion_attribution` | 101 | откуда пришли заявки с продвижения |
| `public_business_entry` | 99 | публичная страница бизнеса с формой заявки |

Итого 1390 строк. Перед подключением каждого модуля проверить, не закрыта ли функция уже другим владельцем: тогда модуль удаляется и освобождает строки. `delivery_routing` используется только импортом данных.

## 2. Чего нет

### P0. Без этого ClientPlatform нельзя выключать

| # | Возможность | Что в ClientPlatform | Что в #615 |
|---|---|---|---|
| 1 | Запуск и остановка рекламы, бюджет | `integrations/yandex_direct_{actions,budget,moderation}.py` | Согласия и очередь есть, но транспорт (`runtime/ads/connector_wiring.py`, `_dispatch`) умеет только `list_campaigns`, `list_ad_groups`, `upload_image`, `publish_ad`, `ad_status`. `read_budget`, `configure_budget`, `moderate_ad`, `suspend_ad` дают `direct_action_unsupported` даже при включённых флагах |
| 2 | Создание управляемой кампании | `UNIFIED_CAMPAIGN` в `integrations/yandex_direct.py` | Не найдено; публикация идёт в уже существующую кампанию и группу |
| 3 | Перенос данных | 131 таблица, рабочая база PostgreSQL | `runtime/platform/donor_db_reader.py` читает 34 таблицы, SQLite и PostgreSQL |
| 4 | Автоматические напоминания о записи | `runtime/booking_reminders.py`, фоновая очередь | Отправка есть по команде `/send_reminders`; запуска по расписанию не найдено |
| 5 | Автоматические прогревы и дожим после мероприятий | планировщик `runtime/dispatch_runtime.py` | Отправка по команде владельца; расписания не найдено |
| 6 | Серверы генерации | `visual_provider_gateway/`, `visual_gateway/` | Только клиент (`visual_gateway_client.py`), серверной части нет |
| 7 | Резервные копии | шифрование, S3, проверка свежести, таймеры systemd | `pg_dump` и шифрование только внутри CI; рабочего расписания и хранилища нет |

### P1. Видимые пользователю возможности

| # | Возможность | Состояние в #615 |
|---|---|---|
| 8 | Мини-приложение Telegram (`runtime/cockpit_http.py`, 8 экранов, вход по `initData`) | Проверки `initData` и экранов нет. Близкие функции есть в веб-кабинете и `/cockpit`. Нужно решение: переносить или признать заменённым |
| 9 | Публичная страница бизнеса `/b/…` с заявкой | Логика есть, веб-маршрута нет (см. раздел 1) |
| 10 | Автоматическая работа Sales AI с входящими | Черновик по действию владельца есть; фонового обработчика нет (манифест: `inventory`) |
| 11 | Поиск партнёров во ВКонтакте | Добавление вручную и кампании есть; поискового коннектора нет |
| 12 | Видео в объявлениях Директа | Не найдено; картинки поддерживаются |
| 13 | Выгрузка персональных данных файлом по ссылке | Есть сводка `/export_data`; архива и одноразовой ссылки нет |
| 14 | Удаление данных вне журнала событий | Заказы и ledger не покрыты |
| 15 | Объединение аккаунтов | Есть предпросмотр и два подтверждения; самого объединения нет (`inventory`) |
| 16 | Назначение нескольких сотрудников на продажи | Не реализовано (манифест) |
| 17 | Уведомление участников после переноса мероприятия | Автоматической отправки нет (манифест) |

### P2. Эксплуатация

| # | Возможность | Состояние в #615 |
|---|---|---|
| 18 | Сервер `ucr_gateway_sidecar` | Клиент и запуск конференции есть, самого шлюза нет |
| 19 | Монитор ресурсов, сервисов генерации и баланса Яндекса | Не найдено |
| 20 | IAM-токены Yandex Cloud с обновлением | Не найдено |
| 21 | Хранилище медиа (файлы/S3) с раздачей | Не найдено |
| 22 | Сертификаты НУЦ (`deploy/certs`) | Не найдены; нужны, если сервисы с ними остаются |
| 23 | Проверки конкурентности на PostgreSQL (бронь, расходы, очередь, партнёры) | Частично; сравнить с `scripts/probe_postgres_*` |

## 3. Решения владельца

- **Программы обучения.** По `CAPABILITY_MAP.md` они исключены решением от 23.10.2026 (69 функций), но публикация программ и уроков уже есть в `main`. Подтвердить, что остаток нужен.
- **Мини-приложение Telegram.** Переносить или считать веб-кабинет заменой.
- **Лимит строк.** Сокращать код или увеличить.
- **Зарубежные генераторы** (OpenAI, Runway). В #615 для видео разрешён только `yandexart_motion`, в доноре есть и другие.

## 4. Таблицы, которые импорт не читал на 24.12.2026 (114; 17 из них теперь читаются)

Среди них важные для пользователей: согласия и отписки (`clientplatform_event_commercial_*`, `clientplatform_sales_contact_suppressions`), мероприятия и регистрации (`clientplatform_events`, `*_event_registrations`, `*_event_sessions`), программы (`programs`, `lessons`, `enrollments`, `lesson_progress`), расходы (`ad_spend_authorizations`, `ad_spend_consent_receipts`, `ad_managed_campaigns`), история продаж (`clientplatform_sales_events`, `*_followups`, `*_handoffs`), партнёры (`partner_campaigns`, `partner_outreach_approvals`), лестницы (`commercial_ladders`, `commercial_ladder_steps`), профили и направления (`business_profiles`, `clientplatform_activity_directions`), аккаунты (`accounts`, `account_channel_identities`).

Согласия и отписки переносить первыми: потерять их значит написать тем, кто отказался. Очереди, аренды, одноразовые токены и `schema_migrations` переносить не нужно. Секреты (`connection_credentials`, `managed_bot_credentials`) вводятся заново.

## 5. Порядок работ

1. Довести CI у #615 и влить; #614 закрыть (его коммиты уже внутри); остаток #613 перенести с разбором конфликтов в 3 файлах.
2. Разобрать раздел 1: подключить или удалить. Это же даст запас по строкам.
3. P0 №1–2: реклама. Проверять без реальных трат.
4. P0 №4–5: расписание поверх существующей очереди.
5. P0 №3: импорт из PostgreSQL, начиная с согласий.
6. P0 №6–7: серверы генерации и резервные копии.
7. P1, затем P2.
8. Выключать ClientPlatform только по `docs/PORT_CUTOVER_RUNBOOK_V1.md`.

## Приложение. Функции без отметки в CAPABILITY_MAP

539 функций верхнего уровня (11938 строк) в `clientplatform/application`, без программ обучения. **Это очередь на проверку, а не список отсутствующего**: карта датирована 23.10.2026, и часть функций с тех пор перенесена под другими именами. Знак `=` значит, что в #615 есть функция или класс с тем же именем.

| Модуль | Функций | Строк | Функции |
|---|---|---|---|
| native_member_interactions | 33 | 966 | `_ad_spend_launch_message`, `_event_edit_message`, `_event_edit_result`, `_event_promotion_yandex_message`, `_behavior_message`, `_programs_message`, `_program_reference`, `_program_kind_label`, `_program_draft_message`, `_program_draft_archive_confirm`, `_program_draft_archive_result`, `_program_lessons_message`, `_program_lesson_detail_message`, `_program_lesson_title_edit_message`, `_program_lesson_title_result`, `_program_lesson_content_kinds_message`, `_program_lesson_content_edit_message`, `_program_lesson_content_result`, `_program_lesson_move_result`, `_program_lesson_archive_confirm`, `_program_lesson_archive_result`, `_program_direction_message`, `_program_title_input`, `_program_create_help`, `_program_create_result`, `_program_lesson_help`, `_program_lesson_kind_message`, `_program_lesson_result`, `_program_publish_result`, `_program_deliver_help`, `_program_deliver_result`, `_business_retire_confirm`, `_business_retire_result` |
| visual_scene_variants | 20 | 663 | `_clean`=, `_staged_transformation`, `_fallback_directions`, `_score_variant`=, `_safe_direction_for_composition`=, `style_only_restyle_variant`=, `_fallback_variant_copy`, `_fallback_variants`=, `_safe_ai_direction_text`, `_parse_variant_items`=, `_json_object_from_model`, `_parse_ai_variants`, `freeze_visual_scene_bundle`=, `load_visual_scene_bundle`=, `visual_scene_ai_planning_available`, `deterministic_visual_scene_bundle`=, `build_visual_scene_bundle`=, `build_visual_scene_variants`=, `recommended_scene_variant`=, `supplement_scene_variant`= |
| native_customer_interactions | 16 | 381 | `_compact`=, `parse_native_customer_interaction`, `is_native_customer_interaction_input`, `_button`=, `_menu_message`, `_stale_message`, `_page_index`, `_window`=, `_programs_message`, `_program_message`, `_completion_message`, `_slots_message`, `_booking_success_message`, `_booking_unavailable_message`, `_resolve_message`, `process_native_customer_interaction` |
| event_commercial_consent | 9 | 296 | `normalize_marketing_channels`, `build_event_commercial_consent_text`, `commercial_consent_text_sha256`, `public_event_advertiser_label_in_transaction`, `grant_event_commercial_consent_in_transaction`, `active_event_commercial_channels`, `commercial_channel_is_authorized`, `_cancel_not_started_commercial_dispatches`, `revoke_event_commercial_consent_by_registration_token_in_transaction` |
| visual_creatives | 11 | 292 | `frozen_business_visual_scene`, `frozen_business_visual_semantic_qa`, `frozen_business_visual_binding`, `_with_aesthetic_direction`, `_image_variant_count`, `_variant_deadline_seconds`, `_best_image_variant`, `review_business_image_semantics_from_frozen_payload`, `_validate_materialized_image_dimensions`, `_image_background_repair_box`, `_normalize_materialized_image` |
| visual_brand_discovery | 14 | 277 | `_walk_json_objects`, `_normalize_color`, `_host_ascii`, `_normalized_url`=, `_resolved_addresses`, `validate_public_website_url`, `_request_target`, `fetch_public_website_html`, `_first_clean`, `_css_named_colors`, `_pick_named_color`, `_semantic_keywords`, `suggest_brand_from_html`, `discover_brand_from_website` |
| event_owner_flow | 11 | 273 | `_resolve_notification_connection`, `create_and_publish_online_event_in_transaction`, `create_multisession_online_event_draft_in_transaction`, `append_multisession_online_event_draft_session_in_transaction`, `publish_multisession_online_event_draft_in_transaction`, `create_and_publish_multisession_online_event_in_transaction`, `create_and_publish_online_event`, `create_and_publish_multisession_online_event`, `create_multisession_online_event_draft`, `append_multisession_online_event_draft_session`, `publish_multisession_online_event_draft` |
| creative_studio_publication | 16 | 260 | `load_goal_visual_brand`=, `save_goal_visual_brand`, `render_format_for_placement`=, `build_goal_image_variants`, `goal_variant_labels`=, `selected_goal_variant`=, `_select_binding`, `_current_binding`, `_remember`=, `_render_current`, `_attach_render`, `_attach_square`, `_progress_result`, `start_goal_image_variant`, `poll_goal_image_variant`, `list_observable_creative_variants` |
| event_conference_join | 12 | 240 | `ucr_conference_integration_id`=, `ucr_managed_event_provider_available`, `is_managed_event_session_provider`, `_validated_attempt_id`, `_validate_event_session`, `_conference_external_id`, `_prepare_managed_conference`, `_open_and_prepare`, `issue_managed_event_session_join`, `issue_managed_event_owner_join`, `_owner_join_context`, `issue_managed_event_owner_join_for_position` |
| event_delivery_targets | 4 | 228 | `resolve_event_email_target`, `resolve_event_registration_messenger_target`, `resolve_event_messenger_target`, `resolve_event_organizational_targets` |
| sales_intelligence | 3 | 227 | `_record_customer_channel_message`, `record_customer_channel_message`, `record_managed_bot_customer_message` |
| ad_spend | 11 | 210 | `_utc_now`=, `_timestamp`=, `_expiry`, `_report_date`, `_report_timezone`=, `_vault`=, `_redirect_uri`=, `_provider`=, `_refresh_bundle`=, `_read_provider_evidence`=, `prepare_ad_spend_authorization` |
| customer_timeline | 10 | 210 | `_value`=, `_parse_timestamp`=, `_payload`=, `_external_observation_entry`=, `_sales_event_entry`=, `_direct_signed_outcome_money`, `_outcome_money`=, `_outcome_entry`=, `_can_view_attribution`=, `_can_view_outcomes`= |
| yandex_campaign_diagnostics | 6 | 210 | `_value`=, `_clean_name`=, `_load_managed_campaigns`=, `_campaign_batches`=, `_provider_rows`=, `get_yandex_campaign_diagnostics` |
| owner_booking_journey | 6 | 209 | `_utc_now`=, `get_owner_booking_slot`, `cancel_owner_booking_slot`, `replace_owner_booking_slot`, `is_public_storefront_staff`, `connect_public_storefront_customer` |
| bot_gateway | 10 | 208 | `resolve_telegram_route`, `list_active_telegram_routes`, `admit_telegram_update`, `claim_due_ingress_events`, `mark_ingress_event_processed`, `reschedule_ingress_event`, `ensure_telegram_customer_link`, `consume_telegram_staff_bridge`, `consume_telegram_customer_channel_link`, `bot_gateway_health_snapshot` |
| ad_spend_operations | 7 | 206 | `ad_spend_mutations_enabled`, `_provider`=, `_current_launch_authorization`=, `queue_ad_spend_launch`, `queue_ad_spend_stop`, `_superseded_evidence`=, `process_one_ad_spend_operation` |
| public_business_entry | 5 | 185 | `_bounded`=, `_active_business_row`, `get_public_business_entry`, `public_business_entry_url`, `capture_public_business_lead` |
| growth_cockpit | 11 | 180 | `acquisition_source_label`=, `_business_zone`=, `_window_for_days`=, `_today_window`=, `_metrics`=, `_revenue`=, `_what_worked`=, `_money_text`=, `_utc`=, `_current_approved_spend`=, `_economic_next_action`= |
| event_growth | 7 | 179 | `_value`=, `_clean_dimension`=, `build_event_registration_url`, `build_yandex_event_registration_url`, `event_roas`=, `get_event_acquisition_breakdown_in_transaction`, `get_event_acquisition_breakdown` |
| cockpit_growth_analytics | 10 | 178 | `_money`=, `_money_rows`=, `_current`=, `_can_manage_promotions`=, `_can_view_business_results`=, `_advertising_summary`=, `_restricted_business_results`, `build_cockpit_growth_analytics`, `_resolve_actor`, `resolve_cockpit_growth_analytics` |
| event_public_surface | 5 | 178 | `_marketing_block`=, `_registration_form`=, `_points`=, `_sales_landing`=, `render_event_landing_body`= |
| event_sessions | 8 | 178 | `warmup_window_for_sessions`, `validate_warmup_days`=, `select_event_session_for_join`, `configure_event_sessions_in_transaction`, `configure_event_sessions`, `list_event_sessions`, `get_event_warmup_window`, `set_event_session_join_target` |
| managed_bot_owner | 8 | 175 | `get_managed_bot_owner_snapshot`, `_get_webhook_material`, `_revoke_managed_bot_and_credential`, `_snapshot_async`, `_rollback_webhook`, `disable_managed_bot_for_owner`, `activate_managed_bot_for_owner`, `revoke_managed_bot_for_owner` |
| creative_winner | 7 | 174 | `_fingerprint`=, `list_creative_trials`, `list_creative_trial_page`, `resolve_creative_trial_reference`, `resolve_creative_trial_actor`, `preview_creative_winner`, `apply_creative_winner` |
| messenger_switching | 10 | 173 | `_managed_bot_target`, `_vk_target`, `resolve_messenger_public_target`, `_public_target`=, `build_public_messenger_destination`, `list_public_messenger_destinations`, `available_staff_messenger_switches`, `build_staff_switch_command`, `parse_staff_switch_command`, `resolve_staff_switch_destination` |
| ad_goal_autopilot | 3 | 172 | `_configured_minor`=, `_read_goal_evidence`=, `preview_goal_spend`= |
| capability_parity | 8 | 172 | `_omnichannel_runtime_enabled`, `_native_dispatch_runtime_enabled`, `_native_runtime_state`=, `_omnichannel_setup_available`, `_availability`=, `project_messenger_capabilities`, `_project_yandex`=, `get_business_capability_projection` |
| creative_growth_optimizer | 3 | 166 | `_wilson_interval`=, `_successes`, `recommend_creative_growth_allocation` |
| editable_advertising | 10 | 166 | `create_editable_ad_project`, `get_editable_ad_project`, `prepare_editable_ad_source`, `update_editable_ad_composition`, `advance_failed_editable_ad_source`, `bind_editable_ad_source`, `finish_editable_ad_project`, `_render_key`=, `_mark_expired`=, `render_editable_ad_project` |
| creative_studio | 8 | 154 | `_variant_id`, `build_ad_studio_variants`, `_formats`, `_preflight`=, `render_idempotency_key`=, `submit_studio_variant`, `poll_studio_variant`, `_render_when_ready` |
| managed_bot_onboarding | 8 | 153 | `_aware`=, `_created_at`=, `_assert_event_is_current`=, `has_active_telegram_managed_bot`, `begin_telegram_managed_bot_onboarding`, `get_pending_telegram_managed_bot_onboarding`, `record_telegram_managed_bot_created`, `complete_telegram_managed_bot_onboarding` |
| promotion_attribution | 4 | 143 | `promotion_event_window`, `_value`=, `_optional_value`, `load_promotion_attribution` |
| event_analytics | 5 | 137 | `_value`=, `get_event_funnel_in_transaction`, `get_event_funnel`, `link_verified_payment_in_transaction`, `link_verified_payment`= |
| ucr_attendance_pilot | 4 | 136 | `_received_at`=, `_event_id`=, `_payload_fingerprint`=, `sync_ucr_attendance_pilot`= |
| control | 3 | 134 | `create_single_lesson_program`, `prepare_native_program_delivery`, `prepare_program_delivery` |
| event_followups | 5 | 132 | `_channel_priority`=, `_resolve_email_target`=, `_active_followup_visual_asset`=, `_media_dispatch_key`, `_materialize_media`= |
| event_content_plans | 7 | 131 | `_load_goal_visual_brand`=, `_freeze_business_visual_payload`, `set_event_content_mode`, `get_event_content_plan`, `_normalize_message_key`, `event_visual_idempotency_key`=, `prepare_event_stage_visual` |
| event_content_assets | 4 | 129 | `get_event_content_asset`, `_queue_replaced`=, `set_event_content_asset_reference`, `store_generated_event_content_asset` |
| event_warmups | 5 | 124 | `_program_topics`, `_channel_priority`=, `_active_visual_asset`, `_media_dispatch_key`, `_materialize_media`= |
| connections | 10 | 113 | `create_connection`, `activate_connection`, `disable_connection`, `register_managed_bot`, `disable_managed_bot`, `activate_managed_bot`, `revoke_managed_bot`, `list_connections`, `prepare_lesson_dispatch`, `get_dispatch` |
| ad_spend_control | 5 | 112 | `_view`, `request_ad_spend_consent`, `grant_ad_spend_consent`, `revoke_ad_spend_consent`, `get_ad_spend_consent_view` |
| creative_generation | 10 | 111 | `get_active_creative_generation`, `get_creative_generation`, `prepare_creative_generation`, `begin_creative_generation_submission`, `remember_creative_generation_job`, `claim_creative_generation_delivery`, `authorize_creative_generation_redelivery`, `abandon_creative_generation`, `abandon_ambiguous_creative_generation`, `mark_creative_generation_delivered` |
| sales_ai_orchestration | 5 | 105 | `_resolve_verified_offer`, `purge_sales_ai_retention`, `_load_latest_evidence_in_conn`, `load_latest_sales_ai_evidence`, `validate_sales_ai_draft_freshness` |
| activity_directions | 9 | 104 | `create_activity_direction`, `update_activity_direction`, `archive_activity_direction`, `restore_activity_direction`, `get_activity_direction`, `list_activity_directions`, `bind_activity_direction_subject`, `unbind_activity_direction_subject`, `list_activity_direction_bindings` |
| creative_growth_analytics | 3 | 103 | `_analytics_zone`=, `_period`=, `get_creative_growth_outcomes`= |
| ad_spend_consent | 5 | 101 | `_now`=, `request_ad_spend_consent`, `grant_ad_spend_consent`, `revoke_ad_spend_consent`, `list_ad_spend_authorizations` |
| cockpit_customers | 5 | 101 | `_safe_contact`=, `_customer_action`=, `build_cockpit_customer_action_route`, `record_cockpit_observation_feedback`, `resolve_cockpit_customer_action_route` |
| ai_commerce | 3 | 99 | `prepare_ai_commerce_proposal`, `get_commerce_overview`, `request_subscription_expansion` |
| messenger_channels | 5 | 98 | `register_messenger_ingress_route`, `resolve_messenger_ingress_route`, `ensure_channel_customer`, `issue_customer_channel_link`, `consume_customer_channel_link` |
| customers | 8 | 93 | `create_customer`, `get_customer`=, `list_customers`=, `search_customers`, `list_customers_with_active_identity`, `attach_customer_identity`, `find_customer_by_identity`, `archive_customer`= |
| support_cases | 8 | 93 | `_operator`=, `create_support_case`, `list_tenant_support_cases`, `list_platform_support_queue`, `claim_platform_support_case`, `release_platform_support_case`, `resolve_platform_support_case`, `issue_support_session_for_case` |
| event_customer_projection | 2 | 91 | `resolve_event_automation_actor`, `attach_event_registration_to_customer` |
| email_connections | 2 | 87 | `provision_email_smtp_connection`, `verify_and_activate_email_smtp_connection` |
| visual_scene_plan_receipts | 5 | 79 | `visual_scene_plan_key`, `claim_visual_scene_plan`, `get_visual_scene_plan`, `complete_visual_scene_plan`, `mark_visual_scene_plan_ambiguous` |
| acquisition_destination | 3 | 77 | `build_acquisition_destination`, `prepare_nearest_acquisition_destination`, `resolve_acquisition_destination` |
| owner_onboarding | 5 | 73 | `get_owner_onboarding_session`=, `begin_business_name_onboarding`=, `cancel_owner_onboarding`=, `create_business_from_onboarding`=, `complete_activity_onboarding`= |
| sales_agent | 4 | 73 | `create_or_refresh_sales_lead`, `get_sales_lead`, `build_next_sales_plan_in_transaction`, `build_next_sales_plan` |
| ad_provider_session | 5 | 69 | `yandex_provider`=, `ad_vault`=, `load_bundle`=, `refresh_bundle`=, `with_access_token`= |
| platform_directory | 5 | 68 | `_operator`=, `_clock`=, `_sha256_json`=, `_result_fingerprint`=, `search_platform_directory`= |
| revenue_attribution | 3 | 65 | `attribute_monetary_outcome`, `get_business_unit_economics`, `get_business_revenue_journey` |
| sales_ai_drafts | 5 | 62 | `sales_ai_runtime_available`, `sales_ai_runtime_provider_label`, `sales_ai_runtime_consent_target`, `sales_ai_enabled_for_business`, `draft_sales_reply` |
| tenancy | 9 | 60 | `create_business`=, `resolve_tenant_context`, `list_accessible_businesses`, `set_owner_control_workspace`=, `get_owner_control_workspace`=, `archive_business`, `rename_business`=, `grant_business_member`, `revoke_business_member` |
| visual_aesthetic_director | 3 | 60 | `_truthy`=, `_json_object`, `direct_visual_aesthetics` |
| event_reminder_channels | 1 | 57 | `issue_event_reminder_channel_links_in_transaction` |
| ad_publication_customization | 3 | 55 | `_normalize_title`=, `_normalize_text`=, `update_ad_publication_copy` |
| creative_growth_optimization | 2 | 52 | `get_creative_growth_recommendation`=, `apply_creative_growth_recommendation`= |
| event_announcements | 1 | 51 | `draft_event_announcement` |
| sales_workspace | 7 | 48 | `assign_sales_workspace_to_actor`, `unassign_sales_workspace`, `clear_sales_workspace_next_action`, `claim_sales_workspace_handoff`, `schedule_sales_workspace_followup`, `cancel_sales_workspace_followup`, `suppress_sales_workspace_followup` |
| cockpit_events | 2 | 42 | `resolve_event_live_snapshot`, `resolve_cockpit_event_live` |
| partner_attribution | 2 | 38 | `_record_partner_referral_event`, `record_partner_referral_result` |
| attribution | 2 | 34 | `get_customer_acquisition_trace`, `get_booking_acquisition_trace` |
| business_profile | 5 | 34 | `suggest_business_profile_details`, `save_business_profile_details`, `get_business_profile_details`, `confirm_business_profile_details`, `profile_review_text`= |
| sales_followups | 3 | 34 | `cancel_sales_followup`, `suppress_sales_followup_channel`, `run_sales_followup_maintenance_batch` |
| sales_handoff | 2 | 33 | `claim_sales_handoff`, `evaluate_and_open_sales_handoff` |
| cockpit_calendar_management | 2 | 31 | `resolve_cockpit_calendar_management`, `replace_cockpit_calendar_slot` |
| cockpit_home | 2 | 30 | `_business_window`=, `_metric`= |
| customer_role_guard | 2 | 30 | `active_member_business_ids`, `assert_external_customer` |
| native_event_wizard | 2 | 30 | `_topics_choice_message`, `_event_topics` |
| outcomes | 1 | 28 | `list_business_outcomes` |
| partner_runtime | 2 | 27 | `start_connected_partner_campaign`, `rerun_connected_partner_campaign` |
| yandex_growth_analytics | 2 | 24 | `_provider`=, `_vault`= |
| activity | 3 | 21 | `complete_business_profile`, `get_business_offering_process`, `run_offering_process_retention_batch` |
| ad_oauth_sessions | 1 | 20 | `cancel_yandex_direct_oauth`= |
| cockpit_sales_management | 2 | 20 | `assign_cockpit_sales_lead`, `unassign_cockpit_sales_lead` |
| native_messenger_setup | 3 | 18 | `issue_native_messenger_setup`, `inspect_native_messenger_setup`, `consume_native_messenger_setup` |
| sales_operations | 3 | 18 | `assign_sales_lead`, `unassign_sales_lead`, `clear_sales_next_action` |
| cockpit_services | 2 | 16 | `_offering_capabilities`, `archive_cockpit_service` |
| sales_ui | 2 | 13 | `count_sales_handoff_work`, `list_sales_handoff_work` |
| ad_connections | 1 | 12 | `_settle_failed_oauth_completion`= |
| sales_ai_settings | 2 | 12 | `_utc_now`=, `_cancel_nonterminal_jobs` |
| control_callbacks | 2 | 5 | `uuid_token`=, `token_uuid`= |
| visual_style_preferences | 1 | 3 | `clear_visual_style_preference` |
