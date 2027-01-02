from pathlib import Path

ROOT = Path(__file__).resolve().parents[3] / "frontend" / "src"


def _read(name: str) -> str:
    source = (ROOT / name).read_text(encoding="utf-8")
    return (source.replace('" + PUBLIC_BRAND + "', "BusinessAIOS")
            .replace("${PUBLIC_BRAND}", "BusinessAIOS").replace("{PUBLIC_BRAND}", "BusinessAIOS"))


def test_frontend_is_self_service_product_workspace_not_staging_console() -> None:
    app = _read("App.jsx")
    assert all(token not in app for token in ("BusinessAIOS Control UI", "Staging UI"))
    assert all(token in app for token in ("Подключите бизнес", "Где уже живут данные бизнеса?", "Первый полезный результат", "Советник", "Помощник", "Автопилот"))


def test_public_frontend_uses_truth_marketplace_and_protected_provider_workspace() -> None:
    app = _read("App.jsx")
    assert all(token in app for token in ("/public-site/integrations", "/public-site/cta/start", "/business-workspace/providers", "/actions/execute", "/business-workspace/customers", "/business-workspace/acquisition-plan", "не сохраняются в браузере"))
    assert all(token not in app for token in ("/web/provider-tokens", "/control-plane/provider-admin/activate", "providerSecrets"))


def test_frontend_styles_cover_onboarding_integrations_autonomy_workspace_and_first_value() -> None:
    styles = _read("styles.css")
    assert all(selector in styles for selector in (".onboarding-shell", ".stepper", ".integration-grid", ".autonomy-grid", ".workspace-grid", ".progress-card", ".first-value-panel", ".connection-steps", ".operations-panel", ".approval-card"))


def test_owner_workspace_uses_plain_business_language_for_first_value() -> None:
    app = _read("App.jsx")
    planner = _read("AcquisitionPlanner.jsx")
    visible_copy = app + "\n" + planner
    assert all(token in visible_copy for token in ("Безопасный режим · чтение данных", "Получить первые данные", "Реальные данные ещё не читались", "Уточнить расчёт вручную"))
    assert all(token.lower() not in visible_copy.lower() for token in ("OWNER-сесс", "tenant-bound", "provider runtime", "sync evidence", "read-only sync", "Статус truth", "Write-действия"))


def test_owner_workspace_puts_verified_first_value_before_setup_and_keeps_one_clear_path() -> None:
    app = _read("App.jsx")
    styles = _read("styles.css")
    first_value = 'className="panel first-value-panel"'
    setup = 'className="workspace-grid"'
    assert first_value in app and setup in app
    assert app.index(first_value) < app.index(setup)
    assert all(token in app for token in ("Сначала факты — потом рекомендации", "1. Источник выбран", "2. Доступ", "3. Первые данные", "Подключить для чтения", "Получить первые данные"))
    assert "Аккаунт или ID" not in app
    assert all(selector in styles for selector in (".first-value-panel", ".result-badge.verified", ".compact-check-list", ".connection-flow", ".workspace-actions"))


def test_owner_workspace_resumes_server_session_without_persisting_owner_key_in_web_storage() -> None:
    app = _read("App.jsx")
    planner = _read("AcquisitionPlanner.jsx")
    visible_copy = app + "\n" + planner
    assert app.count('credentials: "include"') >= 2
    assert "localStorage.setItem" not in app
    assert "sessionStorage.setItem" not in app
    assert "indexedDB.open" not in app
    assert "Повторить защищённый вход" in app
    assert "Обычная перезагрузка сама по себе сессию не завершает" in app
    assert "вход в кабинет завершился после перезагрузки страницы" not in visible_copy.lower()
    assert "onRetryAccess={restoreWorkspaceAccess}" in app
    assert 'aria-label="Выбор бизнеса"' in app
    assert 'aria-label={`Открыть бизнес ${item.name || "Бизнес"}`}' in app


def test_saved_workspace_network_failure_has_explicit_retry_path() -> None:
    app = _read("App.jsx")
    assert "const openSavedWorkspace = useCallback(async (intakeId) =>" in app
    assert "const savedIntakeId = initialIntakeId();" in app
    assert "const retrySavedWorkspace = async () =>" in app
    assert "Повторить открытие кабинета" in app
    assert "Не удалось открыть сохранённый кабинет бизнеса. Проверьте соединение и повторите попытку." in app


