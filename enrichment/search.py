import asyncio
import re
from time import monotonic
from urllib.parse import urljoin, urlsplit

import httpx

from .browser import Source, canonical_linkedin_url, company_host, is_public_host
from .evidence import EXCLUDED, ROLE, association, mentions, normalized, site_profile_candidates
from .identity import company_token
from .models import Attempt, CompanyIdentity, Evidence, Leader, Profile, Usage


SEARCH_CALLS = 3
SEARCH_RESULTS = 4
SEARCH_PRICE = {"per_credit": 0.008, "currency": "USD", "basis": "Tavily pay-as-you-go",
                "source": "https://docs.tavily.com/documentation/api-credits", "checked": "2026-12-18"}


class SearchError(RuntimeError):
    def __init__(self, message: str, *, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


def safe_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        return (parsed.scheme == "https" and bool(parsed.hostname) and parsed.username is None
                and parsed.port in (None, 443) and "\\" not in value)
    except ValueError:
        return False


TRACKING = re.compile(r"/(?:redirect|out|go|external_clicks)(?:/|$)|/event_tracking/", re.I)


async def canonical_search_url(client: httpx.AsyncClient, url: str) -> str | None:
    """Resolve a public tracking hop without fetching a page or forwarding a key."""
    latest = url
    try:
        async with asyncio.timeout(3):
            for _ in range(3):
                if not safe_url(latest) or not await is_public_host(urlsplit(latest).hostname):
                    return None
                response = await client.head(latest, follow_redirects=False, timeout=1.5)
                if response.status_code in {301, 302, 303, 307, 308} and response.headers.get("location"):
                    latest = urljoin(latest, response.headers["location"])
                elif response.is_success and not TRACKING.search(urlsplit(latest).path):
                    return latest
                else:
                    return None
    except (TimeoutError, httpx.RequestError):
        return None
    return None


async def search(client: httpx.AsyncClient, key: str, query: str, usage: Usage,
                 *, retry: bool = False) -> list[Source]:
    if sum(attempt.provider == "tavily" for attempt in usage.attempts) >= SEARCH_CALLS:
        raise SearchError("Search call budget reached.")
    attempt = Attempt(provider="tavily", retry=retry)
    usage.attempts.append(attempt)
    started = monotonic()
    try:
        response = await client.post(
            "https://api.tavily.com/search", headers={"Authorization": f"Bearer {key}"},
            json={"query": query, "search_depth": "basic", "max_results": SEARCH_RESULTS,
                  "include_answer": False, "include_raw_content": False,
                  "auto_parameters": False, "include_usage": True},
        )
        attempt.status = f"HTTP {response.status_code}"
        try:
            data = response.json()
        except ValueError:
            data = {}
        if isinstance(data, dict):
            reported = data.get("usage")
            credits = reported.get("credits") if isinstance(reported, dict) else None
            if type(credits) in {float, int} and credits >= 0:
                attempt.search_credits = credits
        if response.is_error:
            delay = None
            if response.status_code in {408, 429, 500, 502, 503, 504}:
                try:
                    wait = float(response.headers.get("retry-after", "inf" if response.status_code == 429 else "1"))
                    delay = wait if 0 <= wait <= 5 else None
                except ValueError:
                    pass
            raise SearchError(f"Tavily returned HTTP {response.status_code}.", retry_after=delay)
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            raise SearchError("Tavily returned an unreadable response.")
        sources = []
        tried_tracking = False
        for result in data["results"][:SEARCH_RESULTS]:
            if not isinstance(result, dict):
                continue
            url, title, snippet = (result.get(key, "") for key in ("url", "title", "content"))
            if not all(isinstance(item, str) for item in (url, title, snippet)) or not safe_url(url) or not snippet:
                continue
            original = None
            if TRACKING.search(urlsplit(url).path):
                original = url
                if not tried_tracking:
                    tried_tracking = True
                    url = await canonical_search_url(client, url) or url
            lines = [part for row in snippet[:950].splitlines()
                     for part in re.split(r"(?<=[.!?])\s+", normalized(row)) if part]
            sources.append(Source(url, title[:180], "\n".join([title[:180], *lines]), [], [],
                                  source_type="search", original_url=original,
                                  publisher=None if TRACKING.search(urlsplit(url).path) else root_host(url)))
        return sources
    except httpx.RequestError as exc:
        attempt.status = "timeout" if isinstance(exc, httpx.TimeoutException) else "connection error"
        raise SearchError("Could not complete the Tavily search.", retry_after=1) from exc
    finally:
        attempt.elapsed_seconds = round(monotonic() - started, 3)
        if attempt.status == "started":
            attempt.status = "interrupted"


def is_linkedin(url: str) -> bool:
    return canonical_linkedin_url(url) is not None


def root_host(url: str) -> str:
    labels = company_host(urlsplit(url).hostname).split(".")
    suffix = ".".join(labels[-2:])
    return ".".join(labels[-3:]) if suffix in {"co.uk", "com.au", "co.in", "co.nz", "com.br"} else suffix


def cross_source_evidence(leader: Leader, sources: list[Source], domain: str,
                          identity: CompanyIdentity | None = None) -> list[Evidence] | None:
    if leader.evidence.source_type == "website" or root_host(leader.evidence.source_url) == domain:
        return []
    original = leader.evidence.publisher or root_host(leader.evidence.source_url)
    if is_linkedin(leader.evidence.source_url) or TRACKING.search(urlsplit(leader.evidence.source_url).path):
        return None
    for source in sorted(sources, key=lambda item: item.source_type != "website"):
        publisher = source.publisher or root_host(source.url)
        if publisher == original or is_linkedin(source.url) or TRACKING.search(urlsplit(source.url).path):
            continue
        for line in source.text.splitlines():
            first = set(re.findall(r"\w+", leader.evidence.quote.casefold()))
            second = set(re.findall(r"\w+", line.casefold()))
            if min(len(first), len(second)) >= 12 and len(first & second) / min(len(first), len(second)) >= 0.9:
                continue
            evidence = Evidence(source_url=source.url, quote=line, source_type=source.source_type,
                                publisher=publisher, original_url=source.original_url)
            relation = association(evidence, leader.name, domain, source.source_type == "website", identity, leader.role)
            if relation and (
                relation == leader.relationship
                or {relation, leader.relationship} <= {"current", "unspecified"}
            ):
                return [evidence]
    return None


def unique_profile(leader: Leader, sources: list[Source], domain: str,
                   identity: CompanyIdentity | None = None) -> Profile | None:
    return resolve_profile(leader, sources, domain, identity)[0]


def resolve_profile(leader: Leader, sources: list[Source], domain: str,
                    identity: CompanyIdentity | None = None) -> tuple[Profile | None, str, list[dict]]:
    direct = site_profile_candidates(leader.name, sources, domain, identity)
    indexed: dict[str, Profile] = {}
    blocked: set[str] = set()
    trace = [{"url": url, "method": "first_party_link", "reason": "Named outbound link",
              "source_url": profile.source_url} for url, profile in direct.items()]
    entity = company_token(domain, identity)
    full_name = re.escape(leader.name)
    # Only accept index titles where the name is the profile heading, rather
    # than a mention in someone else's title or an inferred slug.
    title_name = re.compile(rf"^{full_name}(?:\s*[,|·–—-]|\s*$)", re.I)
    employer_label = re.compile(rf"\b(?:experience|employer|company)\s*:\s*{entity}(?=\s*[|·•;,]|\s*$)", re.I)
    headline_employer = re.compile(
        rf"^(?:Headline:\s*)?(?:{full_name}\s*[-–—]\s*)?{ROLE}\b\s+@\s+{entity}"
        r"(?=\s*[.|·•;,]|\s*$)", re.I,
    )
    foreign_title = re.compile(rf"\b(?:{ROLE}\s+(?:at|for|@)|(?:ceo|cto|cfo|coo|founder)\s+of)"
                               rf"\s+(?!{entity})[\w.-]+", re.I)
    for source in sources:
        url = canonical_linkedin_url(source.url)
        if not url:
            continue
        method = "indexed_profile"
        reason = "Index title does not identify this exact person"
        if title_name.match(normalized(source.title)):
            employer_conflict = foreign_title.search(normalized(source.title)) or any(
                mentions(line, leader.name) and foreign_title.search(line)
                and not association(Evidence(source_url=source.url, quote=line, source_type="search"),
                                    leader.name, domain, False, identity, leader.role)
                for line in source.text.splitlines()[1:]
            )
            if employer_conflict:
                blocked.add(url)
                reason = "Index evidence attributes the person to a different employer"
            else:
                reason = "Index names the person but lacks verified company linkage"
                for line in source.text.splitlines():
                    evidence = Evidence(source_url=source.url, quote=line, source_type="search",
                                        publisher=source.publisher or root_host(source.url))
                    if association(evidence, leader.name, domain, False, identity, leader.role) or (
                        (employer_label.search(line) or headline_employer.search(line)) and not EXCLUDED.search(line)
                    ):
                        supporting = [leader.evidence] if not mentions(line, leader.name) else []
                        method = "public_evidence_chain" if supporting else "indexed_profile"
                        indexed[url] = Profile(url=url, source_url=source.url, evidence=evidence,
                                               method=method, corroboration=supporting)
                        reason = "Exact indexed identity with company evidence"
                        break
                if url not in indexed:
                    for independent in sources:
                        if is_linkedin(independent.url) or TRACKING.search(urlsplit(independent.url).path):
                            continue
                        for line in independent.text.splitlines():
                            links = [canonical_linkedin_url(link.rstrip(".,);]"))
                                     for link in re.findall(r"https?://[^\s<>]+", line)]
                            if url not in links or not mentions(line, leader.name):
                                continue
                            support = Evidence(source_url=independent.url, quote=line, source_type=independent.source_type,
                                               publisher=independent.publisher)
                            if not association(support, leader.name, domain, False, identity, leader.role):
                                continue
                            indexed[url] = Profile(url=url, source_url=source.url,
                                                   evidence=Evidence(source_url=source.url, quote=source.title,
                                                                     source_type="search", publisher=root_host(source.url)),
                                                   method="public_evidence_chain", corroboration=[support])
                            method = "public_evidence_chain"
                            reason = "Independent explicit link and employer corroborate exact index heading"
                            break
                        if url in indexed:
                            break
        trace.append({"url": url, "method": method, "reason": reason, "source_url": source.url,
                      "title": source.title[:180],
                      "indexed_passage": "\n".join(source.text.splitlines()[:5])[:500]})
    # First-party outbound links take precedence over search. Competing links
    # of the same evidence tier remain unresolved.
    matches = direct or {url: profile for url, profile in indexed.items() if url not in blocked}
    if len(matches) == 1:
        return next(iter(matches.values())), "verified", trace[:20]
    return None, "ambiguous" if len(matches) > 1 else "insufficient_evidence", trace[:20]
