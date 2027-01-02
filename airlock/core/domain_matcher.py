"""Pure, stateless hostname normalization and boundary-safe domain matching."""

from __future__ import annotations

import ipaddress
import re
from typing import Iterable

# Allowed schemes when stripping full URLs; non-network schemes are rejected.
_NETWORK_SCHEMES = {"http", "https", "ws", "wss"}

# Valid DNS label pattern (RFC 1123 + underscore tolerance for real-world CDN subdomains).
_DNS_LABEL_RE = re.compile(r"^[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?$")


def _extract_host_candidate(raw: str, *, allow_wildcards: bool) -> str:
    """Strip scheme, userinfo, path/query/fragment, and port from a raw domain or URL."""
    if not isinstance(raw, str):
        return ""
    s = raw.strip()
    if not s:
        return ""

    # Reject embedded whitespace or ASCII control characters immediately.
    if any(ch.isspace() or ord(ch) < 32 for ch in s):
        return ""

    # Handle explicit URI scheme.
    if "://" in s:
        scheme, rest = s.split("://", 1)
        if scheme.lower() not in _NETWORK_SCHEMES:
            return ""
        s = rest
    elif s.startswith("//"):
        s = s[2:]
    else:
        # Reject non-network URI forms like "mailto:foo@bar.com", "javascript:void(0)", "about:blank".
        # Be careful not to reject "example.com:8080" or IPv6 "::1" / "[::1]:8080".
        if ":" in s and not s.startswith("["):
            first_colon = s.find(":")
            before_colon = s[:first_colon]
            after_colon = s[first_colon + 1 :]
            # If there is a single colon, it must be host:port (digits before slash/end).
            if ":" not in after_colon:
                port_segment = after_colon.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
                if not port_segment.isdigit() or not before_colon:
                    return ""

    # Strip path, query, and fragment.
    for sep in ("/", "?", "#"):
        idx = s.find(sep)
        if idx != -1:
            s = s[:idx]

    if not s:
        return ""

    # Strip userinfo@ if present.
    if "@" in s:
        s = s.rsplit("@", 1)[1]
        if not s:
            return ""

    # Extract host & strip optional :port (handling bracketed IPv6 cleanly).
    if s.startswith("["):
        close_idx = s.find("]")
        if close_idx == -1:
            return ""
        host = s[1:close_idx]
        remainder = s[close_idx + 1 :]
        if remainder:
            if not remainder.startswith(":"):
                return ""
            port_str = remainder[1:]
            if not port_str.isdigit() or not (1 <= int(port_str) <= 65535):
                return ""
        return host.lower()

    # Unbracketed: if exactly one colon, treat as host:port; multiple colons => raw IPv6.
    colon_count = s.count(":")
    if colon_count == 1:
        host_part, port_part = s.split(":", 1)
        if not host_part or not port_part.isdigit():
            return ""
        port_num = int(port_part)
        if not (1 <= port_num <= 65535):
            return ""
        s = host_part

    s = s.lower()

    # Strip leading wildcard markers if allowed or normalizing patterns.
    if allow_wildcards:
        while s.startswith("*."):
            s = s[2:]
    elif s.startswith("*."):
        s = s[2:]

    # Strip trailing DNS root dot(s); reject leading dots like ".com" or "..com".
    s = s.rstrip(".")
    if not s or s.startswith(".") or ".." in s:
        return ""

    return s


def normalize_domain(raw: str) -> str:
    """Normalize a domain, hostname, IP address, or URL into a canonical lowercase host.

    Examples:
        "https://WWW.YouTube.com:443/watch?v=1" -> "www.youtube.com"
        "*.youtube.com"                         -> "youtube.com"
        "http://[::1]:8765/api/status"          -> "::1"
        "not a domain"                          -> ""
    """
    host = _extract_host_candidate(raw, allow_wildcards=True)
    if not host:
        return ""

    # Check if valid IPv4 or IPv6 literal.
    try:
        ip_obj = ipaddress.ip_address(host)
        return ip_obj.compressed.lower()
    except ValueError:
        pass

    # If remaining string contains colons, it was an invalid IPv6 literal.
    if ":" in host:
        return ""

    if host == "localhost" or host.endswith(".localhost"):
        labels = host.split(".")
        if all(_DNS_LABEL_RE.match(lbl) for lbl in labels):
            return host
        return ""

    # Convert IDN (internationalized domain names) to ASCII punycode safely.
    labels = host.split(".")
    normalized_labels: list[str] = []
    for label in labels:
        if not label:
            return ""
        if label == "*":
            # Wildcard label only permitted in pattern helpers, not canonical hostnames.
            return ""
        if not label.isascii():
            try:
                label = label.encode("idna").decode("ascii").lower()
            except UnicodeError:
                return ""
        if not _DNS_LABEL_RE.match(label):
            return ""
        normalized_labels.append(label)

    if len(normalized_labels) > 127:
        return ""

    result = ".".join(normalized_labels)
    if len(result) > 253:
        return ""
    return result


