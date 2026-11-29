"""Canonical keys for knowledge titles, so that the same idea named in slightly different ways can be grouped.

Pure functions, no database and no model. Two titles with the same key name the same thing:

    "Energy-based models (EBMs)", "energy-based model", "EBM"  ->  "energybased model"

The key ignores case, hyphens, punctuation, typographic quotes and dashes, a leading article, a trailing
plural and a parenthetical acronym ("(EBMs)"). Other parentheticals are kept: "(minimization form)" and
"(marginalization form)" name different things. An acronym (a whole title such as "EBM", or a word inside one such as "Masked AEs") is
replaced by its long form when the book defines it somewhere as "long form (ACRONYM)". Acronyms are found
with the Schwartz-Hearst rule: every letter of the acronym appears in order in the long form, and the first
one starts a word.

Keys are for grouping only. They are never shown as a title and never replace the unit's own title.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

# Bump when the rules change, so stored keys can be recomputed.
KEY_VERSION = 1

EXACT = "exact_key"
ALIAS = "alias"

_TYPOGRAPHY = str.maketrans(
    {
        "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "−": "-",
        "‘": "'", "’": "'", "‚": "'", "“": '"', "”": '"', "„": '"',
    }
)
# Words glued together by PDF text extraction: "CorrelationModeling" -> "Correlation Modeling".
_GLUED = re.compile(r"(?<=[a-z])(?=[A-Z][a-z])")
_PARENTHETICAL = re.compile(r"\s*\(([^()]*)\)")
_SPACE = re.compile(r"\s+")
_NOT_WORD = re.compile(r"[^\w\s]")
_ACRONYM_SHAPE = re.compile(r"^[A-Za-z][A-Za-z0-9-]*(?:'?s)?$")
_ARTICLES = frozenset({"a", "an", "the"})
# Plural endings that are not plurals ("analysis", "process", "dynamics", "nucleus", "continuous").
_NOT_PLURAL = ("ss", "us", "is", "ics", "ous")


def clean(text: str) -> str:
    """Unicode-normalised text with typographic quotes and dashes made plain, glued words split, spaces collapsed."""
    text = unicodedata.normalize("NFKC", text).translate(_TYPOGRAPHY)
    return _SPACE.sub(" ", _GLUED.sub(" ", text)).strip()


def _strip_plural_suffix(acronym: str) -> str:
    """"EBMs" -> "EBM", "ADAS's" -> "ADAS". A capital S ("ADAS") is part of the acronym, not a plural."""
    if len(acronym) > 2 and acronym[-2:] == "'s":
        return acronym[:-2]
    if len(acronym) > 2 and acronym[-1] == "s" and acronym[-2].isupper():
        return acronym[:-1]
    return acronym


def looks_like_acronym(token: str) -> bool:
    """"EBM", "H-JEPA", "VICReg", "AEs", "ADAS's" yes; "Perception", "fastMRI", "k-means" no."""
    token = token.strip()
    if " " in token or not _ACRONYM_SHAPE.match(token):
        return False
    letters = [c for c in _strip_plural_suffix(token) if c.isalpha()]
    upper = sum(c.isupper() for c in letters)
    return 2 <= len(letters) <= 12 and upper >= 2 and upper * 2 >= len(letters)


def acronym_key(acronym: str) -> str:
    """"H-JEPA" -> "hjepa", "EBMs" -> "ebm"."""
    return "".join(c for c in _strip_plural_suffix(acronym.strip()) if c.isalnum()).casefold()


def _singular(word: str) -> str:
    if len(word) <= 3 or word.endswith(_NOT_PLURAL):
        return word
    if word.endswith("sses"):
        return word[:-2]
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("s"):
        return word[:-1]
    return word


def _drop_acronym_parentheticals(text: str) -> str:
    return _PARENTHETICAL.sub(lambda m: " " if looks_like_acronym(m.group(1)) else m.group(0), text).strip()


def _key_of_clean_text(text: str) -> str:
    text = text.casefold().replace("-", "").replace("'", "")
    words = _SPACE.sub(" ", _NOT_WORD.sub(" ", text)).split()
    while len(words) > 1 and words[0] in _ARTICLES:
        words = words[1:]
    if words:
        words[-1] = _singular(words[-1])
    return " ".join(words)


def long_form(acronym: str, preceding: str) -> str | None:
    """The long form an acronym abbreviates, taken from the end of the text before it (Schwartz-Hearst).

    long_form("EBMs", "we call these energy-based models") -> "energy-based models"
    """
    letters = [c.casefold() for c in _strip_plural_suffix(acronym) if c.isalnum()]
    if len(letters) < 2:
        return None
    words = preceding.split()
    candidate = " ".join(words[-min(len(letters) + 5, len(letters) * 2) :])
    position = len(candidate) - 1
    for index in range(len(letters) - 1, -1, -1):
        letter = letters[index]
        while position >= 0 and (
            candidate[position].casefold() != letter
            or (index == 0 and position > 0 and candidate[position - 1].isalnum())
        ):
            position -= 1
        if position < 0:
            return None
        position -= 1
    start = candidate.rfind(" ", 0, position + 1) + 1
    found = candidate[start:].strip()
    return found if found and acronym_key(found) != acronym_key(acronym) else None


def acronym_definitions(text: str) -> list[tuple[str, str]]:
    """Every "long form (ACRONYM)" in the text, as (acronym key, long form)."""
    text = clean(text)
    found = []
    for match in _PARENTHETICAL.finditer(text):
        inner = match.group(1).strip()
        if not looks_like_acronym(inner):
            continue
        definition = long_form(inner, text[: match.start()])
        if definition:
            found.append((acronym_key(inner), definition))
    return found


@dataclass(frozen=True)
class Glossary:
    """Acronym key -> key of its long form, for one book."""

    long_forms: dict[str, str]

    @classmethod
    def from_texts(cls, texts: Iterable[str]) -> Glossary:
        """Collect definitions from titles and content. An acronym given two different long forms is kept
        with the more frequent one; on a tie it is left out (ambiguous)."""
        votes: dict[str, Counter[str]] = {}
        for text in texts:
            for acronym, definition in acronym_definitions(text or ""):
                votes.setdefault(acronym, Counter())[_key_of_clean_text(definition)] += 1
        long_forms = {}
        for acronym, counts in votes.items():
            ranked = counts.most_common(2)
            if len(ranked) == 1 or ranked[0][1] > ranked[1][1]:
                long_forms[acronym] = ranked[0][0]
        return cls(long_forms)

    def aliases_of(self, key: str) -> list[str]:
        return sorted(acronym for acronym, long_key in self.long_forms.items() if long_key == key)


EMPTY_GLOSSARY = Glossary({})


@dataclass(frozen=True)
class TitleKey:
    key: str
    method: str  # EXACT, or ALIAS when an acronym was replaced by its long form
    is_bare_acronym: bool  # the whole title is an acronym (resolved or not)


def title_key(title: str, glossary: Glossary = EMPTY_GLOSSARY) -> TitleKey:
    text = _drop_acronym_parentheticals(clean(title)) or clean(title)
    bare = looks_like_acronym(text)
    expanded = False
    words = []
    for word in text.split():
        long_key = glossary.long_forms.get(acronym_key(word)) if looks_like_acronym(word) else None
        if long_key:
            words.append(long_key)
            expanded = True
        else:
            words.append(word)
    key = _key_of_clean_text(" ".join(words))
    return TitleKey(key or acronym_key(title) or title.strip().casefold(), ALIAS if expanded else EXACT, bare)