def test_owner_workspace_exposes_simple_first_value_acquisition_planner_without_losing_full_model() -> None:
    app = _read("App.jsx")
    planner = _read("AcquisitionPlanner.jsx")
    model = _read("acquisitionPlannerModel.js")
    styles = _read("AcquisitionPlanner.css")
    assert 'AcquisitionPlanner enabled={Boolean(apiKey)}' in app
    assert all(token in planner for token in ("Быстрый расчёт", "Сколько клиентов можно получить с вашим бюджетом?", "Уточнить расчёт вручную", "Рассчитать", "не подтверждённые показатели бизнеса", "Стоимость клиента", "Ценность / стоимость", "Окупаемость"))
    assert planner.count("setResult(null);") >= 2
    assert all(token in planner for token in ("const validationFields = showAdvanced ? ACQUISITION_FIELDS : ACQUISITION_PRIMARY_FIELDS", "const valid = isAcquisitionFormValid(form, validationFields)", "disabled={!enabled || busy || !valid || eventBlocked}", "if (eventBlocked) return;", "if (!valid)", "...ACQUISITION_DEFAULTS", "daily_budget: Number(form.target_days) > 0 ? Number(form.total_budget) / Number(form.target_days) : 0"))
    assert 'export const ACQUISITION_PRIMARY_FIELDS' in model and 'export const ACQUISITION_ADVANCED_FIELDS' in model
    assert '["conversion_percent", "Конверсия лид → клиент, %", "Ваше текущее или ожидаемое значение", 0.01, 100, 0.01]' in model
    assert all(token in model for token in ("target_customers", "total_budget", "daily_budget", "target_days", "cost_per_entry", "gross_margin_ltv", "expected_monthly_margin_per_customer", "conversion_rate: Number(form.conversion_percent) / 100", "isAcquisitionFormValid", "String(raw).trim() === \"\"", "Number.isFinite(value)", "Math.abs(steps - Math.round(steps)) < 1e-8", "fields = ACQUISITION_FIELDS"))
    assert all(token in styles for token in (".planner-shell", ".planner-form", ".planner-metrics", ".planner-advanced-block", "@media (max-width: 560px)"))
    assert "До первого чтения здесь нет финансовых обещаний" in app
    assert "Данные подтверждены реальным чтением. Подключение уже сохранено." not in app
    assert "BusinessAIOS подтвердил чтение реальных данных" in app


def test_new_business_restart_clears_previous_onboarding_identity() -> None:
    app = _read("App.jsx")
    assert 'const INITIAL_FORM = {' in app
    assert 'const [form, setForm] = useState(() => ({ ...INITIAL_FORM }))' in app
    restart = app.split('const restart = () => {', 1)[1].split('if (result)', 1)[0]
    assert 'setStep(0)' in restart
    assert 'setSelectedProviders([])' in restart
    assert 'setForm({ ...INITIAL_FORM })' in restart
    assert 'setError("")' in restart


def test_mobile_workspace_keeps_safe_state_and_multiline_fields_styled() -> None:
    app = _read("App.jsx")
    styles = _read("styles.css")
    assert 'safe-chip-full' in app and 'safe-chip-short' in app
    assert 'Безопасный режим · чтение данных' in app and 'Режим чтения' in app and 'Только чтение' in app
    assert '.safe-chip-short { display: none; }' in styles
    assert '.safe-chip-full { display: none; }' in styles
    assert '.safe-chip-short { display: inline; }' in styles
    assert '@media (max-width: 420px)' in styles and '.brand-name { display: none; }' in styles
    assert 'button, input, select, textarea { font: inherit; }' in styles
    assert 'input, select, textarea {' in styles
    assert 'textarea { min-height: 112px;' in styles
    assert 'input:focus, select:focus, textarea:focus' in styles


