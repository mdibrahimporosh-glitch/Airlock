"""Unit tests for pure domain normalization, matching, wildcards, and loopback bypass."""

from __future__ import annotations

import pytest

from airlock.core.domain_matcher import (
    domain_matches,
    is_always_allowed_host,
    matches_any_domain,
    normalize_domain,
    normalize_pattern,
)


class TestDomainNormalization:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("youtube.com", "youtube.com"),
            ("  YouTube.COM  ", "youtube.com"),
            ("https://www.youtube.com/watch?v=dQw4w9WgXcQ#t=10", "www.youtube.com"),
            ("http://m.youtube.com:8080/feed/trending/", "m.youtube.com"),
            ("https://user:pass@sub.example.co.uk:443/path", "sub.example.co.uk"),
            ("//cdn.jsdelivr.net/npm/pkg", "cdn.jsdelivr.net"),
            ("*.youtube.com", "youtube.com"),
            ("*.sub.youtube.com.", "sub.youtube.com"),
            ("youtube.com.", "youtube.com"),
            ("127.0.0.1:8765", "127.0.0.1"),
            ("http://[::1]:8765/api/status", "::1"),
            ("[::1]", "::1"),
            ("::1", "::1"),
            ("münchen.de", "xn--mnchen-3ya.de"),
        ],
    )
    def test_valid_domain_normalization(self, raw: str, expected: str) -> None:
        assert normalize_domain(raw) == expected

    @pytest.mark.parametrize(
        "malformed",
        [
            "",
            "   ",
            "http://",
            "https:///only/path",
            "://missing-scheme.com",
            "javascript:alert(1)",
            "mailto:user@youtube.com",
            "file:///C:/Windows/System32/drivers/etc/hosts",
            "about:blank",
            "not a domain.com",
            "bad\tdomain.com",
            ".youtube.com",
            "..youtube.com",
            "youtube..com",
            "-invalid.com",
            "invalid-.com",
            "example.com:0",
            "example.com:99999",
            "example.com:notaport",
            "http://[::1",
            "*",
            "*.*",
        ],
    )
    def test_malformed_inputs_return_empty(self, malformed: str) -> None:
        assert normalize_domain(malformed) == ""

    def test_non_string_input_safe(self) -> None:
        assert normalize_domain(None) == ""  # type: ignore[arg-type]
        assert normalize_pattern(12345) == ""  # type: ignore[arg-type]


class TestSubdomainAndWildcardMatching:
    @pytest.mark.parametrize(
        "candidate",
        [
            "youtube.com",
            "YOUTUBE.COM",
            "www.youtube.com",
            "m.youtube.com",
            "music.youtube.com",
            "a.b.c.youtube.com",
            "*.youtube.com",
            "https://www.youtube.com:443/shorts/xyz",
        ],
    )
    def test_youtube_rule_matches_exact_and_subdomains(self, candidate: str) -> None:
        assert domain_matches(candidate, "youtube.com") is True
        assert domain_matches(candidate, "*.youtube.com") is True

    @pytest.mark.parametrize(
        "non_match",
        [
            "myyoutube.com",
            "notyoutube.com",
            "fakeyoutube.com",
            "youtube.com.evil.com",
            "youtube.co",
            "youtube.org",
            "youtu.be",
            "",
        ],
    )
    def test_youtube_rule_rejects_partial_suffix_collisions(self, non_match: str) -> None:
        assert domain_matches(non_match, "youtube.com") is False
        assert domain_matches(non_match, "*.youtube.com") is False

    def test_label_wildcard_patterns(self) -> None:
        assert normalize_pattern("youtube.*") == "youtube.*"
        assert domain_matches("youtube.com", "youtube.*") is True
        assert domain_matches("www.youtube.co.uk", "youtube.*") is True
        assert domain_matches("myyoutube.com", "youtube.*") is False

    def test_matches_any_domain_helper(self) -> None:
        rules = ["reddit.com", "x.com", "news.ycombinator.com"]
        assert matches_any_domain("old.reddit.com", rules) is True
        assert matches_any_domain("https://x.com/home", rules) is True
        assert matches_any_domain("myx.com", rules) is False
        assert matches_any_domain("github.com", rules) is False


class TestLoopbackBypass:
    @pytest.mark.parametrize(
        "loopback_host",
        [
            "localhost",
            "LOCALHOST:8765",
            "http://localhost:8765/",
            "api.localhost",
            "127.0.0.1",
            "http://127.0.0.1:8765/api/status",
            "127.0.0.42",
            "::1",
            "[::1]:8765",
            "http://[::1]:8765/",
            "0:0:0:0:0:0:0:1",
        ],
    )
    def test_loopback_hosts_always_allowed(self, loopback_host: str) -> None:
        assert is_always_allowed_host(loopback_host) is True

    @pytest.mark.parametrize(
        "external_host",
        [
            "localhost.evil.com",
            "127.0.0.1.nip.io",
            "8.8.8.8",
            "192.168.1.1",
            "youtube.com",
            "",
        ],
    )
    def test_non_loopback_hosts_not_bypassed(self, external_host: str) -> None:
        assert is_always_allowed_host(external_host) is False
