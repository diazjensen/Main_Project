"""Phase 1: secrets are removed from saved text, and ordinary text is kept."""

import pytest

from core.evidence import Redactor


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("/login?next=/a&access_token=abc#top", "/login?next=/a&access_token=[removed]#top"),
        ("http://user:pw@example.com/", "http://[removed]@example.com/"),
        ("Authorization: Basic dXNlcjpwdw==", "Authorization: [removed]"),
        ("sent Bearer abcdefgh.123", "sent Bearer [removed]"),
        ("Set-Cookie: id=1; Path=/", "Set-Cookie: [removed]"),
    ],
)
def test_text_that_looks_secret_is_removed(text: str, expected: str) -> None:
    assert Redactor().clean(text) == expected


@pytest.mark.parametrize(
    "text", ["/books?author=Orwell&page=2", "Some basic information", "We use cookies", "a@b.com"]
)
def test_ordinary_text_is_kept(text: str) -> None:
    assert Redactor().clean(text) == text


def test_known_secret_is_removed_in_every_encoding() -> None:
    redactor = Redactor(['a"b c&d', ""])
    saved = redactor.clean(
        'a"b c&d|a\\"b c&d|a&quot;b c&amp;d|a"b c&amp;d|a%22b%20c%26d|a%22b+c%26d'
    )
    assert saved == "|".join(["[removed]"] * 6)


def test_password_field_value_is_removed_from_html() -> None:
    page = "<input value='abc' type=password><input value='kept' type='text'>"
    cleaned = Redactor().clean_html(page)
    assert "abc" not in cleaned
    assert "kept" in cleaned