def test_onboarding_validates_identity_and_recovers_integration_catalog_without_technical_jargon() -> None:
    app = _read("App.jsx")
    planner = _read("AcquisitionPlanner.jsx")
    styles = _read("styles.css")
    assert "function isValidEmail(value)" in app
    assert "if (step === 0) return Boolean(form.business_name.trim() && emailValid)" in app
    assert 'aria-invalid={Boolean(form.email.trim()) && !emailValid}' in app
    assert "Введите email в формате name@company.ru" in app
    assert "const [marketError, setMarketError] = useState" in app
    assert "const loadMarketplace = useCallback(async () =>" in app
    assert "void loadMarketplace()" in app
    assert "Повторить загрузку" in app and 'role="alert"' in app
    assert "Не удалось загрузить список интеграций. Проверьте соединение и повторите попытку." in app
    assert "Не удалось открыть защищённый список подключений. Проверьте соединение и повторите попытку." in app
    visible_copy = app + "\n" + planner
    assert "Проверьте API" not in visible_copy
    assert "ошибка API" not in visible_copy
    assert ".recovery-box" in styles and ".field-error" in styles


def test_workspace_accessibility_exposes_state_errors_focus_and_motion_preferences() -> None:
    app = _read("App.jsx")
    planner = _read("AcquisitionPlanner.jsx")
    styles = _read("styles.css")
    assert 'aria-current={index === step ? "step" : undefined}' in app
    assert 'aria-pressed={form.goal === goal.value}' in app
    assert 'aria-pressed={selected}' in app
    assert 'aria-pressed={form.autonomy_mode === mode.value}' in app
    assert 'aria-current={activeProvider?.provider_key === item.provider_key ? "true" : undefined}' in app
    assert 'role="progressbar"' in app and 'aria-valuenow={verifiedPercent}' in app
    assert 'aria-live="polite"' in app
    assert 'aria-describedby={form.email.trim() && !emailValid ? "owner-email-error" : undefined}' in app
    assert 'id="owner-email-error"' in app
    assert app.count('role="alert"') >= 4
    assert 'className="planner-error" role="alert"' in planner
    assert 'button:focus-visible, a:focus-visible, summary:focus-visible' in styles
    assert '@media (prefers-reduced-motion: reduce)' in styles


def test_onboarding_prioritizes_selectable_integrations_without_hiding_roadmap() -> None:
    app = _read("App.jsx")
    styles = _read("styles.css")
    assert "const availableMarketplace = useMemo(() => marketplace.filter((item) => item.selectable), [marketplace]);" in app
    assert "const roadmapMarketplace = useMemo(() => marketplace.filter((item) => !item.selectable), [marketplace]);" in app
    assert "marketplace.map((item)" not in app
    assert "availableMarketplace.map((item) => <IntegrationCard" in app
    assert "roadmapMarketplace.map((item) => <IntegrationCard" in app
    assert all(token in app for token in ("Можно подключить сейчас", "Что ещё готовится", "Статус каждой берём напрямую из BusinessAIOS."))
    assert 'details className="roadmap-integrations"' in app
    assert "disabled={!item.selectable}" in app and "item.availability_label" in app
    assert "const [roadmapMarketplace" not in app and "setRoadmapMarketplace" not in app
    assert all(selector in styles for selector in (".integration-section-head", ".roadmap-integrations", ".roadmap-grid"))


def test_provider_setup_ui_distinguishes_public_config_from_secrets_and_explains_native_messaging_paths() -> None:
    app = _read("App.jsx")
    styles = _read("styles.css")
    assert all(token in app for token in (
        "PROVIDER_CONNECTION_GUIDANCE", "vk_messaging", "max_messaging", "slack_messaging", "discord_messaging", "instagram_messaging", "messenger_messaging", "line_messaging", "viber_messaging",
        "credentialInputType", "secret_kind", 'type={credentialInputType(field)}', "Webhook URL", "Application Public Key",
        "Slack Signing Secret", "Bridge Webhook Secret", "Instagram Access Token", "Page Access Token", "LINE Official Account", "Viber Bot", "Что реально доступно", "Gateway-подключение и отправка сообщений",
    ))
    assert 'new Set(["config", "url", "username", "oauth_client"])' in app
    assert 'input type="password" autoComplete="off"' not in app
    assert all(selector in styles for selector in (".provider-truth-card", ".field-label-row", ".readonly-value"))


