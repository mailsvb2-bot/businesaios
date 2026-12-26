from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from application.business_autonomy.provider_admin_contract import ProviderDefinition
from application.business_autonomy.provider_runtime_contract import ProviderWebhookIngressResult
from contracts.messaging_event_identity import MessageDirection, MessageIdentity
from runtime.business_autonomy.provider_incident_registry import FileProviderIncidentRegistry
from runtime.business_autonomy.provider_payload_normalizers import max_native_buttons_enabled
from runtime.business_autonomy.provider_runtime_audit import ProviderRuntimeAuditRecorder
from runtime.business_autonomy.provider_runtime_export_bridge import ProviderRuntimeExportBridge
from runtime.business_autonomy.provider_runtime_observability import ProviderRuntimeObservability
from runtime.business_autonomy.provider_webhook_inbound_handoff import build_provider_webhook_inbound_handoff
from runtime.business_autonomy.provider_webhook_inbound_processor import ProviderWebhookInboundProcessor
from runtime.business_autonomy.provider_webhook_inbound_result_summary import summarize_provider_webhook_inbound_result
from runtime.business_autonomy.provider_webhook_replay_guard import ProviderWebhookReplayGuard
from runtime.business_autonomy.provider_webhook_route_registry import META_BATCH_PROVIDERS, ProviderWebhookRouteRegistry
from runtime.business_autonomy.provider_webhook_runtime import ProviderWebhookRuntime
from runtime.safety import verified_inbound_reply_scope

CANON_PROVIDER_INBOUND_WEBHOOK_SERVICE = True