def normalize_pattern(raw: str) -> str:
    """Normalize a rule pattern while supporting leading `*.` and label wildcards (`*`).

    `*.youtube.com` normalizes to `youtube.com` because `youtube.com` natively
    matches `youtube.com` and all dot-separated subdomains `*.youtube.com`.
    Label wildcards like `youtube.*` are preserved as `youtube.*`.
    """
    if not isinstance(raw, str):
        return ""
    candidate = _extract_host_candidate(raw, allow_wildcards=True)
    if not candidate:
        return ""

    if "*" not in candidate:
        return normalize_domain(candidate)

    # Validate multi-label wildcard pattern such as "youtube.*" or "*.corp.example.*".
    labels = candidate.split(".")
    out_labels: list[str] = []
    has_concrete_label = False
    for lbl in labels:
        if not lbl:
            return ""
        if lbl == "*":
            out_labels.append("*")
            continue
        if not lbl.isascii():
            try:
                lbl = lbl.encode("idna").decode("ascii").lower()
            except UnicodeError:
                return ""
        if not _DNS_LABEL_RE.match(lbl):
            return ""
        has_concrete_label = True
        out_labels.append(lbl)

    if not has_concrete_label:
        return ""
    return ".".join(out_labels)


def is_always_allowed_host(raw_host: str) -> bool:
    """Return True if the host is a local loopback endpoint that MUST NEVER be blocked.

    Covers `localhost`, `*.localhost`, `127.0.0.1` (full `127.0.0.0/8`), and `::1`.
    """
    host = normalize_domain(raw_host)
    if not host:
        return False

    if host == "localhost" or host.endswith(".localhost"):
        return True

    try:
        ip_obj = ipaddress.ip_address(host)
        return ip_obj.is_loopback
    except ValueError:
        return False


def domain_matches(candidate_host: str, rule_pattern: str) -> bool:
    """Check whether `candidate_host` matches `rule_pattern` on strict DNS label boundaries.

    - `youtube.com` matches `youtube.com`, `www.youtube.com`, `m.youtube.com`, `a.b.youtube.com`.
    - `youtube.com` ALSO matches a literal wildcard query `*.youtube.com` after normalization.
    - `youtube.com` NEVER matches `myyoutube.com`, `notyoutube.com`, or `youtube.com.evil.org`.
    """
    host = normalize_domain(candidate_host)
    pattern = normalize_pattern(rule_pattern)
    if not host or not pattern:
        return False

    if "*" not in pattern:
        if host == pattern:
            return True
        return host.endswith("." + pattern)

    # Label-level wildcard pattern matching (e.g., "youtube.*" matches "youtube.com", "www.youtube.co.uk").
    host_labels = host.split(".")
    pat_labels = pattern.split(".")

    def _match_labels(h_idx: int, p_idx: int) -> bool:
        if p_idx == len(pat_labels):
            return h_idx == len(host_labels)
        p_lbl = pat_labels[p_idx]
        if p_lbl == "*":
            # '*' matches one or more complete DNS labels.
            if h_idx >= len(host_labels):
                return False
            return _match_labels(h_idx + 1, p_idx + 1) or _match_labels(h_idx + 1, p_idx)
        if h_idx >= len(host_labels) or host_labels[h_idx] != p_lbl:
            return False
        return _match_labels(h_idx + 1, p_idx + 1)

    # Match exact label alignment OR any subdomain prefix ahead of the pattern.
    for start_idx in range(0, len(host_labels)):
        if _match_labels(start_idx, 0):
            return True
    return False


def matches_any_domain(candidate_host: str, patterns: Iterable[str]) -> bool:
    """Return True if `candidate_host` matches at least one pattern in `patterns`."""
    host = normalize_domain(candidate_host)
    if not host:
        return False
    for pat in patterns:
        if domain_matches(host, pat):
            return True
    return False
