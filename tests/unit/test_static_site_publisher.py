import hashlib
import pytest
from interfaces.website.static_site_publisher import StaticSitePublisher


def test_publish_readback_and_replace(tmp_path):
    p = StaticSitePublisher(tmp_path)
    a = p.publish("service", "<h1>One</h1>")
    assert p.verify("service", a)
    assert p.publish("service", "<h1>One</h1>") == a
    b = p.publish("service", "<h1>Two</h1>")
    assert not p.verify("service", a)
    assert p.verify("service", b)
    assert list(tmp_path.iterdir()) == [tmp_path / "service.html"]


def test_path_and_size_limits(tmp_path):
    p = StaticSitePublisher(tmp_path)
    for slug in ("../escape", "/etc/passwd", "a/b", ""):
        with pytest.raises(ValueError):
            p.publish(slug, "x")
    with pytest.raises(ValueError):
        p.publish("a", "x" * (2 * 1024 * 1024 + 1))
    (tmp_path / "a.html").symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError):
        p.publish("a", "x")