def test_owner_account_can_list_add_and_switch_multiple_businesses_without_browser_key_storage() -> None:
    app = _read("App.jsx")
    styles = _read("styles.css")
    assert "/public-site/owner/businesses" in app
    assert "owner_businesses" in app
    assert "Мои бизнесы" in app
    assert "Добавить бизнес" in app
    assert "business-switcher" in app
    assert "onSwitchBusiness={switchBusiness}" in app
    assert "setCreatingNewBusiness(true)" in app
    assert "localStorage" not in app and "sessionStorage" not in app
    assert all(selector in styles for selector in (".business-switcher", ".account-businesses", ".business-choice-grid", ".business-choice-card"))


def test_owner_workspace_surfaces_canonical_capabilities_and_does_not_permanently_hide_unselected_providers() -> None:
    app = _read("App.jsx")
    styles = _read("styles.css")
    assert 'setCapabilities(Array.isArray(payload.capabilities) ? payload.capabilities : [])' in app
    assert 'row.connected || row.customer_selectable || selectedKeys.has(row.provider_key)' in app
    assert 'selectedKeys.size === 0 || selectedKeys.has(row.provider_key)' not in app
    assert all(token in app for token in ("Что BusinessAIOS уже умеет для вашего бизнеса", "Можно подключить", "Открыть подключение", "Остальные возможности проекта", "не показывает кнопку действия, пока для неё нет честного пользовательского пути"))
    assert 'openCapabilityProvider' in app and 'id="connections-panel"' in app
    assert 'if (!item?.connectable) return { label: "Готовится", className: "roadmap", provider: null };' in app
    assert 'item.connectable && (item.userState.provider?.connected || item.userState.provider?.customer_selectable)' in app
    # All connected providers still load history, independent of selection;
    # only a still-current authenticated bootstrap may publish those results.
    bootstrap = app.split("refreshCatalog(active)", 1)[1].split("const providers = catalog", 1)[0]
    assert 'rows.filter((row) => row.connected).map((row) => loadHistory(row.provider_key, active))' in bootstrap
    assert 'if (!active()) return;' in bootstrap
    assert 'await settleOwnerBootstrapReads([' in bootstrap
    assert bootstrap.index('if (!active()) return;') < bootstrap.index('loadHistory(row.provider_key, active)')
    assert 'refreshOperations("", active), refreshCustomers(), refreshSalesSources("", active), refreshCommunications(active)' in bootstrap
    history = app.split('const loadHistory = async (providerKey, active = null) =>', 1)[1].split('useEffect(() =>', 1)[0]
    assert 'beginOwnerRead(`history:${providerKey}`, active || undefined)' in history
    assert 'getJson(`${workspaceUrl}?provider_key=${encodeURIComponent(providerKey)}`, authHeaders)' in history
    assert 'if (!current()) { if (active) return []; throw Error("owner_read_superseded"); }' in history
    assert history.index('verifyOwnerRead(payload)') < history.index('setHistoryByProvider(')
    assert 'if (active()) setWorkspaceLoading(false);' in bootstrap
    assert 'return () => { cancelled = true; };' in bootstrap
    assert 'selectedKeys.has(row.provider_key) && row.connected' not in app
    assert all(selector in styles for selector in (".capabilities-panel", ".capability-summary", ".capability-grid", ".capability-card", ".capability-roadmap"))
    assert '.capabilities-panel .panel-title-row { flex-direction: column; }' in styles
    # The common panel rule now protects every owner panel, not just capabilities.
    assert '.panel-title-row { display: flex; flex-wrap: wrap;' in styles
    assert '.panel-title-row > * { min-width: 0; max-width: 100%; overflow-wrap: anywhere; }' in styles
    badge = styles.split('.privacy-badge {', 1)[1].split('}', 1)[0]
    assert all(rule in badge for rule in ('min-width: 0;', 'max-width: 100%;', 'white-space: normal;', 'overflow-wrap: anywhere;'))


