"""Localization loader and lightweight language detection for user-facing catalogs."""

from functools import lru_cache
import json
from pathlib import Path
import re

LOCALES_DIR = Path(__file__).resolve().parent
DEFAULT_LOCALE = "ro"
SUPPORTED_LOCALES: frozenset[str] = frozenset({"ro", "en"})

_RO_DIACRITICS = frozenset("ăâîșțĂÂÎȘȚ")
_RO_HINTS: frozenset[str] = frozenset(
    {
        "sunt",
        "vreau",
        "comanda",
        "comand",
        "produse",
        "produsele",
        "produs",
        "stoc",
        "cate",
        "cati",
        "aveti",
        "pentru",
        "salut",
        "buna",
        "ziua",
        "adauga",
        "clientul",
        "telefon",
        "cod",
        "codul",
        "iesire",
        "delogare",
        "anuleaza",
        "multumesc",
        "rog",
        "ce",
        "mai",
        "doua",
        "trei",
        "patru",
        "cinci",
        "treci",
        "revino",
    }
)
_EN_HINTS: frozenset[str] = frozenset(
    {
        "i",
        "am",
        "im",
        "want",
        "order",
        "buy",
        "purchase",
        "product",
        "products",
        "stock",
        "how",
        "many",
        "available",
        "have",
        "for",
        "hello",
        "hi",
        "hey",
        "good",
        "morning",
        "add",
        "client",
        "customer",
        "code",
        "logout",
        "sign",
        "out",
        "cancel",
        "please",
        "thanks",
        "what",
        "can",
        "the",
        "my",
        "two",
        "three",
        "four",
        "five",
        "switch",
        "to",
        "do",
        "you",
        "give",
        "me",
        "a",
        "an",
        "is",
        "are",
        "in",
    }
)


def normalize_locale(locale: str | None) -> str:
    """Return a supported locale code, falling back to DEFAULT_LOCALE."""
    if not locale:
        return DEFAULT_LOCALE
    candidate = locale.strip().lower()
    return candidate if candidate in SUPPORTED_LOCALES else DEFAULT_LOCALE


def detect_locale(text: str, fallback: str = DEFAULT_LOCALE) -> str:
    """Detect Romanian ('ro') vs English ('en') from user input, else return fallback."""
    if not text or not text.strip():
        return normalize_locale(fallback)
    if any(ch in _RO_DIACRITICS for ch in text):
        return "ro"

    tokens = re.findall(r"[a-z]+", text.lower())
    en_score = sum(1 for token in tokens if token in _EN_HINTS)
    ro_score = sum(1 for token in tokens if token in _RO_HINTS)

    if en_score > ro_score:
        return "en"
    if ro_score > en_score:
        return "ro"
    return normalize_locale(fallback)


@lru_cache(maxsize=8)
def _load_catalog(locale: str) -> dict[str, str]:
    locale_file = LOCALES_DIR / f"{locale}.json"
    with locale_file.open(encoding="utf-8") as fh:
        return json.load(fh)


def get_messages(locale: str = DEFAULT_LOCALE) -> dict[str, str]:
    """Load and cache user-facing message templates for the given locale."""
    return _load_catalog(normalize_locale(locale))
