from __future__ import annotations

from interfaces.common.base_connector import BaseConnector
from interfaces.common.connector_capabilities import ConnectorCapabilities
from interfaces.common.connector_maturity import ConnectorMaturity


class SiteConnector(BaseConnector):
    connector_name = "site_connector"

    def bind_static_site(self, *, root, tenant_id: str, business_id: str, site_id: str):
        from interfaces.website.static_site_publisher import StaticSitePublisher
        if not all(isinstance(v, str) and v.strip() for v in (tenant_id, business_id, site_id)):
            raise ValueError("site_scope_missing")
        if getattr(self, "_static_site", None) is not None:
            raise RuntimeError("site_already_bound")
        self._static_site = StaticSitePublisher(root)
        self._site_scope = {"tenant_id": tenant_id, "business_id": business_id, "site_id": site_id}
        return self

    def connector_maturity(self) -> ConnectorMaturity:
        return ConnectorMaturity.REAL if getattr(self, "_static_site", None) is not None else ConnectorMaturity.PLACEHOLDER

    def connector_capabilities(self) -> ConnectorCapabilities:
        bound = getattr(self, "_static_site", None) is not None
        return ConnectorCapabilities(
            read=bound, write=bound, verify=bound, dry_run=True, idempotent=bound,
            metadata={"maturity": self.connector_maturity().value},
        )

    def _valid_publication(self, operation, payload):
        return (operation == "publish_service_page" and getattr(self, "_static_site", None) is not None
                and all(payload.get(k) == v for k, v in self._site_scope.items()))

    def _execute_configured(self, operation, payload, *, idempotency_key=None, dry_run=False):
        from interfaces.common.connector_result import ConnectorResult
        if not self._valid_publication(operation, payload):
            return ConnectorResult(ok=False, code="site_scope_denied", message="site scope or operation denied")
        try:
            slug, html = payload["slug"], payload["html"]
            self._static_site._target(slug)
            self._static_site._content(html)
            if dry_run:
                return ConnectorResult(ok=True, code="dry_run", message="validated only")
            if not idempotency_key:
                return ConnectorResult(ok=False, code="idempotency_required", message="missing execution key")
            digest = self._static_site.publish(slug, html)
            return ConnectorResult(ok=True, code="local_written", message="static file written",
                                   payload={**self._site_scope, "external_id": slug + ".html", "html_digest": digest})
        except (KeyError, ValueError, OSError, RuntimeError):
            return ConnectorResult(ok=False, code="site_write_unconfirmed", message="write not confirmed")

    def _verify_configured(self, operation, payload, result_payload=None):
        import hashlib
        from interfaces.common.connector_result import ConnectorResult
        if not self._valid_publication(operation, payload):
            return ConnectorResult(ok=False, code="site_scope_denied", message="site scope or operation denied")
        try:
            slug = payload["slug"]
            digest = hashlib.sha256(self._static_site._content(payload["html"])).hexdigest()
            verified = self._static_site.verify(slug, digest)
        except (KeyError, ValueError, OSError):
            verified = False
        return ConnectorResult(ok=verified, code="local_verified" if verified else "site_readback_mismatch",
                               message="local file verification", payload={"local_verified": verified})
