from __future__ import annotations


class SeoPublishPipeline:
    def publish(self, page: dict[str, object]) -> dict[str, object]:
        # This owner has no provider I/O or verification. Its output is a
        # request, not a publication receipt; caller data cannot override it.
        content = {k: v for k, v in page.items() if k not in {"kind", "published", "provider_receipt"}}
        return {**content, "kind": "publish_request", "published": False}

    @staticmethod
    def fingerprint(page: dict[str, object]) -> str:
        import hashlib
        import json
        content = {k: v for k, v in page.items() if k not in {"kind", "published", "provider_receipt"}}
        return hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()

    def verify_publication(self, page: dict[str, object], *, tenant_id: str,
                           business_id: str, site_id: str, receipt: dict[str, object]) -> dict[str, object]:
        """Project a read-back from the authorized website publisher, never initiate I/O."""
        binding = {"tenant_id": tenant_id, "business_id": business_id, "site_id": site_id,
                   "content_digest": self.fingerprint(page)}
        if (not all(binding.values()) or receipt.get("verified") is not True
                or any(receipt.get(k) != v for k, v in binding.items())
                or not isinstance(receipt.get("external_id"), str) or not receipt["external_id"].strip()):
            return self.publish(page)
        return {**self.publish(page), "kind": "verified_publication", "published": True,
                "provider_receipt": {**binding, "external_id": receipt["external_id"]}}