@dataclass(frozen=True)
class ProviderInboundWebhookService:
    webhook_runtime: ProviderWebhookRuntime
    replay_guard: ProviderWebhookReplayGuard
    audit_recorder: ProviderRuntimeAuditRecorder = field(default_factory=ProviderRuntimeAuditRecorder.in_memory)
    observability: ProviderRuntimeObservability = field(default_factory=ProviderRuntimeObservability)
    export_bridge: ProviderRuntimeExportBridge = field(default_factory=ProviderRuntimeExportBridge)
    incident_registry: FileProviderIncidentRegistry = field(default_factory=FileProviderIncidentRegistry)
    inbound_processor: ProviderWebhookInboundProcessor | None = None
    customer_registry: object | None = None
    conversation_registry: object | None = None
    message_registry: object | None = None
    lead_registry: object | None = None
    operational_responder: object | None = None
    # Optional: (tenant_id, business_id, provider_key, subject, text) -> verified promotion fact | None
    promotion_touch_hook: object | None = None
    scope_guard: Callable[[], bool] | None = None

    def ingest(
        self,
        *,
        provider: ProviderDefinition,
        tenant_id: str,
        business_id: str,
        headers: Mapping[str, str],
        body: bytes,
        event_key: str,
        topic: str = '',
        owner_id: str | None = None,
    ) -> ProviderWebhookIngressResult:
        raw_digest = hashlib.sha256(bytes(body)).hexdigest()
        requested_event_key = str(event_key or '').strip()
        requested_event_key = '' if requested_event_key == 'payload-digest-fallback' else requested_event_key
        route_registry = ProviderWebhookRouteRegistry()
        contract = self.webhook_runtime.describe(provider)
        # Untrusted webhook data must not become a canonical route before its
        # transport signature and configured recipient have been verified.
        first_route = {
            'event_key': requested_event_key or f'{provider.provider_key}:{raw_digest[:24]}',
            'topic': str(topic or '').strip(), 'source_ref': '', 'resource_id': '',
            'payload_digest': raw_digest, 'messaging_ingress': {},
        }
        effective_event_key, effective_topic = first_route['event_key'], first_route['topic']
        if not contract.enabled or not self.webhook_runtime.verify(provider=provider, tenant_id=tenant_id, business_id=business_id, headers=headers, body=body):
            return self._reject(provider, tenant_id, business_id, effective_event_key, effective_topic,
                                'invalid_signature', 'webhook_signature', 'invalid webhook signature',
                                {'verification_kind': contract.verification_kind}, route=first_route)
        try:
            if provider.provider_key in META_BATCH_PROVIDERS:
                legacy = route_registry.envelope_metadata(provider, headers, body)
                legacy_key = requested_event_key or str(legacy['event_key'])
                resolution = self.replay_guard.legacy_receipt_resolution(provider=provider, tenant_id=tenant_id, business_id=business_id, event_key=legacy_key, payload_digest=raw_digest, topic=str(topic or '').strip() or str(legacy['topic']))
                if resolution is not None and not legacy_key.startswith('meta:'):
                    return ProviderWebhookIngressResult(provider_key=provider.provider_key, event_key=legacy_key, accepted=False, status='replayed', metadata={'decision': {'resolution': resolution}})
            routes = route_registry.extract_many(provider, headers, body)
        except ValueError as exc:
            if str(exc) != 'PROVIDER_INBOUND_RECIPIENT_MISSING':
                raise
            return self._reject(provider, tenant_id, business_id, effective_event_key, effective_topic,
                                'recipient_missing', 'webhook_recipient', 'inbound message has no verified reply recipient',
                                {'reason': str(exc)})
        if any(route.get('program_private_account') or (provider.messaging_channel in {'line', 'slack', 'viber', 'instagram', 'messenger'} and route.get('sales_account')) for route in routes):
            observed, account = self.webhook_runtime.native_program_account(provider=provider, tenant_id=tenant_id, business_id=business_id, headers=headers, body=body)
            for route in routes:
                route['program_private_account'] = account if observed and route.get('program_private_account') == observed else ""
                if not observed:
                    route['sales_account'] = ''
        first_route = routes[0]
        route_event_key = str(first_route['event_key'])
        effective_event_key = (
            route_event_key if provider.provider_key in {'line_messaging', 'viber_messaging'} or route_event_key.startswith('meta:') or first_route.get('program_private_account')
            else requested_event_key if requested_event_key and requested_event_key != 'payload-digest-fallback'
            else route_event_key
        )
        effective_topic = str(first_route.get('topic') or '') if route_event_key.startswith('meta:') else str(topic or '').strip() or str(first_route.get('topic') or '')
        if len(routes) == 1:
            native_key = str(first_route.get('native_event_key') or '')
            if native_key:
                if native_key != effective_event_key:
                    # Do not execute a legacy request again after upgrading.
                    resolution = self.replay_guard.legacy_receipt_resolution(provider=provider, tenant_id=tenant_id, business_id=business_id, event_key=effective_event_key, payload_digest=raw_digest, topic=effective_topic)
                    if resolution is not None:
                        return ProviderWebhookIngressResult(provider_key=provider.provider_key, event_key=effective_event_key, accepted=False, status='replayed', metadata={'decision': {'resolution': resolution}})
                effective_event_key, effective_topic = native_key, str(first_route.get('topic') or '')
            return self._ingest_verified_route(provider=provider, tenant_id=tenant_id, business_id=business_id, route=first_route, event_key=effective_event_key, topic=effective_topic, owner_id=owner_id)
        results = tuple(self._ingest_verified_route(provider=provider, tenant_id=tenant_id, business_id=business_id, route=route, event_key=str(route.get('event_key') or ''), topic=str(route.get('topic') or ''), owner_id=owner_id) for route in routes)
        batch_results = tuple({'event_key': result.event_key, 'accepted': result.accepted, 'status': result.status, 'metadata': dict(result.metadata or {})} for result in results)
        return ProviderWebhookIngressResult(provider_key=provider.provider_key, event_key=f'{provider.provider_key}:batch:{raw_digest[:24]}', accepted=any(result.accepted for result in results), status='accepted' if any(result.accepted for result in results) else 'replayed', metadata={'batch_event_count': len(results), 'batch_results': batch_results, 'batch_transport_ack_safe': all(self.transport_ack_safe(result) for result in results)})

    def _reject(self, provider, tenant_id, business_id, event_key, topic, status, category, message, detail, *, route=None):
        metadata = {'topic': topic, **detail}
        refs = self.audit_recorder.record_webhook_event(tenant_id=tenant_id, business_id=business_id, provider_key=provider.provider_key, event_key=event_key, status=status, accepted=False, metadata=metadata)
        export_refs = self.export_bridge.export_runtime_event(tenant_id=str(tenant_id), business_id=str(business_id), provider_key=provider.provider_key, event_kind='webhook', payload={'status': status, 'accepted': False, 'topic': topic})
        self.observability.record_webhook(tenant_id=str(tenant_id), provider_key=provider.provider_key, status=status, accepted=False, topic=topic)
        incident = self.incident_registry.append({'tenant_id': str(tenant_id), 'business_id': str(business_id), 'provider_key': provider.provider_key, 'kind': 'webhook', 'status': status, 'severity': 'major', 'category': category, 'message': message, 'metadata': metadata if route is None else {'topic': topic}})
        return ProviderWebhookIngressResult(provider_key=provider.provider_key, event_key=event_key, accepted=False, status=status, metadata={'topic': topic, 'audit_refs': refs, 'export_refs': export_refs, **({'route': route} if route is not None else {}), 'messaging_handoff': {}, 'messaging_inbound_result': {}, 'incident': incident})

    def _ingest_verified_route(
        self,
        *,
        provider: ProviderDefinition,
        tenant_id: str,
        business_id: str,
        route: Mapping[str, object],
        event_key: str,
        topic: str,
        owner_id: str | None,
    ) -> ProviderWebhookIngressResult:
        payload_digest = str(route.get('payload_digest') or '').strip()
        event_key = str(event_key or '').strip() or f'{provider.provider_key}:{payload_digest[:24]}'
        if self.scope_guard is not None and not self.scope_guard():
            return self._reject(provider, tenant_id, business_id, event_key, topic, 'recipient_not_bound', 'webhook_recipient', 'provider activation changed', {})
        incoming = route.get('messaging_ingress') or {}
        private_command = provider.messaging_channel in {'line', 'slack', 'viber', 'instagram', 'messenger'} and str(incoming.get('text') or '').lstrip().startswith(('/', 'bk:', 'pev:'))
        account = str(route.get('program_private_account') or ('' if private_command else route.get('sales_account')) or '')
        def private_identity_allowed():
            check = getattr(self.customer_registry, 'private_ingress_identity_allowed', None)
            try:
                return bool(account and (self.customer_registry is None or callable(check) and check(tenant_id=tenant_id, business_id=business_id, channel=provider.messaging_channel, external_subject=str(incoming.get('user_id') or ''), provider_account_id=account)))
            except (ValueError, RuntimeError):
                return False
        if private_command and not private_identity_allowed():
            return self._reject(provider, tenant_id, business_id, event_key, topic, 'recipient_not_bound', 'webhook_recipient', 'private command recipient is unverified', {})
        decision = self.replay_guard.reserve_event(provider=provider, tenant_id=tenant_id, business_id=business_id, event_key=event_key, payload_digest=payload_digest, topic=topic, owner_id=owner_id)
        status = 'accepted' if decision.accepted else 'replayed'
        refs = self.audit_recorder.record_webhook_event(tenant_id=tenant_id, business_id=business_id, provider_key=provider.provider_key, event_key=event_key, status=status, accepted=decision.accepted, metadata={'topic': topic, 'resolution': decision.resolution, 'scope_hash': decision.metadata.get('scope_hash')})
        export_refs = self.export_bridge.export_runtime_event(tenant_id=str(tenant_id), business_id=str(business_id), provider_key=provider.provider_key, event_kind='webhook', payload={'status': status, 'accepted': decision.accepted, 'topic': topic})
        self.observability.record_webhook(tenant_id=str(tenant_id), provider_key=provider.provider_key, status=status, accepted=decision.accepted, topic=topic)
        incident = None if decision.accepted else self.incident_registry.append({'tenant_id': str(tenant_id), 'business_id': str(business_id), 'provider_key': provider.provider_key, 'kind': 'webhook', 'status': status, 'severity': 'minor', 'category': 'webhook_replay', 'message': 'replayed webhook ignored', 'metadata': {'topic': topic, 'scope_hash': decision.metadata.get('scope_hash')}})
        if provider.provider_key == 'telegram_bot' and incoming.get('chat_id') == incoming.get('user_id'):
            token = self.webhook_runtime._read_secret(tenant_id=tenant_id, connector_id=provider.connector_id, business_id=business_id, secret_name=f'{provider.connector_id}.bot_token') or ''
            bot_id, sep, secret = token.partition(':')
            account = bot_id if sep and secret and bot_id.isascii() and bot_id.isdecimal() else ''
        commercial_allowed = self.scope_guard is None or bool(account)
        handoff = build_provider_webhook_inbound_handoff(tenant_id=tenant_id, business_id=business_id, provider_key=provider.provider_key, messaging_ingress=route.get('messaging_ingress'), route_metadata=route, verified_provider_account_id=account)
        customer_result = {}
        if decision.accepted and self.customer_registry is not None and handoff:
            inbound = dict(handoff.get('inbound_message') or {})
            customer = self.customer_registry.ensure_customer_identity(
                tenant_id=str(tenant_id), business_id=str(business_id), channel=str(inbound.get('channel') or ''),
                external_subject=str(inbound.get('external_user_ref') or inbound.get('user_id') or ''),
                occurred_at_ms=None, correlation_id=str(inbound.get('correlation_id') or '') or None,
                **({'provider_account_id': account} if account else {}),
            )
            customer_id = customer.customer.customer_id
            if private_command and not private_identity_allowed():
                self.complete(provider=provider, tenant_id=tenant_id, business_id=business_id, event_key=event_key, payload_digest=payload_digest, owner_id=decision.owner_id, topic=topic)
                return self._reject(provider, tenant_id, business_id, event_key, topic, 'recipient_not_bound', 'webhook_recipient', 'private command identity changed', {})
            customer = self.customer_registry.record_contact(
                tenant_id=str(tenant_id), business_id=str(business_id), customer_id=customer_id,
                channel=str(inbound.get('channel') or ''), external_subject=str(inbound.get('external_user_ref') or inbound.get('user_id') or ''),
                contact_id=str(inbound.get('transport_message_id') or event_key), occurred_at_ms=None,
                correlation_id=str(inbound.get('correlation_id') or '') or None,
            )
            conversation_id = ''
            if self.conversation_registry is not None:
                conversation = self.conversation_registry.ensure_ingress(
                    tenant_id=str(tenant_id),
                    business_id=str(business_id),
                    customer_id=customer_id,
                    channel=str(inbound.get('channel') or ''),
                    route_ref=str(inbound.get('chat_id') or inbound.get('external_user_ref') or inbound.get('user_id') or ''),
                    contact_id=str(inbound.get('transport_message_id') or event_key),
                )
                conversation_id = str(conversation.conversation_id)
            inbound['metadata'] = {
                **dict(inbound.get('metadata') or {}),
                'customer_id': customer_id,
                **({'conversation_id': conversation_id} if conversation_id else {}),
            }
            handoff = {**handoff, 'inbound_message': inbound}
            customer_result = {
                'customer_id': customer_id,
                'identity_count': len(customer.identities),
                **({'conversation_id': conversation_id} if conversation_id else {}),
            }
        message_result = {}
        if decision.accepted and self.message_registry is not None and handoff:
            inbound = dict(handoff.get('inbound_message') or {})
            source_message_id = str(
                inbound.get('transport_message_id') or inbound.get('correlation_id') or event_key
            ).strip()
            identity = MessageIdentity(
                message_id=source_message_id,
                tenant_id=str(tenant_id),
                business_id=str(business_id),
                channel=str(inbound.get('channel') or ''),
                direction=MessageDirection.INBOUND,
                correlation_id=str(inbound.get('correlation_id') or ''),
                transport_message_id=str(inbound.get('transport_message_id') or ''),
            )
            metadata = dict(inbound.get('metadata') or {})
            recorded = self.message_registry.record(
                identity=identity,
                business_id=str(business_id),
                customer_id=str(metadata.get('customer_id') or '').strip() or None,
                conversation_id=str(metadata.get('conversation_id') or '').strip() or None,
            )
            message_result = {'message_id': recorded.message_id}
        # The lead is created from *verified* canonical Customer, Conversation
        # and Message records, before the only authorized inbound DecisionCore
        # gateway runs. A partial failure cannot acknowledge the webhook.
        commercial_receipt = {}
        if self.scope_guard is not None and not self.scope_guard():
            raise RuntimeError('provider_activation_changed_after_ingress')
        if (decision.accepted and commercial_allowed and self.lead_registry is not None
                and self.customer_registry is not None
                and self.conversation_registry is not None
                and self.message_registry is not None
                and customer_result and message_result):
            from dataclasses import asdict

            from application.commerce.phase18_commercial_ingress import CommercialIngressCoordinator

            inbound = dict(handoff.get("inbound_message") or {})
            commercial_receipt = asdict(CommercialIngressCoordinator(
                customers=self.customer_registry,
                conversations=self.conversation_registry,
                messages=self.message_registry,
                leads=self.lead_registry,
            ).ensure_verified_ingress(
                tenant_id=str(tenant_id), business_id=str(business_id),
                customer_id=customer_result["customer_id"],
                conversation_id=customer_result["conversation_id"],
                message_id=message_result["message_id"],
                channel=str(inbound.get("channel") or ""),
            ))
            inbound["metadata"] = {
                **dict(inbound.get("metadata") or {}),
                "lead_id": commercial_receipt["lead_id"],
            }
            handoff = {**handoff, "inbound_message": inbound}
        promotion = None
        if decision.accepted and handoff and commercial_allowed and callable(self.promotion_touch_hook):
            pin = dict(handoff.get('inbound_message') or {})
            try:
                promotion = self.promotion_touch_hook(str(tenant_id), str(business_id), provider.provider_key,
                                                      str(pin.get('external_user_ref') or pin.get('user_id') or ''),
                                                      str(pin.get('text') or ''))
            except Exception as exc:  # attribution must never break inbound
                promotion = {'error': exc.__class__.__name__}
        inbound_result = {}
        if decision.accepted and handoff and not commercial_allowed:
            inbound_result = {'accepted': False, 'status': 'private_commercial_scope_unverified'}
        elif decision.accepted and self.inbound_processor is not None and handoff:
            inbound = dict(handoff.get("inbound_message") or {})
            with verified_inbound_reply_scope(
                tenant_id=str(tenant_id), channel=str(inbound.get("channel") or ""),
                user_id=str(inbound.get("user_id") or ""),
                update_id=str(inbound.get("transport_message_id") or ""),
                chat_id=str(inbound.get("chat_id") or ""),
            ):
                inbound_result = self.inbound_processor.process(handoff=handoff)
        if decision.accepted and (not handoff or inbound_result):
            self.complete(provider=provider, tenant_id=tenant_id, business_id=business_id, event_key=event_key, payload_digest=payload_digest, owner_id=decision.owner_id, topic=topic)
        ack_required = commercial_allowed and ((provider.provider_key == 'vk_messaging' and str(topic or '') == 'message_event') or (provider.provider_key == 'max_messaging' and str(topic or '') == 'message_callback' and max_native_buttons_enabled()))
        ack_eligible = bool(handoff) and (bool(inbound_result) or decision.resolution == 'replay_completed')
        if ack_required and not ack_eligible:
            provider_ack = {'required': True, 'ok': False, 'reason': 'inbound_processing_incomplete'}
        elif ack_required and self.operational_responder is None:
            provider_ack = {'required': True, 'ok': False, 'reason': 'operational_responder_unavailable'}
        elif ack_required:
            try:
                provider_ack = self.operational_responder.acknowledge(
                    provider=provider,
                    tenant_id=tenant_id,
                    business_id=business_id,
                    topic=topic,
                    handoff=handoff,
                )
            except Exception as exc:
                provider_ack = {'required': True, 'ok': False, 'reason': exc.__class__.__name__}
        else:
            provider_ack = {'required': False, 'ok': True}
        inbound_summary = summarize_provider_webhook_inbound_result(handoff=handoff, inbound_result=inbound_result)
        self.observability.record_webhook_inbound_handoff(tenant_id=str(tenant_id), provider_key=provider.provider_key, status=status, inbound_summary=inbound_summary)
        return ProviderWebhookIngressResult(provider_key=provider.provider_key, event_key=event_key, accepted=decision.accepted, status=status, metadata={'decision': {'resolution': decision.resolution, **dict(decision.metadata)}, 'owner_id': decision.owner_id, 'topic': topic, 'audit_refs': refs, 'export_refs': export_refs, 'route': dict(route), 'messaging_handoff': handoff if decision.accepted else {}, 'messaging_inbound_result': inbound_result, 'messaging_inbound_summary': inbound_summary, 'provider_ack': provider_ack, 'customer': customer_result, 'message': message_result, 'commercial_lead': commercial_receipt, 'promotion_touch': promotion, 'incident': incident})

    @staticmethod
    def transport_ack_safe(result: ProviderWebhookIngressResult) -> bool:
        if result.status == 'recipient_missing':
            return False
        metadata = dict(result.metadata or {})
        if 'batch_transport_ack_safe' in metadata:
            return metadata['batch_transport_ack_safe'] is True
        if result.status == 'replayed' and dict(metadata.get('decision') or {}).get('resolution') != 'replay_completed':
            return False
        provider_ack = dict(metadata.get('provider_ack') or {})
        if provider_ack.get('required') and not provider_ack.get('ok'):
            return False
        return not metadata.get('messaging_handoff') or bool(metadata.get('messaging_inbound_result')) or dict(metadata.get('decision') or {}).get('resolution') == 'replay_completed'

    def complete(
        self,
        *,
        provider: ProviderDefinition,
        tenant_id: str,
        business_id: str,
        event_key: str,
        payload_digest: str,
        owner_id: str,
        result_ref: str = '',
        result_digest: str = '',
        topic: str = '',
    ) -> None:
        self.replay_guard.mark_completed(
            provider=provider,
            tenant_id=tenant_id,
            business_id=business_id,
            event_key=event_key,
            payload_digest=payload_digest,
            owner_id=owner_id,
            result_ref=result_ref,
            result_digest=result_digest,
            topic=topic,
        )


__all__ = ['CANON_PROVIDER_INBOUND_WEBHOOK_SERVICE', 'ProviderInboundWebhookService']
