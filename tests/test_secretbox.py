from __future__ import annotations


def test_roundtrip_and_legacy_plaintext(monkeypatch):
    from app import secretbox

    monkeypatch.setenv("READPAPER_SECRET_KEY", "test-key")
    secretbox.reset()
    token = secretbox.encrypt("refresh-token")
    assert token.startswith(secretbox.PREFIX) and "refresh-token" not in token
    assert secretbox.decrypt(token) == "refresh-token"
    assert secretbox.decrypt("plain") == "plain"
    assert secretbox.encrypt(token) == token  # idempotent

    monkeypatch.setenv("READPAPER_SECRET_KEY", "other-key")
    secretbox.reset()
    assert secretbox.decrypt(token) is None  # wrong key → unset, never garbage
    secretbox.reset()
