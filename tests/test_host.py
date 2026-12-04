from reachy_sentry.host import (
    DEFAULT_HOST,
    DOCUMENTED_FALLBACKS,
    candidate_hosts,
    connection_mode_for,
    resolve_host,
)


def test_default_order_is_localhost_then_mdns_then_documented_fallbacks(monkeypatch):
    monkeypatch.delenv("REACHY_SENTRY_HOST", raising=False)
    hosts = candidate_hosts()
    assert hosts == ["127.0.0.1", "reachy-mini.local", "reachy-mini.home"]
    assert DEFAULT_HOST == "reachy-mini.local"
    assert DOCUMENTED_FALLBACKS == ("reachy-mini.home",)


def test_override_skips_the_search_list(monkeypatch):
    monkeypatch.delenv("REACHY_SENTRY_HOST", raising=False)
    assert candidate_hosts(override="reachy-mini.home") == ["reachy-mini.home"]


def test_resolve_picks_the_first_host_that_answers():
    seen = []

    def probe(host, port, timeout):
        seen.append((host, port))
        return host == "reachy-mini.local"

    chosen = resolve_host(
        ["127.0.0.1", "reachy-mini.local", "reachy-mini.home"],
        probe=probe,
        port=8000,
    )
    assert chosen == "reachy-mini.local"
    assert seen[0][0] == "127.0.0.1"
    assert connection_mode_for("127.0.0.1") == "localhost_only"
    assert connection_mode_for("reachy-mini.local") == "network"
