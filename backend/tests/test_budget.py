"""Rate limiter and client-IP parsing (the parts with no database)."""

from app import budget


def test_rate_limit_sliding_window(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(budget.time, "monotonic", lambda: now[0])
    budget._hits.clear()
    assert [budget.rate_limited("1.2.3.4", "chat", 2, 60) for _ in range(3)] == [False, False, True]
    assert budget.rate_limited("5.6.7.8", "chat", 2, 60) is False      # per IP
    assert budget.rate_limited("1.2.3.4", "voice", 2, 60) is False     # per kind
    now[0] += 61                                                         # window slides
    assert budget.rate_limited("1.2.3.4", "chat", 2, 60) is False


def test_client_ip_prefers_first_forwarded_hop():
    assert budget.client_ip({"x-forwarded-for": "9.9.9.9, 10.0.0.1"}, "10.0.0.2") == "9.9.9.9"
    assert budget.client_ip({}, "10.0.0.2") == "10.0.0.2"
    assert budget.client_ip({}, None) == "unknown"
