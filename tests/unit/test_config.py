"""Configuration rules for the bot target: where plain HTTP is acceptable and where not."""

from __future__ import annotations

import pytest

from dabgw.config import ConfigError, Settings, bot_url_security, resolves_locally

LOCAL = lambda host: True  # noqa: E731 - resolver stubs
PUBLIC = lambda host: False  # noqa: E731
UNKNOWN = lambda host: None  # noqa: E731


def test_https_is_always_acceptable():
    assert bot_url_security("https://hessenbot.lan:8443", False) == ("tls", None)
    assert bot_url_security("https://192.168.1.50:8443", False) == ("tls", None)


def test_plain_http_to_loopback_is_the_same_device():
    for url in ("http://127.0.0.1:8443", "http://localhost:8443", "http://[::1]:8443"):
        assert bot_url_security(url, False) == ("http_loopback", None)


def test_plain_http_to_another_device_is_refused_by_default():
    kind, problem = bot_url_security("http://192.168.1.50:8443", False, ["host.docker.internal"])
    assert kind is None and "https" in problem and "allow_insecure_http" in problem
    assert bot_url_security("http://192.168.1.50:8443", True) == ("http_allowed", None)


def test_listed_local_name_must_resolve_to_local_addresses():
    hosts = ["host.docker.internal", "hessenbot"]
    assert bot_url_security("http://host.docker.internal:8443", False, hosts, LOCAL) == ("http_local_host", None)
    assert bot_url_security("http://HESSENBOT:8443", False, hosts, LOCAL) == ("http_local_host", None)
    kind, problem = bot_url_security("http://host.docker.internal:8443", False, hosts, PUBLIC)
    assert kind is None and "öffentliche Adresse" in problem  # a spoofed name never gets the token
    kind, problem = bot_url_security("http://host.docker.internal:8443", False, hosts, UNKNOWN)
    assert kind is None and "nicht auflösbar" in problem
    # A name that is not listed is treated like any other device.
    assert bot_url_security("http://somewhere:8443", False, hosts, LOCAL)[0] is None


def test_other_schemes_and_empty_url():
    assert bot_url_security("", False)[1] == "kein Hessenbot-Ziel konfiguriert"
    assert bot_url_security("ftp://bot", True)[0] is None


def test_resolver_classifies_addresses():
    assert resolves_locally("127.0.0.1") is True
    assert resolves_locally("192.168.1.50") is True
    assert resolves_locally("10.0.0.7") is True
    assert resolves_locally("8.8.8.8") is False
    assert resolves_locally("name-that-does-not-exist.invalid") is None


def test_local_http_hosts_cannot_be_changed_from_the_web_interface():
    settings = Settings({})
    assert settings.get("bot.local_http_hosts") == ["host.docker.internal"]
    with pytest.raises(ConfigError):
        settings.set_override("bot.local_http_hosts", ["evil.example"])
    with pytest.raises(ConfigError):
        settings.set_override("bot.allow_insecure_http", True)


def test_gain_is_an_index_not_decibel():
    settings = Settings({})
    assert settings.set_override("decoder.gain", "auto") == "auto"
    assert settings.set_override("decoder.gain", 20) == 20
    with pytest.raises(ConfigError):
        settings.set_override("decoder.gain", 32.8)
