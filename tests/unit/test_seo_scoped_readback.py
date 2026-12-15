from demand_seo.seo_publish_pipeline import SeoPublishPipeline


def test_readback_binds_page_site_and_business():
    p = SeoPublishPipeline()
    page = {"page_id":"1", "title":"Title"}
    scope = dict(tenant_id="t", business_id="b", site_id="s")
    receipt = {**scope, "content_digest":p.fingerprint(page), "verified":True, "external_id":"url-id"}
    assert p.verify_publication(page, **scope, receipt=receipt)["published"] is True
    assert p.verify_publication({**page, "title":"new"}, **scope, receipt=receipt)["published"] is False
    for k in scope:
        assert p.verify_publication(page, **scope, receipt={**receipt,k:"other"})["published"] is False
