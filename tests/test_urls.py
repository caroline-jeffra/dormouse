import pytest

from dormouse.urls import MAX_URL_LENGTH, safe_url


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/example/left-pad",
        "http://example.com/x?y=1#z",
        "HTTPS://Example.com/Path",
        "https://example.com:8443/a",
    ],
)
def test_plain_http_urls_pass(url: str) -> None:
    assert safe_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        None,
        42,
        "",
        "javascript:alert(1)",
        "JavaScript:alert(1)",
        "file:///etc/passwd",
        "git+ssh://git@github.com/example/x.git",
        "git@github.com:example/x.git",
        "data:text/html,<script>",
        "https://user:pass@example.com/x",
        "https://user@example.com/x",
        "https://example.com/\x1b[31mred",
        "https://example.com/\u202egnp.exe",
        "https://example.com/a b",
        "https://example.com/\nx",
        "https:///nohost",
        "https://example.com:99999/x",
        "//example.com/x",
        "https://example.com/" + "a" * MAX_URL_LENGTH,
        "https://example.com/\ud800",
        "https://example.com/\ue000",
        "https://example.com/>x",
        'https://example.com/"x',
        "https://evil.example\\github.com",
        "https://example.com/{x}",
        "https://g\u0456thub.com/x",
        "https://github.com\u3002evil.example/x",
    ],
)
def test_unsafe_urls_are_rejected(url: object) -> None:
    assert safe_url(url) is None
