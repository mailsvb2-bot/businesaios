from demand_seo.seo_publish_pipeline import SeoPublishPipeline


def test_seo_pipeline_does_not_claim_external_publication():
    result = SeoPublishPipeline().publish({"page_id": "p1", "published": True, "kind": "verified"})
    assert result == {"page_id": "p1", "published": False, "kind": "publish_request"}
