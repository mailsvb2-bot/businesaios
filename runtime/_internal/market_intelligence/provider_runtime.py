from __future__ import annotations

import base64
import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from contracts.platforms.market_intelligence_contract import market_text as _text
from contracts.platforms.market_intelligence_provider_catalog import (
    PROVIDER_ALIASES,
    PROVIDER_CATALOG,
    operations_for_family,
    public_market_profile,
)
from runtime._internal.market_intelligence.http_transport import HttpRequest, HttpTransportError
from runtime._internal.market_intelligence.provider_contracts import (
    ProviderAuthContract,
    ProviderAuthKind,
    ProviderCapabilityManifest,
    ProviderContractRegistry,
    ProviderErrorCode,
    ProviderRequestContract,
    ProviderSchemaContract,
)

CANON_MARKET_INTELLIGENCE_PROVIDER_RUNTIME = True
_MAX_PROVIDER_PAGES = 100
_MAX_TIMEOUT_SECONDS = 120.0


def _is_missing_required(value: object) -> bool:
    if value is None:
        return True
    return isinstance(value, str) and not value.strip()


def _bounded_positive_int(value: object, *, default: int, upper: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = int(default)
    return max(1, min(number, int(upper)))


def _bounded_positive_float(value: object, *, default: float, upper: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = float(default)
    if number <= 0:
        number = float(default)
    return min(number, float(upper))


def _normalize_tags(value: object, *, provider: str, operation: str) -> tuple[str, ...]:
    if value is None:
        candidates: Iterable[object] = ()
    elif isinstance(value, str):
        candidates = (value,)
    elif isinstance(value, Iterable) and not isinstance(value, (bytes, bytearray, Mapping)):
        candidates = value
    else:
        raise ProviderRuntimeError(
            ProviderErrorCode.CONTRACT_VIOLATION.value,
            'provider record tags must be text or a sequence',
            provider=provider,
            details={'operation': operation},
        )
    return tuple(sorted({str(item).strip().lower() for item in candidates if str(item).strip()}))


class ProviderRuntimeError(RuntimeError):
    def __init__(self, code: str, message: str, *, provider: str, details: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = _text(code, default=ProviderErrorCode.TRANSPORT_ERROR.value)
        self.provider = _text(provider)
        self.details = dict(details or {})


class SecretReader:
    def read(self, ref: str | None) -> str | None:
        key = _text(ref)
        if not key:
            return None
        return _text(os.getenv(key)) or None


@dataclass(frozen=True)
class ProviderRequestPlanV2:
    provider: str
    source_family: str
    operation: str
    request: HttpRequest
    item_path: str
    next_cursor_path: str
    page_size_param: str
    cursor_param: str
    max_pages: int
    version: str
    manifest: Mapping[str, Any]


@dataclass
class ProviderRuntimeFactory:
    registry: ProviderContractRegistry = field(default_factory=ProviderContractRegistry)
    secrets: SecretReader = field(default_factory=SecretReader)

    def __post_init__(self) -> None:
        self._bootstrap_defaults()

    def supports_provider(self, provider: str) -> bool:
        try:
            self.registry.manifest(provider)
            return True
        except KeyError:
            return False

    def build_plan(self, *, provider: str, operation: str, payload: Mapping[str, Any]) -> ProviderRequestPlanV2:
        canonical = self.registry.canonical_provider(provider)
        self.registry.validate_no_hidden_fallback(requested_provider=provider, resolved_provider=canonical)
        manifest = self.registry.manifest(canonical)
        request_contract = self.registry.request_contract(canonical, operation)
        schema = self.registry.schema_contract(canonical, operation)
        auth = self.registry.auth_contract(canonical)
        self._validate_payload(payload=payload, schema=schema, request_contract=request_contract)
        if public_market_profile(canonical):
            return self._public_search_plan(operation, payload, manifest, request_contract)
        params = self._build_query_params(payload=payload, request_contract=request_contract, auth=auth)
        headers = self._build_headers(auth=auth, request_contract=request_contract)
        body = self._build_body(payload=payload, request_contract=request_contract)
        url = f"{request_contract.base_url.rstrip('/')}/{request_contract.path.lstrip('/')}"
        return ProviderRequestPlanV2(
            provider=canonical,
            source_family=manifest.source_family,
            operation=operation,
            request=HttpRequest(
                method=request_contract.method,
                url=url,
                params=params,
                headers=headers,
                body=body,
                timeout_seconds=_bounded_positive_float(payload.get('timeout_seconds'), default=20.0, upper=_MAX_TIMEOUT_SECONDS),
            ),
            item_path=request_contract.item_path,
            next_cursor_path=request_contract.next_cursor_path,
            page_size_param=request_contract.page_size_param,
            cursor_param=request_contract.cursor_param,
            max_pages=_bounded_positive_int(payload.get('max_pages'), default=20, upper=_MAX_PROVIDER_PAGES),
            version=request_contract.version,
            manifest=manifest.as_dict(),
        )

    def normalize_records(self, *, provider: str, operation: str, source_family: str, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if provider == 'github_open_products':
            return [self._normalize_github_repository(item, operation) for item in records]
        if provider == 'ted_public_procurement':
            notices = [self._normalize_ted_notice(item, operation) for item in records]
            if len({notice['external_id'] for notice in notices}) != len(notices):
                raise ProviderRuntimeError('invalid_response', 'duplicate public TED notice', provider=provider)
            return notices
        normalized: list[dict[str, Any]] = []
        for item in records:
            row = dict(item or {})
            external_id = _text(row.get('external_id') or row.get('id') or row.get('uuid') or row.get('slug'))
            if not external_id:
                raise ProviderRuntimeError(
                    ProviderErrorCode.CONTRACT_VIOLATION.value,
                    'provider record has no stable identity',
                    provider=provider,
                    details={'operation': operation},
                )
            normalized.append(
                {
                    'provider': provider,
                    'source_family': source_family,
                    'external_id': external_id,
                    'title': _text(row.get('title') or row.get('name') or row.get('headline')),
                    'body': _text(row.get('body') or row.get('description') or row.get('text') or row.get('copy')),
                    'url': _text(row.get('url') or row.get('landing_url')) or None,
                    'price': row.get('price'),
                    'rating': row.get('rating'),
                    'currency': _text(row.get('currency')) or None,
                    'review_count': row.get('review_count'),
                    'published_at': _text(row.get('published_at') or row.get('created_at')) or None,
                    'updated_at': _text(row.get('updated_at')) or None,
                    'observed_at': _text(row.get('observed_at') or row.get('updated_at') or row.get('published_at')) or None,
                    'tags': _normalize_tags(row.get('tags'), provider=provider, operation=operation),
                    'evidence': {
                        'provider_version': self.registry.manifest(provider).version,
                        'operation': operation,
                        'source_family': source_family,
                    },
                    'metadata': {
                        'raw_type': _text(row.get('type')),
                        'raw_status': _text(row.get('status')),
                    },
                }
            )
        return normalized

    def _public_search_plan(self, operation, payload, manifest, contract):
        """Fixed anonymous one-page reads, never operator URLs or private tokens."""
        provider, query = manifest.provider, _text(payload.get('query'))
        if provider == 'github_open_products':
            if not query or len(query) > 240 or any(payload.get(k) for k in ('region', 'account_ref', 'subject_url')):
                raise ProviderRuntimeError('contract_violation', 'public repository search requires a query, not a geographic or private account target', provider=provider)
            limit = _bounded_positive_int(payload.get('limit'), default=25, upper=100)
            request = HttpRequest(contract.method, contract.base_url + contract.path, params={'q': f'{query} is:public', 'per_page': limit},
                headers={'Accept': 'application/vnd.github+json', str(contract.stable_version_header_name): str(contract.stable_version_header_value)}, timeout_seconds=20.0)
            item_path, size = 'items', 'per_page'
        elif provider == 'ted_public_procurement':
            if not re.fullmatch(r'CPV [0-9]{8}', query) or any(payload.get(k) for k in ('region', 'account_ref', 'subject_url', 'cursor')):
                raise ProviderRuntimeError('contract_violation', 'TED requires a public eight-digit CPV code', provider=provider)
            limit = _bounded_positive_int(payload.get('limit'), default=10, upper=10)
            body = {'query': f"classification-cpv = {query[4:]} AND notice-type IN (pin-cfc-standard pin-cfc-social qu-sy cn-standard cn-social subco cn-desg)",
                    'fields': ['publication-number', 'publication-date', 'notice-type'], 'page': 1,
                    'limit': limit, 'scope': 'ACTIVE', 'paginationMode': 'PAGE_NUMBER'}
            request = HttpRequest(contract.method, contract.base_url + contract.path, body=body, timeout_seconds=20.0)
            item_path, size = 'notices', 'limit'
        else:
            raise ProviderRuntimeError('contract_violation', 'unknown fixed public source', provider=provider)
        return ProviderRequestPlanV2(provider=provider, source_family=manifest.source_family, operation=operation,
            request=request, item_path=item_path, next_cursor_path='unused', page_size_param=size, cursor_param='page',
            max_pages=1, version=manifest.version, manifest=manifest.as_dict())

    @staticmethod
    def _public_record(provider, identity, observed_at, operation, *, title, body, url, tags, signals, metadata, **fields):
        profile = public_market_profile(provider)
        return {'provider': provider, 'source_family': 'content_platform', 'external_id': str(identity),
                'title': title, 'body': body, 'url': url, 'price': None, 'rating': None, 'currency': None,
                'review_count': None, 'observed_at': observed_at, 'tags': tags, **fields,
                'evidence': {'kind': profile['evidence_kind'], 'operation': operation, 'observed_at': observed_at,
                             'not_customer_count': True, **signals},
                'metadata': {**metadata, 'signal_kind': profile['evidence_kind'], 'interpretation': profile['interpretation']}}

    def _normalize_github_repository(self, row: Mapping[str, Any], operation: str) -> dict[str, Any]:
        provider = 'github_open_products'
        identity = row.get('id')
        full_name = row.get('full_name')
        def valid_count(value: object) -> bool:
            return type(value) is int and value >= 0
        if (type(identity) is not int or identity <= 0 or not isinstance(full_name, str)
                or re.fullmatch(r'[A-Za-z0-9-]+/[A-Za-z0-9_.-]+', full_name) is None
                or row.get('private') is not False or row.get('visibility', 'public') != 'public'
                or row.get('html_url') != f'https://github.com/{full_name}'
                or not all(valid_count(row.get(key)) for key in ('stargazers_count', 'forks_count', 'open_issues_count'))
                or not isinstance(row.get('_observed_at'), str)):
            raise ProviderRuntimeError('invalid_response', 'invalid public repository observation', provider=provider)
        signals = {'stars': row['stargazers_count'], 'forks': row['forks_count'], 'open_issues': row['open_issues_count']}
        updated = _text(row.get('updated_at')) or None
        return self._public_record(provider, identity, row['_observed_at'], operation, title=full_name,
            body=_text(row.get('description'))[:1000], url=row['html_url'], tags=('public_repository', 'activity_signal'),
            signals=signals, metadata={**signals, 'observed_at': row['_observed_at'], 'repository_updated_at': updated}, updated_at=updated)

    def _normalize_ted_notice(self, row, operation):
        from datetime import date
        provider = 'ted_public_procurement'
        identity, publication, kind = (row.get(k) for k in ('publication-number', 'publication-date', 'notice-type'))
        if (not isinstance(identity, str) or not re.fullmatch(r'[0-9]{1,8}-[0-9]{4}', identity)
                or not isinstance(publication, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}(?:Z|[+-][0-9]{2}:[0-9]{2})?', publication)
                or kind not in ('pin-cfc-standard', 'pin-cfc-social', 'qu-sy', 'cn-standard', 'cn-social', 'subco', 'cn-desg')
                or not isinstance(row.get('_observed_at'), str)):
            raise ProviderRuntimeError('invalid_response', 'invalid public TED notice', provider=provider)
        try:
            date.fromisoformat(publication[:10])
        except ValueError as exc:
            raise ProviderRuntimeError('invalid_response', 'invalid TED publication date', provider=provider) from exc
        return self._public_record(provider, identity, row['_observed_at'], operation, title=f'TED №{identity}',
            body='', url=f'https://ted.europa.eu/en/notice/{identity}/html', tags=('public_procurement_notice',),
            signals={'publication_date': publication, 'notice_type': kind}, metadata={})

    def map_transport_error(self, *, provider: str, exc: Exception) -> ProviderRuntimeError:
        if isinstance(exc, HttpTransportError):
            status = exc.status_code
            if status == 401:
                return ProviderRuntimeError(ProviderErrorCode.AUTH_INVALID.value, str(exc), provider=provider, details=exc.payload)
            if status == 403:
                return ProviderRuntimeError(ProviderErrorCode.FORBIDDEN.value, str(exc), provider=provider, details=exc.payload)
            if status == 404:
                return ProviderRuntimeError(ProviderErrorCode.NOT_FOUND.value, str(exc), provider=provider, details=exc.payload)
            if status == 429:
                return ProviderRuntimeError(ProviderErrorCode.RATE_LIMITED.value, str(exc), provider=provider, details=exc.payload)
            if status and status >= 500:
                return ProviderRuntimeError(ProviderErrorCode.TEMPORARY_UNAVAILABLE.value, str(exc), provider=provider, details=exc.payload)
            return ProviderRuntimeError(ProviderErrorCode.TRANSPORT_ERROR.value, str(exc), provider=provider, details=exc.payload)
        return ProviderRuntimeError(ProviderErrorCode.TRANSPORT_ERROR.value, str(exc), provider=provider)

    def _build_headers(self, *, auth: ProviderAuthContract, request_contract: ProviderRequestContract) -> dict[str, str]:
        headers = dict(request_contract.default_headers or {})
        if request_contract.stable_version_header_name and request_contract.stable_version_header_value:
            headers[request_contract.stable_version_header_name] = request_contract.stable_version_header_value
        if auth.auth_kind == ProviderAuthKind.NONE:
            return headers
        if auth.auth_kind == ProviderAuthKind.API_KEY_HEADER:
            secret = self.secrets.read(auth.secret_ref_primary)
            if not secret:
                raise ProviderRuntimeError(ProviderErrorCode.AUTH_REQUIRED.value, 'missing provider api key', provider=auth.provider)
            header_name = _text(auth.header_name, default='Authorization')
            template = _text(auth.header_value_template, default='{secret}')
            headers[header_name] = template.format(secret=secret)
            return headers
        if auth.auth_kind == ProviderAuthKind.BEARER_TOKEN:
            token = self.secrets.read(auth.secret_ref_primary)
            if not token:
                raise ProviderRuntimeError(ProviderErrorCode.AUTH_REQUIRED.value, 'missing provider bearer token', provider=auth.provider)
            header_name = _text(auth.header_name, default='Authorization')
            template = _text(auth.header_value_template, default='Bearer {secret}')
            headers[header_name] = template.format(secret=token)
            return headers
        if auth.auth_kind == ProviderAuthKind.BASIC:
            username = self.secrets.read(auth.basic_username_ref)
            password = self.secrets.read(auth.basic_password_ref)
            if not username or not password:
                raise ProviderRuntimeError(ProviderErrorCode.AUTH_REQUIRED.value, 'missing provider basic auth credentials', provider=auth.provider)
            raw = f'{username}:{password}'.encode()
            headers['Authorization'] = f"Basic {base64.b64encode(raw).decode('ascii')}"
            return headers
        return headers

    def _build_query_params(self, *, payload: Mapping[str, Any], request_contract: ProviderRequestContract, auth: ProviderAuthContract) -> dict[str, Any]:
        params: dict[str, Any] = {}
        allowed = set(request_contract.allowed_query_keys)
        required = set(request_contract.required_query_keys)
        for key in allowed:
            if payload.get(key) is not None:
                params[key] = payload.get(key)
        for key in required:
            if _is_missing_required(payload.get(key)):
                raise ProviderRuntimeError(
                    ProviderErrorCode.CONTRACT_VIOLATION.value,
                    f'missing required query key: {key}',
                    provider=request_contract.provider,
                    details={'operation': request_contract.operation},
                )
        if auth.auth_kind == ProviderAuthKind.API_KEY_QUERY:
            secret = self.secrets.read(auth.secret_ref_primary)
            if not secret:
                raise ProviderRuntimeError(ProviderErrorCode.AUTH_REQUIRED.value, 'missing provider query api key', provider=request_contract.provider)
            params[_text(auth.query_param_name, default='api_key')] = secret
        return params

    def _build_body(self, *, payload: Mapping[str, Any], request_contract: ProviderRequestContract) -> dict[str, Any] | None:
        if request_contract.method not in {'POST', 'PUT', 'PATCH'}:
            return None
        body: dict[str, Any] = {}
        allowed = set(request_contract.allowed_body_keys)
        required = set(request_contract.required_body_keys)
        for key in allowed:
            if payload.get(key) is not None:
                body[key] = payload.get(key)
        for key in required:
            if _is_missing_required(body.get(key)):
                raise ProviderRuntimeError(
                    ProviderErrorCode.CONTRACT_VIOLATION.value,
                    f'missing required body key: {key}',
                    provider=request_contract.provider,
                    details={'operation': request_contract.operation},
                )
        return body

    def _validate_payload(self, *, payload: Mapping[str, Any], schema: ProviderSchemaContract, request_contract: ProviderRequestContract) -> None:
        for field_name in schema.input_required_fields:
            if _is_missing_required(payload.get(field_name)):
                raise ProviderRuntimeError(
                    ProviderErrorCode.CONTRACT_VIOLATION.value,
                    f'missing required input field: {field_name}',
                    provider=request_contract.provider,
                    details={'operation': request_contract.operation},
                )

    def _bootstrap_defaults(self) -> None:
        for alias, provider in PROVIDER_ALIASES.items():
            self.registry.register_alias(alias, provider)

        for _provider_key, entry in PROVIDER_CATALOG.items():
            operations = tuple((entry.metadata or {}).get('operations') or operations_for_family(entry.source_family))
            manifest = ProviderCapabilityManifest(
                provider=entry.provider,
                source_family=entry.source_family,
                supported_operations=operations,
                supports_incremental_sync=not public_market_profile(entry.provider),
                supports_cursoring=not public_market_profile(entry.provider),
                supports_backfill=not public_market_profile(entry.provider),
                compliance_classification=entry.compliance_classification,
                robots_sensitive=entry.robots_sensitive,
                terms_sensitive=entry.terms_sensitive,
                supports_rate_limit_headers=entry.supports_rate_limit_headers,
                metadata=dict(entry.metadata or {}),
            )
            self.registry.register_manifest(manifest)
            auth = ProviderAuthContract(
                provider=entry.provider,
                auth_kind=entry.auth_kind,
                secret_ref_primary=entry.secret_ref_primary,
                secret_ref_secondary=entry.secret_ref_secondary,
                query_param_name=entry.query_param_name,
                header_name=entry.header_name,
                header_value_template=entry.header_value_template,
                basic_username_ref=entry.basic_username_ref,
                basic_password_ref=entry.basic_password_ref,
            )
            self.registry.register_auth_contract(auth)
            for operation in operations:
                request_contract = self._build_request_contract(entry=entry, operation=operation)
                schema_contract = self._build_schema_contract(entry=entry, operation=operation)
                self.registry.register_request_contract(request_contract)
                self.registry.register_schema_contract(schema_contract)

    def _build_request_contract(self, *, entry, operation: str) -> ProviderRequestContract:
        if entry.provider == 'github_open_products':
            return ProviderRequestContract(provider=entry.provider, source_family=entry.source_family,
                                           operation=operation, method='GET', base_url='https://api.github.com',
                                           path='/search/repositories', page_size_param='per_page', cursor_param='page',
                                           allowed_query_keys=('query',), required_query_keys=('query',),
                                           stable_version_header_name='X-GitHub-Api-Version', stable_version_header_value='2022-11-28')
        if entry.provider == 'ted_public_procurement':
            return ProviderRequestContract(provider=entry.provider, source_family=entry.source_family, operation=operation,
                                           method='POST', base_url='https://api.ted.europa.eu', path='/v3/notices/search',
                                           allowed_query_keys=('query',), required_query_keys=('query',))
        query_keys = self._allowed_query_keys(entry.source_family, operation)
        required_keys = self._required_query_keys(entry.source_family, operation)
        return ProviderRequestContract(
            provider=entry.provider,
            source_family=entry.source_family,
            operation=operation,
            method='GET',
            base_url=_text(os.getenv(entry.env_base_url_key), default=entry.default_base_url),
            path=f'/{entry.source_family}/{entry.provider}/{operation}',
            allowed_query_keys=query_keys,
            required_query_keys=required_keys,
            stable_version_header_name=entry.stable_version_header_name,
            stable_version_header_value=entry.stable_version_header_value,
        )

    def _build_schema_contract(self, *, entry, operation: str) -> ProviderSchemaContract:
        return ProviderSchemaContract(
            provider=entry.provider,
            source_family=entry.source_family,
            operation=operation,
            input_required_fields=self._required_input_fields(entry.source_family, operation),
            output_required_fields=('external_id', 'title'),
        )

    def _allowed_query_keys(self, source_family: str, operation: str) -> tuple[str, ...]:
        common = ('query', 'subject_url', 'account_ref', 'region', 'locale', 'limit', 'page_limit', 'cursor')
        if source_family in {'landing_intelligence', 'competitor_analytics'}:
            return ('subject_url', 'query', 'region', 'locale', 'limit', 'page_limit', 'cursor')
        if source_family in {'app_store', 'marketplace', 'ads_library', 'search_intelligence', 'professional_network', 'content_platform', 'review_platform', 'video_platform', 'ads_spy', 'newsletter_intelligence'}:
            return common
        return common

    def _required_query_keys(self, source_family: str, operation: str) -> tuple[str, ...]:
        if source_family in {'landing_intelligence', 'competitor_analytics'}:
            return ('subject_url',)
        return ('query',)

    def _required_input_fields(self, source_family: str, operation: str) -> tuple[str, ...]:
        return self._required_query_keys(source_family, operation)


__all__ = [
    'CANON_MARKET_INTELLIGENCE_PROVIDER_RUNTIME',
    'ProviderRequestPlanV2',
    'ProviderRuntimeError',
    'ProviderRuntimeFactory',
    'SecretReader',
]
