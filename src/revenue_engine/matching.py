"""Account matching: exact domain shortcut, then fuzzy name with a 3-band policy.

Policy: score >= 90 auto-match; 70-89 ambiguous (candidates go to the U4
judgment step); < 70 no-match (new-account path). Deterministic — no LLM here.
A name that is only part of the other one ("Delta" and "Delta Dental") never
reaches 90, so it is always ambiguous. Two different legal forms ("Nova AG" and
"Nova Inc") are ambiguous at any name score.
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
    "llp", "oy", "aps",
}


@dataclass(frozen=True)
class MatchResult:
    status: str  # matched | ambiguous | no_match
    account_id: int | None = None
    account_name: str | None = None
    score: float | None = None
    method: str = "none"  # domain_exact | fuzzy_name | none
    candidates: list[dict] = field(default_factory=list)


def _split_name(name: str) -> tuple[list[str], list[str]]:
    """(brand words, legal suffixes): "Nova Trading B.V." -> (["nova", "trading"], ["bv"])."""
    # A legal form typed with dots at the end is the same form: "B.V." is "bv".
    # Initials in the name itself are left alone. "J.D." and "R.J." are two companies.
    def close_up(found):
        joined = found.group().replace(".", "")
        return joined if joined in _LEGAL_SUFFIXES else found.group()

    closed = re.sub(r"\b[^\W\d_](?:\.[^\W\d_])+(?=\W*$)", close_up, name.lower())
    words = re.sub(r"[^\w\s]", " ", closed).split()
    end = len(words)
    while end > 1 and words[end - 1] in _LEGAL_SUFFIXES:
        end -= 1
    return words[:end], words[end:]


def normalize_name(name: str) -> str:
    """Lowercase, strip punctuation, drop trailing legal suffixes."""
    return " ".join(_split_name(name)[0])


_SAME_FORM = {"incorporated": "inc", "corporation": "corp", "limited": "ltd", "pty": "ltd"}


def company_forms(name: str) -> frozenset[str]:
    """The legal forms a name ends with: "Nova GmbH & Co. KG" -> {"gmbh", "kg"}, "Nova" -> {}.

    "Co" counts only when it stands alone: "Nova Co., Ltd." -> {"ltd"}, "Nova & Co" -> {"co"}.
    """
    forms = frozenset(_SAME_FORM.get(w, w) for w in _split_name(name)[1])
    return forms - {"co"} or forms


def different_forms(names) -> bool:
    """True for "Nova AG" and "Nova Inc". False for "Nova Inc" and plain "Nova"."""
    return len({company_forms(n) for n in names} - {frozenset()}) > 1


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

    same_name = [c["name"] for c in scored if c["score"] >= AUTO_MATCH_THRESHOLD
                 and normalize_name(c["name"]) == normalize_name(best["name"])]
    # "Nova AG" and "Nova Inc" are two legal companies, so that is never sure.
    if best["score"] >= AUTO_MATCH_THRESHOLD and not different_forms([name, *same_name]):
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
