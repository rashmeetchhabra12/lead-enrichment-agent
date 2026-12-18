"""Conservative checks for explicit conflicts in an otherwise lexical verifier."""

import re

from .identity import company_token
from .models import CompanyIdentity


NEGATION = re.compile(
    r"\b(?:not(?!\s+only\b)|never|cannot|can't|doesn't|don't|isn't|aren't|no longer|"
    r"no\s+(?:\w+[ -]){1,5}required|without\s+requiring)\b", re.I,
)
MODAL = re.compile(
    r"\b(?:(?:may|might|could)\s+[a-z]+|planned|plans? to|aims? to|designed to|coming soon|roadmap|subject to|in beta)\b",
    re.I,
)
SUBJECT = re.compile(
    r"^\s*(?P<name>[A-Z][\w.-]*(?:\s+[A-Z][\w.-]*){0,3})\s+"
    r"(?:(?:does not|doesn't|will|may|might|can)\s+(?:provide|offer|build|sell|deliver|support|help|include)|"
    r"provides|offers|builds|sells|delivers|supports|helps|includes|is (?:an?|the))\b"
)
COMMON_SUBJECTS = {"it", "we", "they", "this", "the", "our", "each", "every"}
OPPOSITES = (("enabled", "disabled"), ("required", "optional"), ("included", "excluded"),
             ("available", "unavailable"), ("free", "paid"))
RESTRICTION = re.compile(r"\b(?:only|exclusively)\s+(?:on|for|in|with|when)\s+([^.;,\n]+)", re.I)
DENIED_ACTION = re.compile(
    r"\b(?:cannot|can't|doesn't|don't|do not|does not|will not|won't)\s+([a-z]+)\b", re.I,
)
SPEAKER = r"[A-Z][\w.-]*(?:\s+[A-Z][\w.-]*){1,3}\s+(?:of|at|from)\s+(?P<company>[\w.-]+(?:\s+[\w.-]+){0,5}?)"
ATTRIBUTED_QUOTE = (
    re.compile(rf'^{SPEAKER}\s+(?:said|says|wrote)[:,]\s*["“](?P<quote>.+?)["”]$'),
    re.compile(rf'^["“](?P<quote>.+?)[,;]["”]\s+(?:said|says|wrote)\s+{SPEAKER}[.!?]?$'),
)


def statements(text: str) -> list[str]:
    return [part.strip() for part in re.split(
        r"(?<=[.!?;])\s+|\n+|\s+\b(?:but|whereas)\b\s+|,\s+and\s+(?=(?:does not|do not|cannot|will not)\b)",
        text,
    ) if part.strip()]


def _state(text: str, word: str) -> bool:
    return bool(re.search(rf"\b{word}\b", text, re.I))


def explicit_conflict(claim: str, lines: list[str], domain: str, identity: CompanyIdentity | None,
                      tokens, feature_label: str | None = None) -> tuple[str | None, list[str]]:
    """Return the rejection and the lines that may contribute lexical support."""
    entity = re.compile(company_token(domain, identity), re.I)

    def company_matches(name: str) -> bool:
        return bool(entity.fullmatch(name))

    def foreign(subject) -> bool:
        if not subject:
            return False
        name = subject["name"]
        if feature_label and name.casefold().endswith(" " + feature_label.casefold()):
            name = name[:-len(feature_label) - 1]
        return name.casefold() not in COMMON_SUBJECTS and not company_matches(name)

    subject = SUBJECT.match(claim)
    if foreign(subject):
        return "The proposed claim names a different company.", []
    target_lines = []
    for line in lines:
        attribution = next((match for pattern in ATTRIBUTED_QUOTE if (match := pattern.fullmatch(line))), None)
        if attribution:
            if not company_matches(attribution["company"]):
                continue
            line = attribution["quote"]
        subject = SUBJECT.match(line)
        if foreign(subject):
            continue
        target_lines.append(line)
    if not target_lines:
        return "The cited offering is attributed to a different company.", []
    claim_tokens = tokens(claim)
    relevant = [line for line in target_lines if len(claim_tokens & tokens(line)) >= min(2, len(claim_tokens))]
    supporting = []
    conflicts = []
    affirmative = [line for line in relevant if not NEGATION.search(line)
                   and len(tokens(line) & claim_tokens) >= max(3, len(claim_tokens) * 0.55)]
    for line in relevant:
        negative = NEGATION.search(line)
        if bool(NEGATION.search(claim)) != bool(negative):
            denied = DENIED_ACTION.search(line)
            if negative and affirmative:
                predicate = line[negative.end():]
                if not denied:
                    predicate = re.split(r"\s+(?:unlike|like)\s+", predicate, maxsplit=1, flags=re.I)[0]
                if not (tokens(predicate) & claim_tokens):
                    continue
                if denied and not (tokens(denied[1]) & claim_tokens):
                    continue
            conflicts.append("The citation and claim disagree on negation.")
        elif any((_state(claim, a) and _state(line, b)) or (_state(claim, b) and _state(line, a))
                 for a, b in OPPOSITES):
            conflicts.append("The citation states an opposing qualifier.")
        elif MODAL.search(line) and not MODAL.search(claim):
            conflicts.append("The citation qualifies the claim as uncertain, conditional, or planned.")
        elif (limit := RESTRICTION.search(line)) and not (
            tokens(limit[1]) and tokens(limit[1]) <= claim_tokens
        ):
            conflicts.append("The claim omits a restriction stated in the citation.")
        else:
            supporting.append(line)
    if conflicts:
        return conflicts[0], supporting
    if _state(claim, "by default") and not any(_state(line, "by default") for line in supporting):
        return "The citation does not establish default behavior.", supporting
    # List fragments without a named subject still supply context, such as a
    # product heading followed by a feature list. Foreign-subject lines stay out.
    return None, target_lines