def test_owner_operational_cockpit_never_writes_directly_from_browser() -> None:
    app = _read("App.jsx")
    assert "/actions/execute" in app
    assert "/control-plane/approvals/open" in app
    assert "/control-plane/provider-runtime/approval-resume" in app
    assert "/control-plane/provider-admin/rotate" not in app
    assert "/business-workspace/customers" in app
    assert "Подготовить к отправке" in app
    assert "Подтвердить и выполнить" in app
    assert "Нажатие этой кнопки само по себе ничего внешнему получателю не отправляет." in app
    assert "direct_provider_write" not in app
    assert "action_type: \"send_message@v1\"" in app
    assert '"X-Idempotency-Key": crypto.randomUUID()' in app
    assert "providerRecipientContext" in app and "messagingChannelForProvider" in app and "recipientFieldCopy" in app
    assert 'row.approval_required === true' in app and '"approval_not_required"' in app
    assert all(token in app for token in ("Email получателя", "ID канала", "ID получателя или диалога", "ID чата", "ID получателя"))
    assert all(token in app for token in ("Центр действий", "Ждут решения", "Готовые каналы", "Вашего решения ждут", "После подтверждения BusinessAIOS возобновит именно сохранённое действие.", "Технические детали последнего действия"))
    assert "Это только создаёт действие для проверки. Нажатие этой кнопки само по себе ничего внешнему получателю не отправляет." in app
    styles = _read("styles.css")
    assert all(selector in styles for selector in (".action-summary", ".action-attention", ".action-column-heading", ".approval-card-head"))
    assert 'revealSection("business-operations-title")' in app
    assert 'setOperationRecipient(""); setOperationSubject("");' in app
    assert 'setOperationRecipient(String(identity.external_subject || ""));' in app and 'setOperationSubject("");' in app
    assert "Подтверждение сохранено, но внешнее выполнение не подтверждено." in app
    assert "Ответ на решение потерян, и фактический статус approval не удалось перечитать." in app
    assert "именно ваш голос пока не найден" in app
    assert "approvalDecisionMatchesCorrelation" in app and "owner-correlation" in app
    assert "Approval уже завершён со статусом" in app
    assert 'try { await refreshOperations(); }' in app
    assert 'markOperationStale(' in app and 'clearOperationStale()' in app
    assert "preparedApproval" in app and 'outcome.result?.status' in app
    assert "approvalMatchesPreparedMessage(row" in app
    assert all(token in app for token in ('payload.channel', 'payload.messages', 'nestedText', 'BusinessAIOS notification'))
    assert "preview.providerKey === expected.providerKey" in app
    assert "preview.recipient === expected.recipient" in app and "preview.text === expected.text" in app and "subjectMatches" in app
    assert "Действие не подготовлено. Текст оставлен в форме" in app
    assert "operationQueueStale" in app and 'const refreshActionQueue = async () =>' in app
    assert 'error.httpStatus = Number(resp.status || 0)' in app and 'error.serverResponded = true' in app
    assert 'definitiveClientRejection' in app and 'status >= 400 && status < 500 && status !== 408' in app
    assert "Запрос отклонён сервером (HTTP ${status}). Черновик сохранён и остаётся редактируемым" in app
    assert '"X-Idempotency-Key": operationDraftKey' in app and '"X-Action-ID": operationDraftKey' in app
    assert 'useState(() => crypto.randomUUID())' in app
    assert 'approvalMatchesDraftIdentity(row, data.tenant_id, operationDraftKey)' in app
    assert '`api-command:${tenant}:${action}`' in app
    assert "Действие уже найдено в очереди подтверждений. Повторная подготовка не нужна." in app
    assert "Неопределённый запрос остаётся заблокированным" in app
    assert 'resultReason === "idempotency_in_progress"' in app
    assert "Этот же запрос ещё обрабатывается. Idempotency key сохранён" in app
    assert "Неразрешённый запрос сохраняет прежний idempotency key" in app
    assert 'allowStaleRetry' in app and 'sameDraftRetry' in app and 'Повторить тот же запрос' in app
    assert 'operationRecovery?.kind === "draft"' in app and 'prepareMessage({ allowStaleRetry: true })' in app
    assert "Решение отклонено сервером (HTTP ${status}). Approval не менялся" in app
    assert 'catch (error)' in app and 'definitiveClientRejection' in app
    assert 'disabled={operationQueueStale || Boolean(pendingProgramLesson)} value={activeOperationProvider?.provider_key || ""}' in app
    assert 'disabled={operationQueueStale || Boolean(pendingProgramLesson)} value={operationRecipient}' in app
    assert 'disabled={operationQueueStale || Boolean(pendingProgramLesson)} value={operationSubject}' in app
    assert 'disabled={operationQueueStale || Boolean(pendingProgramLesson)} value={operationText}' in app
    # Protected lesson text is a channel-bound draft, not an ordinary free-form message.
    assert 'if (pendingProgramLesson && !lessonBinding)' in app
    assert 'pendingProgramLesson?.actionId === operationDraftKey' in app
    assert 'pendingProgramLesson?.providerKey === providerKey' in app
    assert 'pendingProgramLesson?.recipient === recipient' in app
    assert 'pendingProgramLesson?.text === messageText' in app
    assert '_program_lesson: lessonBinding' in app
    assert 'Отменить черновик урока' in app and 'setPendingProgramLesson(null)' in app
    refresh_block = app.split('const refreshActionQueue = async () =>', 1)[1].split('const prepareMessage = async ({ allowStaleRetry = false } = {}) =>', 1)[0]
    assert refresh_block.count('setOperationDraftKey(crypto.randomUUID())') == 1
    assert 'if (alreadyPrepared)' in refresh_block and 'else {' in refresh_block
    assert 'matches.length === 1' in refresh_block and 'approvalMatchesProtectedLesson(matches[0], pendingProgramLesson)' in refresh_block
    assert '[pendingProgramLesson.key]: matches[0].approval_id' in refresh_block and 'setPendingProgramLesson(null)' in refresh_block
    assert 'approval_completion_context?.program_lesson' in app
    assert 'bound.enrollment_id === pending.binding.enrollment_id' in app
    assert 'bound.program_id === pending.binding.program_id' in app
    assert 'bound.lesson_position === pending.binding.lesson_position' in app
    assert 'bound.channel === pending.binding.channel && bound.recipient === pending.recipient' in app
    assert 'matchedApprovals.length === 1 && approvalMatchesProtectedLesson' in app

    refresh_operations_block = app.split('const refreshOperations = async (approvalId = "", active = null) =>', 1)[1].split('const refreshCustomers = async () =>', 1)[0]
    assert 'beginOwnerRead("operations", active || undefined)' in refresh_operations_block
    assert 'await getJson(`${approvalsUrl}${approvalId ? `&approval_id=${encodeURIComponent(approvalId)}` : ""}`, authHeaders)' in refresh_operations_block
    assert 'if (!current()) { if (active) return null; throw Error("owner_read_superseded"); }' in refresh_operations_block
    assert refresh_operations_block.index('if (!current())') < refresh_operations_block.index('verifyOwnerRead(payload, false)') < refresh_operations_block.index('setOperations(next)')
    assert 'initialOwnerRead' not in refresh_operations_block
    assert 'await refreshOperations(recovery.kind === "draft" ? "" : recovery.approvalId)' in refresh_block
    assert 'setOperationQueueStale(false)' not in refresh_operations_block
    assert 'clearOperationStale()' in refresh_block and 'markOperationStale(' in refresh_block
    assert 'recovery.kind === "decision"' in refresh_block and 'recovery.kind === "resume"' in refresh_block
    assert "Неопределённый запрос остаётся заблокированным" in app
    assert 'disabled={Boolean(operationBusy) || operationQueueStale} onClick={() => decideApproval' in app
    assert "Запрос обработан, но очередь подтверждений не обновилась." in app
    assert "Повторная подготовка заблокирована, чтобы не создать дубликат." in app
    assert "Обновить очередь" in app and 'disabled={Boolean(operationBusy) || operationQueueStale}' in app
    assert 'serverResumeCandidates' in app and 'payload.resume_candidates' in app
    assert 'String(row?.business_id || "") === String(data.business_id || "")' in app
    assert 'resumeCandidateQueueJobId' in app and 'resumeCandidateCompleted' in app
    assert 'providerHistoryDisposition' in app and 'resumeCandidateHistoryDisposition' in app
    assert 'candidate?.completion_disposition' in app and 'serverDisposition' in app
    assert 'terminal_non_delivery' in app and 'parsed.resource_id' in app
    assert 'row?.transport_response?.smtp?.delivered === true' in app
    assert 'terminalResumeCandidates' in app and 'Выполнение завершилось без доставки' in app and 'Окончательный отказ' in app
    assert 'refreshOperations(recovery.kind === \"draft\" ? \"\" : recovery.approvalId)' in app
    assert 'const record = snapshot.lookup' in app and 'Targeted lookup видит approval' in app
    assert '?business_id=${encodeURIComponent(data.business_id)}' in app and '&approval_id=${encodeURIComponent(approvalId)}' in app and 'lookup: payload.lookup' in app
    assert 'queue_job_id' in app and 'subject_fingerprint' in app
    assert 'const resumeApprovedOperation = async (approvalId) =>' in app
    assert 'Проверить / продолжить выполнение' in app
    assert 'Подтверждено — выполнение нужно проверить' in app
    assert 'тот же серверный dedupe-контур' in app


