from demand_seo.seo_publish_pipeline import SeoPublishPipeline


def test_unverified_page_cannot_export_forged_receipt():
    p = SeoPublishPipeline()
    page = {"title": "x", "provider_receipt": {"external_id": "fake"}, "published": True}
    assert p.publish(page) == {"title": "x", "kind": "publish_request", "published": False}
    assert "provider_receipt" not in p.verify_publication(page, tenant_id="t", business_id="b", site_id="s", receipt={})
