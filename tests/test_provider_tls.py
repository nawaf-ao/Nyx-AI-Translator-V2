import json

from nyx_ai_translator.providers import http


class _Response:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps({"ok": True}).encode("utf-8")


def test_json_get_uses_bundled_verified_ca_context(monkeypatch):
    observed = {}

    def fake_urlopen(opener, request, timeout=30):
        context = next(h._context for h in opener.handlers if hasattr(h, "_context"))
        observed["context"] = context
        return _Response()

    monkeypatch.setattr(http.urllib.request.OpenerDirector, "open", fake_urlopen)
    assert http.json_get("https://provider.example/models") == {"ok": True}
    assert observed["context"] is not None
    assert observed["context"].verify_mode.name == "CERT_REQUIRED"
    assert observed["context"].check_hostname is True
    assert observed["context"].cert_store_stats()["x509_ca"] > 0


def test_json_http_uses_bundled_verified_ca_context(monkeypatch):
    observed = {}

    def fake_urlopen(opener, request, timeout=120):
        context = next(h._context for h in opener.handlers if hasattr(h, "_context"))
        observed["context"] = context
        return _Response()

    monkeypatch.setattr(http.urllib.request.OpenerDirector, "open", fake_urlopen)
    assert http.json_http("https://provider.example/translate", {}) == {"ok": True}
    assert observed["context"] is not None
    assert observed["context"].verify_mode.name == "CERT_REQUIRED"
    assert observed["context"].check_hostname is True
    assert observed["context"].cert_store_stats()["x509_ca"] > 0
