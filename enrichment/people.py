"""Discover candidates from public passages, then verify them before merging."""

import re
from collections import defaultdict
from urllib.parse import urlsplit

from .browser import Source, company_host
from .evidence import EXCLUDED, ROLE, associated_statement, normalized
from .semantics import statements
from .identity import company_token
from .models import CompanyIdentity, Evidence, Leader
from .search import TRACKING, cross_source_evidence, is_linkedin, root_host


NAME_WORD = r"[A-ZÀ-ÖØ-Þ][^\W\d_]+(?:[’'–-][^\W\d_]+)*"
NAME = rf"{NAME_WORD}(?:\s+{NAME_WORD}){{1,3}}"
TITLE = re.compile(rf"^(?:@\S+\s*[•·|]\s*)?(?:former\s+)?(?P<title>{ROLE})\b", re.I)
FOUNDER_LIST = re.compile(r"^(?:our|the) founders\s*[:–—-]?\s+", re.I)
NON_PERSON = re.compile(r"\b(?:founders?|leadership|ceo|cto|cfo|head|chief|team|company|linkedin|about|"
                        r"from|former|meet|our|president|director|officer|experience)\b", re.I)


def clean_line(text: str) -> str:
    return normalized(text).strip(" #*–—|\t")


def discovered_leaders(sources: list[Source], domain: str, identity: CompanyIdentity
                       ) -> tuple[list[Leader], list[dict]]:
    brand = company_token(domain, identity)
    explicit_name = (
        re.compile(rf"^(?P<name>{NAME})(?=\s*(?:[,–—:]|(?i:\s+(?:is|was|serves|co[- ]?founded|founded|started)\b)))"),
        re.compile(rf"(?i:{brand}(?:[’']s)?\s+{ROLE})\s+(?P<name>{NAME})"),
    )
    groups = (
        re.compile(rf"^(?i:{brand}(?:[’']s)\s+(?:founding team|founders|co-founders)\s+(?:is|are)\s+)"),
        FOUNDER_LIST,
    )
    company_roster = re.compile(rf"(?i:{brand}(?:[’']s)?\s+(?:founders|founding team))")
    roster_statement = re.compile(r"\b(?:co[- ]?)?founders\s+(?:are|were|include)\s+", re.I)
    proposals: dict[str, list[tuple[Leader, str]]] = defaultdict(list)
    trace = []

    def add(source, name, quote, section, method, *, roster=False, hint=None):
        if len(trace) >= 50 or not re.fullmatch(NAME, name) or NON_PERSON.search(name):
            return
        if re.fullmatch(brand, name, re.I) or EXCLUDED.search(section + " " + quote):
            return
        evidence = Evidence(source_url=source.url, quote=quote[:800], section=section or None,
                            source_type=source.source_type, publisher=source.publisher or root_host(source.url))
        official = source.source_type == "website"
        candidate = associated_statement(evidence, name, domain, official, identity, hint)
        if not candidate and "\n" in quote:
            # The original name and employer/title were on adjacent rows.
            candidate = associated_statement(evidence.model_copy(update={"quote": normalized(quote)}),
                                             name, domain, False, identity, hint)
        if roster:
            candidate = "founder", quote
        trace.append({"name": name, "method": method, "source_url": source.url, "quote": evidence.quote,
                      "reason": "Local association found; checking provenance" if candidate else
                      "Passage does not tie this person to the target company"})
        if not candidate:
            return
        relation, _ = candidate
        proposals[name.casefold()].append((Leader(name=name, role=hint, relationship=relation,
                                                evidence=evidence), method))

    for source in sources:
        if is_linkedin(source.url) or TRACKING.search(urlsplit(source.url).path):
            continue
        official = source.source_type == "website"
        method = "first_party_page" if official else "indexed_leadership"
        if official:
            # Company-authored announcements can explicitly name their own
            # executives. The same wording on a third-party page cannot.
            own_executive = re.compile(rf"^(?i:our\s+(?P<role>{ROLE})\s*,?\s+)(?P<name>{NAME})(?=[,.]|$)")
            for profile in source.profiles:
                if profile.get("person") and profile.get("role"):
                    role = TITLE.match(profile["role"])
                    if role:
                        add(source, profile["person"], f'{profile["person"]}\n{profile["role"]}',
                            profile.get("section", ""), "first_party_card", hint=role["title"])
        lines = source.text.splitlines()[:450]
        for index, raw in enumerate(lines):
            if len(trace) >= 50:
                break
            section = source.sections[index] if index < len(source.sections) else ""
            if EXCLUDED.search(section):
                continue
            line = clean_line(raw).lstrip("- ")
            if official:
                for statement in statements(line):
                    match = own_executive.match(statement)
                    if match and not re.search(r'''["“”]|\b(?:not|former|past|would|could|may)\b''', statement, re.I):
                        evidence = Evidence(source_url=source.url, quote=statement[:800], section=section or None,
                                            publisher=source.publisher or root_host(source.url))
                        if not EXCLUDED.search(line) and not NON_PERSON.search(match["name"]):
                            person = Leader(name=match["name"], role=match["role"], relationship="current",
                                            evidence=evidence)
                            proposals[person.name.casefold()].append((person, method))
            for pattern in explicit_name:
                for match in pattern.finditer(line):
                    if re.search(ROLE, line, re.I) or re.search(r"\b(?:co[- ]?founded|founded|started)\b", line, re.I):
                        add(source, match["name"], line, section, method)
            if index + 1 < len(lines) and re.fullmatch(NAME, line):
                adjacent = clean_line(lines[index + 1])
                next_section = source.sections[index + 1] if index + 1 < len(source.sections) else ""
                if section == next_section and (role := TITLE.match(adjacent)):
                    add(source, line, f"{line}\n{adjacent}", section, method, hint=role["title"])
            for pattern_index, pattern in enumerate((*groups, roster_statement)):
                matched = pattern.match(line) if pattern_index < 2 else pattern.search(line)
                if (not matched or (pattern_index == 1 and not official)
                        or (pattern_index == 2 and not company_roster.search(source.title))):
                    continue
                if re.search(r"\b(?:not|rumou?red|possible|reportedly)\b", line, re.I):
                    continue
                roster_text = re.split(r",\s+as\s+(?:stated|reported|listed|described)\b",
                                       line[matched.end():], maxsplit=1, flags=re.I)[0]
                names = re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", roster_text.rstrip("."))
                names = [re.sub(r"\s*\((?:CEO|CTO|COO|CFO)\)$", "", name, flags=re.I) for name in names]
                if 1 <= len(names) <= 6 and all(re.fullmatch(NAME, name) for name in names):
                    for name in names:
                        quote = f"{source.title}\n{line}" if pattern_index == 2 else line
                        add(source, name, quote, section, method, roster=True)

    verified = []
    for alternatives in proposals.values():
        alternatives.sort(key=lambda pair: pair[0].evidence.source_type != "website")
        for person, method in alternatives:
            support = cross_source_evidence(person, sources, domain, identity)
            if support is None:
                own = person.evidence
                own_words = set(own.quote.casefold().split())
                for other, _ in alternatives:
                    words = set(other.evidence.quote.casefold().split())
                    if (other.relationship == person.relationship and other.evidence.publisher != own.publisher
                            and len(words & own_words) / max(1, min(len(words), len(own_words))) < .9):
                        support = [other.evidence]
                        break
            trace.append({"name": person.name, "method": method, "source_url": person.evidence.source_url,
                          "reason": "Association verified" if support is not None else
                          "No distinct publisher corroborated the association",
                          "corroboration": [e.source_url for e in support or []]})
            if support is not None:
                person.corroboration = support
                verified.append(person)
                break
        if len(verified) >= 8:
            break
    return verified, trace[:100]


def official_people_pages(sources: list[Source], domain: str) -> list[str]:
    pages = []
    for source in sources:
        if source.source_type == "website":
            pages.extend(source.person_links)
        elif company_host(urlsplit(source.url).hostname) == domain:
            if re.search(r"\b(?:about|team|leadership|founders?|people)\b",
                         urlsplit(source.url).path.replace("-", " ") + " " + source.title, re.I) or (
                re.search(r"\b(?:founder|CEO|CTO|CFO)\b", source.text, re.I)
                and re.search(rf"\b(?:at|of|@)\s*{company_token(domain)}|\bour\s+(?:CEO|CTO|CFO)\b", source.text, re.I)
            ):
                pages.append(source.url)
    return list(dict.fromkeys(pages))
