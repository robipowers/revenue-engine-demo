"""Account matching: exact domain shortcut, then fuzzy name with a 3-band policy.

Policy: score >= 90 auto-match; 70-89 ambiguous (candidates go to the U4
judgment step); < 70 no-match (new-account path). Deterministic — no LLM here.
A name that is only part of the other one ("Delta" and "Delta Dental") never
reaches 90, so it is always ambiguous.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

from rapidfuzz import fuzz, process

from revenue_engine.warehouse import search_accounts_by_name

AUTO_MATCH_THRESHOLD = 90.0
AMBIGUOUS_THRESHOLD = 70.0

# Legal suffixes only — brand words like "Labs" or "Systems" stay.
_LEGAL_SUFFIXES = {
    "inc", "llc", "ltd", "corp", "corporation", "incorporated", "limited", "co",
    "plc", "pty", "gmbh", "ag", "kg", "ab", "bv", "nv", "sa", "sarl", "srl",
}


@dataclass(frozen=True)
class MatchResult:
    status: str  # matched | ambiguous | no_match
    account_id: int | None = None
    account_name: str | None = None
    score: float | None = None
    method: str = "none"  # domain_exact | fuzzy_name | none
    candidates: list[dict] = field(default_factory=list)


def normalize_name(name: str) -> str:
    """Lowercase, strip punctuation, drop trailing legal suffixes."""
    cleaned = re.sub(r"[^\w\s]", " ", name.lower())
    tokens = cleaned.split()
    while tokens and tokens[-1] in _LEGAL_SUFFIXES:
        tokens.pop()
    return " ".join(tokens)


_SAME_FORM = {"incorporated": "inc", "corporation": "corp", "limited": "ltd"}


def company_form(name: str) -> str:
    """The legal form a name ends with: "Nova AG" -> "ag", "Nova" -> ""."""
    words = re.sub(r"[^\w\s]", " ", name.lower()).split()
    last = words[-1] if words else ""
    return _SAME_FORM.get(last, last) if last in _LEGAL_SUFFIXES else ""


def domain_of(value: str | None) -> str | None:
    """Bare host from a website or an email: 'https://www.X.com/a' -> 'x.com'."""
    if not value:
        return None
    text = value.strip().lower()
    if "@" in text and "/" not in text:
        text = text.rsplit("@", 1)[1]
    else:
        try:
            text = urlparse(text if "//" in text else f"//{text}").hostname or ""
        except ValueError:      # a mistyped website such as "https://[oops"
            return None
    if text.startswith("www."):
        text = text[4:]
    return text or None


def score_names(query: str, names: list[str], auto: float = AUTO_MATCH_THRESHOLD,
                cutoff: float = 0) -> dict[int, float]:
    """Score every name against the query: {position in names: score}.

    ratio             letter by letter, so "Meter House" still finds "Meterhouse"
    token_set_ratio   only some of the words. "Delta" gets 100 against "Delta
                      Dental", so this one is held just under the auto threshold.
    token_sort_ratio  all the words, in any order
    """
    scores = {}
    for _, letters, i in process.extract(
            query, names, scorer=fuzz.ratio, score_cutoff=cutoff, limit=None):
        scores[i] = round(letters, 1)
    for name, part, i in process.extract(
            query, names, scorer=fuzz.token_set_ratio, score_cutoff=cutoff, limit=None):
        whole = fuzz.token_sort_ratio(query, name)
        scores[i] = max(scores.get(i, 0), round(whole, 1), min(round(part, 1), auto - 1))
    asked = set(query.split())
    for i in scores:                 # one name is only part of the other: never sure
        words = set(names[i].split())
        if asked < words or words < asked:
            scores[i] = min(scores[i], auto - 1)
    return scores


def match_records(
    accounts: list[dict], name: str | None = None, domain: str | None = None
) -> MatchResult:
    """The matching policy over a list of accounts: {"id", "name", "domain"}."""
    wanted = domain_of(domain)
    if wanted:
        for acct in accounts:
            if domain_of(acct.get("domain")) == wanted:
                return MatchResult(
                    status="matched",
                    account_id=acct["id"],
                    account_name=acct["name"],
                    score=100.0,
                    method="domain_exact",
                )

    if not name or not accounts:
        return MatchResult(status="no_match")

    scores = score_names(normalize_name(name), [normalize_name(a["name"]) for a in accounts])
    scored = [
        {"account_id": acct["id"], "name": acct["name"], "score": scores[i]}
        for i, acct in enumerate(accounts)
    ]
    scored.sort(key=lambda c: (-c["score"], c["account_id"]))
    best = scored[0]

    if best["score"] >= AUTO_MATCH_THRESHOLD:
        return MatchResult(
            status="matched",
            account_id=best["account_id"],
            account_name=best["name"],
            score=best["score"],
            method="fuzzy_name",
        )
    candidates = [c for c in scored if c["score"] >= AMBIGUOUS_THRESHOLD]
    if candidates:
        return MatchResult(
            status="ambiguous", score=best["score"], method="fuzzy_name", candidates=candidates
        )
    return MatchResult(status="no_match", score=best["score"], method="fuzzy_name")


def match_account(con, name: str | None = None, domain: str | None = None) -> MatchResult:
    """Match a lead to a warehouse account by domain (exact) or name (fuzzy)."""
    return match_records(search_accounts_by_name(con), name=name, domain=domain)