def test_owner_workspace_sales_center_uses_confirmed_hubspot_history_without_fake_pipeline_metrics() -> None:
    app = _read("App.jsx")
    styles = _read("styles.css")
    assert all(token in app for token in (
        'id="business-sales-title"', "Центр продаж", "Продажи", "hubspotContactEvidence", "hubspotDealEvidence",
        'latestSuccessfulOperationEvidence(hubspotHistory, "contact_sync")', 'latestSuccessfulOperationEvidence(hubspotHistory, "deal_sync")',
        'provider_key: "hubspot", action: "read", mode: "live"', 'if (!isSuccessfulLiveEvidence(result)) throw new Error', 'key={`${result.business_id}:${result.owner_session?.expires_at || result.intake_id || ""}`}', "Получить данные по продажам", "Обновить данные продаж",
        "Есть следующая страница — это не общий итог.", "Нули вместо неизвестных значений не подставляются.",
        "BusinessAIOS ещё не доказал единые правила сопоставления стадий HubSpot", "Открыть клиентов",
    ))
    assert all(token not in app for token in ("open_deals=0", "won_deals_last_30d=0", "stalled_deals=0"))
    assert all(selector in styles for selector in (".sales-panel", ".sales-metrics", ".sales-truth-grid", ".sales-activity-row", ".sales-actions"))


