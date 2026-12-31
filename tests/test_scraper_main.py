"""The scraper's --self-test must check the connection only, not run a scrape."""
from __future__ import annotations

from types import SimpleNamespace

from scraper import main
from scraper.api_client import DiscoverResult


def test_self_test_sends_one_posting_and_nothing_else(monkeypatch):
    sent: list[str] = []
    archived: list[int] = []

    class FakeApi:
        def __init__(self, config) -> None: ...
        def health(self) -> None: ...
        def close(self) -> None: ...

        def discover(self, posting) -> DiscoverResult:
            sent.append(posting.company)
            return DiscoverResult("id", "saved", 0.5, "moderate", None)

        def archive_stale(self, max_age_days: int) -> int:
            archived.append(max_age_days)
            return 0

    config = SimpleNamespace(
        api_base_url="http://api.test", dry_run=False, max_posting_age_days=30,
        inter_request_delay_seconds=0, max_retries=0, user_agent="test", request_timeout_seconds=1,
    )
    monkeypatch.setattr(main, "load_config", lambda: config)
    monkeypatch.setattr(main, "ApiClient", FakeApi)
    monkeypatch.setattr(main, "_load_watchlist", lambda config: [object()])
    monkeypatch.setattr(main, "_scrape_sources", lambda *args: [
        main.DiscoveredPosting(company="FromWatchlist", title="Engineer", url="https://example.com", raw_text="")
    ])

    assert main.run(self_test=True) == 0
    assert sent == ["SelfTestCo"]
    assert archived == []

    assert main.run() == 0
    assert sent == ["SelfTestCo", "FromWatchlist"]
    assert archived == [7]