def test_owner_bootstrap_coalesces_only_same_scope_pending_initial_gets_and_keeps_explicit_readback_fresh() -> None:
    app = _read("App.jsx")
    helper = _read("initialOwnerReads.js")
    commercial = _read("CommercialSalesWorkspace.jsx")
    programs = _read("ProgramPublicationWorkspace.jsx")
    services = _read("ServiceOperationsWorkspace.jsx")
    control = _read("OwnerControlWorkspace.jsx")
    intelligence = _read("BusinessIntelligencePanel.jsx")
    assert 'createInitialOwnerRead(getJson, apiKey), [apiKey, baseApi, data.tenant_id, data.business_id]' in app
    assert 'createOwnerReadGeneration(() => customerScopeRef.current === customerScope), [customerScope]' in app
    assert 'customerScopeRef.current = null' in app
    assert 'if (!ownerKey || !headers || Object.keys(headers).length !== 1 || headers["X-API-Key"] !== ownerKey)' in helper
    assert 'if (pending.has(url)) return pending.get(url);' in helper
    assert 'if (pending.get(url) === request) pending.delete(url);' in helper
    assert 'request.then(forget, forget);' in helper
    assert 'Promise.allSettled(reads)' in helper and 'if (failure) throw failure.reason;' in helper
    assert 'scopeCurrent() && stillActive() && generations.get(resource) === generation' in helper
    assert 'Object.hasOwn(payload, key) ? payload[key] === expected : !requireDeclared' in helper
    assert 'matches("tenant_id", tenantId) && matches("business_id", businessId)' in helper
    assert 'postJson' not in helper and 'localStorage' not in helper and 'sessionStorage' not in helper
    # The affirmative bootstrap flag is supplied only by the initial effect;
    # mutations and user refreshes continue to call the normal reader.
    mutation = app.split('const runWorkspaceAction = async', 1)[1].split('const activateProvider = async', 1)[0]
    assert mutation.index('await postJson(workspaceUrl') < mutation.index('await refreshCatalog();') < mutation.index('await refreshOperations().catch(() => null);')
    assert 'await loadHistory(providerKey);' in mutation and 'refreshCatalog(active)' not in mutation
    assert 'async (signal, initial = false) =>' in commercial
    assert 'if (apiKey) void refresh(controller.signal, true);' in commercial
    assert commercial.count('await refresh();') >= 2 and 'onClick={() => void refresh()}' in commercial
    assert 'void readCatalog("programs", initialGetJson, () => active);' in programs
    assert 'void readCatalog("drafts", getJson, () => active);' in programs
    assert 'await Promise.all([readCatalog("programs", getJson), readCatalog("drafts", getJson)])' in programs
    assert 'catalogMounted.current && !catalogDenied.current && stillActive() && generation === catalogGeneration.current[kind]' in programs
    assert 'const target = kind === "programs" ? url : draftUrl;' in programs
    assert 'const result = await read(target, headers);' in programs
    assert 'if (!current()) return;' in programs
    assert 'row.tenant_id !== tenantId' in programs and 'row.business_id !== businessId' in programs
    assert 'if ([401, 403].includes(reason?.httpStatus))' in programs
    assert 'catalogDenied.current = true;' in programs
    assert '++catalogGeneration.current.programs;' in programs and '++catalogGeneration.current.drafts;' in programs
    assert 'const initial = revision === 0 && offerPage === 0 && slotPage === 0;' in services
    assert '(initial ? initialGetJson : getJson)(pageUrl(offerPage,slotPage),headers)' in services
    refresh_first = services.split('const refreshFirst=', 1)[1].split('useEffect', 1)[0]
    change_page = services.split('const changePage=', 1)[1].split('const pagination=', 1)[0]
    assert 'setRevision(n=>n+1)' in refresh_first and 'setRevision(n=>n+1)' in change_page
    assert 'await getJson(pageUrl(0,0,receipt.id),headers)' in services
    execute = services.split('const execute=async(pending)=>', 1)[1].split('const submit=async', 1)[0]
    assert 'let receipt=pending.receipt;' in execute and 'if(!receipt){' in execute
    assert execute.index('setAttempt({...pending,receipt})') < execute.index('await getJson(pageUrl(0,0,receipt.id),headers)')
    assert 'fresh.action?.actor_id!==pending.actor' in execute and 'sameSlot(receipt,fresh.slot_readback)' in execute
    assert '(initial === true ? initialGetJson : getJson)(url, headers)' in control
    assert 'reload(true);' in control and 'await reload();' in control
    assert '(initial === true ? initialOwnerRead : getJson)(analyticsUrl, authHeaders)' in app
    assert 'void refresh(true);' in intelligence and 'onLoad(initial === true)' in intelligence
    assert 'onClick={refresh}' in intelligence


def test_market_replay_uses_the_canonical_read_selection_gesture_without_submitting_at_pointerdown() -> None:
    app = _read("App.jsx")
    panel = _read("BusinessIntelligencePanel.jsx")
    assert 'readSelection: { begin: beginReadSelection, move: trackReadSelection, cancel: cancelReadSelection, finish: finishReadSelection }' in app
    begin = app.split('const beginReadSelection = (event) =>', 1)[1].split('const trackReadSelection', 1)[0]
    assert 'event.pointerType !== "mouse" || event.button !== 0' in begin
    assert 'row.setPointerCapture(event.pointerId)' in begin
    assert 'submit' not in begin and 'postJson' not in begin and 'select()' not in begin
    track = app.split('const trackReadSelection = (event) =>', 1)[1].split('const cancelReadSelection', 1)[0]
    assert 'gesture.cancelled = true' in track and 'releasePointerCapture(event.pointerId)' in track
    finish = app.split('const finishReadSelection = (event, select) =>', 1)[1].split('const loadBusinessIntelligence', 1)[0]
    assert 'event.detail !== 0 && gesture' in finish and 'return false;' in finish
    assert 'select?.();' in finish and 'return true;' in finish
    market = panel.split('export function PublicMarketObservationPanel', 1)[1].split('export function BusinessIntelligencePanel', 1)[0]
    assert '<form className="public-market-form" onSubmit={submit}>' in market
    assert 'type="submit" disabled={!enabled || !confirmed || busy || candidateBusy' in market
    assert 'onPointerDown={readSelection?.begin} onPointerMove={readSelection?.move} onPointerCancel={readSelection?.cancel}' in market
    assert 'onClick={event => { if (readSelection && !readSelection.finish(event)) event.preventDefault(); }}' in market
