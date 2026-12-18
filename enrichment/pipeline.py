import asyncio
import hashlib
import json
import logging
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from typing import Callable, Iterable
from urllib.parse import urljoin, urlsplit
from uuid import uuid4

import httpx
from dotenv import load_dotenv
from playwright.async_api import Error as PlaywrightError, async_playwright

from .browser import CrawlError, Source, company_host, homepage_url, localized_path, pagination_query, read_source, site_context
from .evidence import (
    distinct_capabilities, extractive_overview, merge_audiences, product_rank,
    score, site_audiences, site_contacts,
)
from .extraction import (
    MAX_GROQ_CALLS, MAX_GROQ_RETRIES, MAX_OUTPUT_TOKENS, MAX_RESERVED_TOKENS,
    ConfigurationError, ExtractionError, create_client, extract, pricing,
)
from .models import Action, Company, DomainResult, Overview, OverviewFragment, RunResult, Usage
from .identity import company_identity
from .people import discovered_leaders, official_people_pages
from .search import SEARCH_CALLS, SEARCH_PRICE, SEARCH_RESULTS, SearchError, resolve_profile, search


ROOT = Path(__file__).resolve().parent.parent
RUN_DIR = ROOT / ".runs"
DOMAIN_SECONDS = 180
PAGE_ATTEMPTS = 8
PAGE_RETRIES = 2
PAGINATION_PAGES = 2
GUESSED_PATHS = 2
INITIAL_PAGES = 4
EXTRACTION_PASSES = 2
log = logging.getLogger(__name__)
ROSTER_PATH = re.compile(r"leadership|\b(?:team|board|people)\b|founders?", re.I)
TOPICS = {
    "leadership": re.compile(r"leadership|\b(?:team|board|people|about)\b|founders?|company|who we are", re.I),
    "contacts": re.compile(r"contact|sales|support", re.I),
    "audience": re.compile(r"pricing|plans|customers|solutions|use cases", re.I),
    "overview": re.compile(r"product|platform|features|about|company", re.I),
}
FALLBACK = {"leadership": "/team", "contacts": "/contact", "audience": "/pricing", "overview": "/about"}
PRICING_PATH = re.compile(r"(?:^|/)(?:pricing|plans)(?:/|$)", re.I)
BUDGETS = {
    "seconds_per_domain": DOMAIN_SECONDS, "page_attempts": PAGE_ATTEMPTS, "page_retries": PAGE_RETRIES,
    "initial_pages": INITIAL_PAGES, "extraction_passes": EXTRACTION_PASSES,
    "guessed_paths": GUESSED_PATHS,
    "pagination_pages": PAGINATION_PAGES,
    "groq_calls": MAX_GROQ_CALLS, "groq_retries": MAX_GROQ_RETRIES,
    "reserved_groq_tokens": MAX_RESERVED_TOKENS, "max_output_tokens_per_groq_call": MAX_OUTPUT_TOKENS,
    "tavily_calls": SEARCH_CALLS, "tavily_results_per_call": SEARCH_RESULTS,
    "tavily_retries": 1,
}


def now() -> datetime:
    return datetime.now(UTC)


def log_action(result: DomainResult, kind: str, target: str, reason: str, outcome: str) -> None:
    result.actions.append(Action(kind=kind, target=target, reason=reason, outcome=outcome))


def canonical_page(url: str) -> str:
    parts = urlsplit(url)
    query = pagination_query(parts.query)
    return f"{company_host(parts.hostname)}{parts.path.rstrip('/')}" + (f"?{query}" if query else "")


def choose_page(
    home: str, links: list[str], attempted: set[str], topics: list[str], *, allow_guess: bool = True,
    labels: dict[str, str] | None = None,
) -> tuple[str, str] | None:
    pricing_visited = any(PRICING_PATH.search(path) for path in attempted)
    def contact_rank(link: str) -> int:
        leaf = urlsplit(link).path.rstrip("/").rsplit("/", 1)[-1].replace("-", " ").casefold()
        label = (labels or {}).get(link, "").strip().casefold()
        if leaf in {"contact", "contact us", "contact information"} or label in {"contact", "contact us", "contact information"}:
            return 0
        return 1

    for topic in topics:
        def description(link: str) -> str:
            leaf = urlsplit(link).path.rstrip("/").rsplit("/", 1)[-1]
            return f"{leaf.replace('-', ' ')} {(labels or {}).get(link, '')}"

        candidates = sorted(links, key=lambda link: not ROSTER_PATH.search(description(link))) if topic == "leadership" else links
        if topic == "contacts":
            candidates = sorted(links, key=contact_rank)
        for link in candidates:
            path = urlsplit(link).path
            segments = path.strip("/").casefold().split("/")
            if localized_path(link, home):
                continue
            if topic != "contacts" and {"legal", "privacy", "terms", "policies"} & set(segments):
                continue
            if topic == "audience" and pricing_visited and (
                PRICING_PATH.search(path) or {"price", "pricing", "plans"} & set(re.split(r"[-_/]", path))
            ):
                continue
            if TOPICS[topic].search(description(link)) and canonical_page(link) not in attempted:
                return link, topic
    for topic in topics if allow_guess else ():
        if topic == "audience" and pricing_visited:
            continue
        fallback = urljoin(home, FALLBACK[topic])
        if canonical_page(fallback) not in attempted:
            return fallback, topic
    return None


def duplicates(source: Source, previous: Source) -> bool:
    if source.source_type != previous.source_type or source.source_type != "website":
        return False
    if set(source.emails) - set(previous.emails) or (
        {entry["url"] for entry in source.profiles} - {entry["url"] for entry in previous.profiles}
    ):
        return False
    lines = {line.casefold() for line in source.text.splitlines() if line.strip()}
    earlier = {line.casefold() for line in previous.text.splitlines() if line.strip()}
    return bool(lines and (lines == earlier or (
        len(lines) >= 18 and len(lines & earlier) / len(lines | earlier) >= 0.9
        and not any(re.search(r"\b(for|founder|leadership|contact|developers?)\b", line) for line in lines - earlier)
    )))


def unresolved_warnings(company: Company) -> list[str]:
    warnings = []
    if not company.overview:
        warnings.append("A complete two-sentence overview could not be verified.")
    if not company.target_audience:
        warnings.append("A target audience could not be verified from the available evidence.")
    if not company.leadership:
        warnings.append("Company leadership could not be verified.")
    elif not any(person.relationship == "current" for person in company.leadership):
        warnings.append("Current leadership could not be verified.")
    return warnings


def missing_topics(company: Company) -> list[str]:
    gaps = []
    if not company.overview:
        gaps.append("overview")
    if not company.target_audience:
        gaps.append("audience")
    if not company.leadership or not any(person.relationship == "current" for person in company.leadership):
        gaps.append("leadership")
    if not company.contacts:
        gaps.append("contacts")
    return gaps


def merge_company(existing: Company, update: Company) -> None:
    if update.identity and (not existing.identity or len(update.identity.evidence) >= len(existing.identity.evidence)):
        existing.identity = update.identity
    def fragments(company: Company) -> dict:
        if company.overview:
            return {"product": company.overview.product, "capabilities": company.overview.capabilities}
        return {item.kind: item.claim for item in company.overview_fragments}

    old, new = fragments(existing), fragments(update)
    candidates = sorted(
        (claim for claim in (old.get("product"), new.get("product")) if claim),
        key=product_rank, reverse=True,
    )
    capabilities = [claim for claim in (old.get("capabilities"), new.get("capabilities")) if claim]
    pair = next(
        ((product, detail) for product in candidates for detail in capabilities
         if distinct_capabilities(product, detail)), None,
    )
    if pair:
        product, detail = pair
        existing.overview = Overview(product=product, capabilities=detail, text=f"{product.text} {detail.text}")
        existing.overview_fragments = []
    elif candidates or capabilities:
        kind, claim = ("product", candidates[0]) if candidates else ("capabilities", capabilities[0])
        existing.overview = None
        existing.overview_fragments = [OverviewFragment(kind=kind, claim=claim)]
    existing.audience_segments = merge_audiences(
        existing.audience_segments, update.audience_segments,
        [item for item in (existing.target_audience, update.target_audience) if item],
    )
    existing.target_audience = next(iter(existing.audience_segments), None)
    contacts = {contact.email: contact for contact in update.contacts}
    contacts.update({contact.email: contact for contact in existing.contacts
                     if contact.email not in contacts or contact.purpose})
    existing.contacts = list(contacts.values())
    people = {person.name.casefold(): person for person in existing.leadership}
    priority = {"current": 4, "former": 3, "founder": 2, "unspecified": 1}
    for person in update.leadership:
        key = person.name.casefold()
        previous = people.get(key)
        if previous is None:
            people[key] = person
        elif (person.evidence.source_type == "website", priority[person.relationship], bool(person.role)) > (
            previous.evidence.source_type == "website", priority[previous.relationship], bool(previous.role)
        ):
            person.linkedin = person.linkedin or previous.linkedin
            if previous.evidence != person.evidence:
                person.corroboration = [*person.corroboration, previous.evidence, *previous.corroboration]
            people[key] = person
        else:
            previous.linkedin = previous.linkedin or person.linkedin
            if person.evidence != previous.evidence and person.evidence not in previous.corroboration:
                previous.corroboration.append(person.evidence)
    existing.leadership = list(people.values())


def save_run(run: RunResult, directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{run.run_id}.json"
    temporary = directory / f"{run.run_id}.tmp"
    temporary.write_text(run.model_dump_json(indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def source_fingerprint() -> str:
    paths = [*ROOT.joinpath("enrichment").glob("*.py"), *ROOT.joinpath("enrichment/static").glob("*"),
             ROOT / "requirements.txt"]
    digest = hashlib.sha256()
    for path in sorted(path for path in paths if path.is_file()):
        digest.update(path.relative_to(ROOT).as_posix().encode() + b"\0"
                      + path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return digest.hexdigest()


def save_diagnostics(run_id: str, directory: Path, details: dict) -> None:
    secrets = tuple(filter(None, (os.getenv("GROQ_API_KEY", "").strip(), os.getenv("TAVILY_API_KEY", "").strip())))

    def scrub(value, key=""):
        if isinstance(value, str):
            if key in {"url", "source_url", "original_url"}:
                parsed = urlsplit(value)
                value = parsed._replace(netloc=parsed.netloc.rsplit("@", 1)[-1], query="", fragment="").geturl()
            for secret in secrets:
                value = value.replace(secret, "[redacted]")
            return value
        if isinstance(value, list):
            return [scrub(item) for item in value]
        if isinstance(value, dict):
            return {name: scrub(item, name) for name, item in value.items()}
        return value

    target = directory / f"{run_id}.diagnostics.json"
    temporary = target.with_suffix(".tmp")
    try:
        temporary.write_text(json.dumps(scrub(details), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(target)
    except (OSError, ValueError) as exc:
        log.warning("Could not save diagnostics for run %s (%s)", run_id, type(exc).__name__)


def merge_snapshot(company: Company) -> dict:
    overview = ({"product": company.overview.product, "capabilities": company.overview.capabilities}
                if company.overview else {fragment.kind: fragment.claim for fragment in company.overview_fragments})
    return {
        "overview": {key: {"text": claim.text, "source_url": claim.evidence.source_url}
                     for key, claim in overview.items()},
        "audience": [{"text": item.text, "source_url": item.evidence.source_url} for item in company.audience_segments],
        "leadership": {person.name.casefold(): {
            "name": person.name, "relationship": person.relationship, "role": person.role,
            "source_url": person.evidence.source_url,
        } for person in company.leadership},
    }


async def enrich_domain(
    browser, http: httpx.AsyncClient, client, model: str | None, search_key: str,
    result: DomainResult, home: str, *, crawl_only: bool, on_stage: Callable[[str], None] | None = None,
    diagnostics: dict | None = None,
) -> None:
    started = monotonic()
    deadline = started + DOMAIN_SECONDS
    result.started_at = now()
    sources: dict[tuple[str, str], Source] = {}
    links: list[str] = []
    labels: dict[str, str] = {}
    pagination: dict[str, tuple[str, str]] = {}
    attempted: set[str] = set()
    page_attempts = page_retries = extraction_passes = last_extracted_sources = guessed_paths = 0
    primary_home = home
    discovery_search_used = False
    if not crawl_only:
        result.company = Company()

    def collect(new: list[Source]) -> None:
        for source in new:
            links.extend(link for link in source.links if link not in links)
            labels.update(source.link_labels)
            key = (source.source_type, source.url)
            if key not in sources and not any(duplicates(source, previous) for previous in sources.values()):
                sources[key] = source
                result.sources.append(source.summary())
        if result.company is not None:
            result.company.identity = company_identity(result.domain, list(sources.values()))
            result.company.contacts = site_contacts(list(sources.values()), result.domain)

    async def visit(context, url: str, reason: str, topic: str | None = None) -> bool:
        nonlocal page_attempts, page_retries, primary_home
        attempted.add(canonical_page(url))
        while page_attempts < PAGE_ATTEMPTS:
            page_attempts += 1
            if on_stage:
                on_stage(f"Crawling company pages · attempt {page_attempts}")
            try:
                source = await read_source(context, url, result.domain)
                if url == home:
                    primary_home = source.url
                previous_count = len(sources)
                collect([source])
                attempted.add(canonical_page(source.url))
                retained = len(sources) > previous_count
                if retained and topic:
                    for continuation in source.next_pages:
                        pagination.setdefault(canonical_page(continuation), (continuation, topic))
                log_action(result, "page", url, reason, "retrieved" if retained else "duplicate content skipped")
                return retained
            except CrawlError as exc:
                log_action(result, "page", url, reason, str(exc))
                if not exc.retryable or page_retries >= PAGE_RETRIES or reason.startswith("Retry"):
                    result.limitations.append(f"{url} — {exc}")
                    break
                if page_attempts >= PAGE_ATTEMPTS:
                    result.limitations.append(f"{url} — page attempt budget exhausted after {exc}")
                    break
                page_retries += 1
                reason = f"Retry a transient page failure. {reason}"
                await asyncio.sleep(1)
        return False

    async def extract_pass(reason: str) -> None:
        nonlocal extraction_passes, last_extracted_sources
        if not sources or extraction_passes >= EXTRACTION_PASSES:
            return
        extraction_passes += 1
        if on_stage:
            on_stage(f"Extracting and checking evidence · pass {extraction_passes}")
        last_extracted_sources = len(sources)
        trace = {"pass_number": extraction_passes}
        if diagnostics is not None:
            diagnostics.setdefault("passes", []).append(trace)
        try:
            company, warnings = await extract(
                client, model, list(sources.values()), result.domain, result.usage, deadline,
                missing=missing_topics(result.company) if extraction_passes > 1 else None,
                reviews=result.claim_reviews, pass_number=extraction_passes,
                diagnostics=trace if diagnostics is not None else None,
            )
            before = merge_snapshot(result.company)
            proposed = merge_snapshot(company)
            merge_company(result.company, company)
            if diagnostics is not None:
                retained = merge_snapshot(result.company)
                trace["merge"] = {
                    "before": before, "candidates": proposed, "retained": retained,
                    "leadership_decisions": {
                        name: ("kept existing" if item == before["leadership"].get(name) else
                               "replaced existing" if name in before["leadership"] else "retained new")
                        for name, item in retained["leadership"].items()
                    },
                }
            log_action(result, "extract", model, reason, "validated fields merged")
            for warning in warnings:
                log_action(result, "review", model, f"Extraction pass {extraction_passes}.", warning)
        except ExtractionError as exc:
            trace["failure"] = str(exc)
            log_action(result, "extract", model, reason, str(exc))

    def next_page(topics: list[str]) -> tuple[str, str, str] | None:
        nonlocal guessed_paths
        choice = choose_page(primary_home, links, attempted, topics, allow_guess=False, labels=labels)
        if choice:
            return *choice, "Follow a discovered link"
        if len(attempted & pagination.keys()) < PAGINATION_PAGES:
            for key, (url, topic) in pagination.items():
                if topic in topics and key not in attempted:
                    return url, topic, "Follow explicit pagination"
        if guessed_paths >= GUESSED_PATHS:
            return None
        # A sales form can leave public email unresolved. Try the same-host
        # support page before spending the remaining fallback on more guesses.
        support = urljoin(primary_home, "/support")
        if ("contacts" in topics and any(re.search(r"/(?:sales|contact)(?:[-/]|$)", path) for path in attempted)
                and canonical_page(support) not in attempted):
            guessed_paths += 1
            return support, "contacts", "Try public support for an unresolved contact"
        # An organization page can still be reachable when the homepage is a
        # challenge or thin shell. Follow any roster link it reveals first.
        about = urljoin(primary_home, FALLBACK["overview"])
        if "leadership" in topics and not sources and canonical_page(about) not in attempted:
            guessed_paths += 1
            return about, "leadership", "Try a bounded fallback path"
        choice = choose_page(primary_home, links, attempted, topics, allow_guess=True, labels=labels)
        if choice:
            guessed_paths += 1
            return *choice, "Try a bounded fallback path"
        return None

    def recover_audience() -> None:
        previous = result.company.audience_segments
        candidates = site_audiences(list(sources.values()))
        if candidates:
            merge_company(result.company, Company(audience_segments=candidates))
            if result.company.audience_segments != previous:
                log_action(result, "audience", result.company.target_audience.evidence.source_url,
                           "Collect audience segments with their original scope.",
                           f"{len(result.company.audience_segments)} supported segment(s) retained")

    async def lookup(query: str, reason: str, *, allow_retry: bool = True) -> list[Source]:
        if on_stage:
            on_stage("Searching public sources")
        for retry in (False, True):
            try:
                found = await search(http, search_key, query, result.usage, retry=retry)
                collect(found)
                log_action(result, "search", query, reason, f"{len(found)} search records")
                return found
            except SearchError as exc:
                log_action(result, "search", query, reason, str(exc))
                totals = result.usage.totals
                if (not allow_retry or retry or exc.retry_after is None or totals["search_retries"]
                        or totals["search_calls"] >= SEARCH_CALLS
                        or deadline - monotonic() <= exc.retry_after + 1):
                    result.limitations.append(str(exc))
                    break
                await asyncio.sleep(exc.retry_after + 0.5)
                reason = f"Retry a transient search failure. {reason}"
        return []

    def recover_people() -> list[str]:
        candidates, trace = discovered_leaders(list(sources.values()), result.domain, result.company.identity)
        if diagnostics is not None:
            diagnostics["people_discovery"] = trace
        previous = {person.name.casefold() for person in result.company.leadership}
        if candidates:
            merge_company(result.company, Company(leadership=candidates))
        for person in candidates:
            if person.name.casefold() not in previous:
                log_action(result, "person discovery", person.name,
                           "Verify a public association independently of the model proposal.",
                           f"Verified from {person.evidence.source_url}")
        return list(dict.fromkeys(event["name"] for event in trace
                                  if event["reason"] == "No distinct publisher corroborated the association"))

    async def discover_with_search() -> None:
        nonlocal discovery_search_used
        if discovery_search_used or not search_key or any(p.relationship == "current" for p in result.company.leadership):
            return
        discovery_search_used = True
        name = result.company.identity.display_name if result.company.identity else result.domain
        await lookup(f'"{name}" "{result.domain}" founders executive leadership',
                     "Discover people and relevant first-party organization pages.",
                     allow_retry=False)
        uncorroborated = recover_people()
        if not result.company.leadership and uncorroborated and result.usage.totals["search_calls"] < SEARCH_CALLS - 1:
            names = " OR ".join(f'"{person}"' for person in uncorroborated[:2])
            await lookup(f'"{name}" ({names}) founder company biography',
                         "Look for distinct corroboration for named discovery candidates.",
                         allow_retry=False)
            recover_people()
        elif (result.company.leadership
              and not any(person.evidence.source_type == "website" for person in result.company.leadership)
              and not official_people_pages(list(sources.values()), result.domain)
              and result.usage.totals["search_calls"] < SEARCH_CALLS - 1):
            await lookup(f'site:{result.domain} "{name}" founder CEO leadership company news',
                         "Look for company-authored evidence before resolving profiles.", allow_retry=False)

    async def resolve_profiles() -> None:
        people = sorted(result.company.leadership, key=lambda p: (
            p.evidence.source_type != "website", p.relationship not in {"current", "founder"},
        ))
        profile_searches = set()
        indexed_results: list[Source] = []

        def evaluate(person):
            person.linkedin, person.linkedin_status, trace = resolve_profile(
                person, [*sources.values(), *indexed_results], result.domain, result.company.identity,
            )
            if diagnostics is not None:
                diagnostics.setdefault("profiles", {})[person.name] = {
                    "status": person.linkedin_status, "candidates": trace,
                    "verified_url": person.linkedin.url if person.linkedin else None,
                }

        def budget_available() -> bool:
            return result.usage.totals["search_calls"] < SEARCH_CALLS and monotonic() < deadline

        for reformulate in (False, True):
            for person in people:
                evaluate(person)
                if (not search_key or person.linkedin_status != "insufficient_evidence"
                        or not budget_available()):
                    continue
                if reformulate and person.name not in profile_searches:
                    continue
                identity = result.company.identity
                display_name = identity.display_name if identity else result.domain
                if reformulate:
                    alias = next((value for value in identity.aliases
                                  if value.casefold() != display_name.casefold()), display_name) if identity else display_name
                    detail = person.role or ("founder" if person.relationship == "founder" else "leadership")
                    query = f'"{person.name}" "{alias}" "{detail}" site:linkedin.com/in'
                else:
                    query = f'"{person.name}" "{display_name}" LinkedIn'
                    profile_searches.add(person.name)
                found = await lookup(query, "Reformulate a weak profile lookup once." if reformulate else
                                     "Find the exact person and company in public LinkedIn index evidence.",
                                     allow_retry=not reformulate and len(people) == 1
                                     and result.usage.totals["search_calls"] <= SEARCH_CALLS - 2)
                known = {(source.url, source.text) for source in indexed_results}
                indexed_results.extend(source for source in found if (source.url, source.text) not in known
                                       and sources.get((source.source_type, source.url)) is not source)
                evaluate(person)
        for person in people:
            evaluate(person)
            if search_key and person.linkedin_status == "insufficient_evidence" and (
                person.name not in profile_searches and not budget_available()
            ):
                person.linkedin_status = "budget_exhausted"
                if diagnostics is not None:
                    diagnostics["profiles"][person.name]["status"] = person.linkedin_status
            label = {
                "verified": f"Verified at {person.linkedin.url}" if person.linkedin else "",
                "ambiguous": "Ambiguous profiles",
                "insufficient_evidence": "Insufficient public evidence",
                "budget_exhausted": "Profile search budget exhausted",
            }
            log_action(result, "profile verification", person.name, "Resolve public links and indexed evidence.",
                       label[person.linkedin_status])

    try:
        async with asyncio.timeout(DOMAIN_SECONDS):
            try:
                async with site_context(browser, home) as context:
                    await visit(context, home, "Read the homepage and discover company links.")
                    initial_topics = ["leadership", "contacts", "audience", "overview"]
                    while page_attempts < INITIAL_PAGES and initial_topics:
                        choice = next_page(initial_topics)
                        if not choice:
                            break
                        url, topic, method = choice
                        await visit(context, url, f"{method} for early {topic} evidence.", topic)
                        nested = topic == "leadership" and not ROSTER_PATH.search(
                            f"{urlsplit(url).path.replace('-', ' ')} {labels.get(url, '')}"
                        ) and choose_page(primary_home, links, attempted, ["leadership"], allow_guess=False,
                                          labels=labels)
                        has_next = any(value == topic and key not in attempted
                                       for key, (_, value) in pagination.items())
                        if not has_next and (not nested or not ROSTER_PATH.search(
                            f"{urlsplit(nested[0]).path.replace('-', ' ')} {labels.get(nested[0], '')}"
                        )):
                            initial_topics.remove(topic)
                    if not crawl_only:
                        await extract_pass("Assess which fields are supported by the initial pages.")
                        recover_audience()
                        recover_people()
                        adaptive_limit = PAGE_ATTEMPTS - int(bool(search_key))
                        while page_attempts < adaptive_limit:
                            gaps = missing_topics(result.company)
                            if "contacts" in gaps:
                                gaps.remove("contacts")
                                gaps.insert(0, "contacts")
                            choice = next_page(gaps)
                            if not choice:
                                break
                            url, topic, method = choice
                            before = len(sources)
                            await visit(context, url, f"{method}. Reassess missing or incomplete {topic} evidence.", topic)
                            # Allow exploration of other gaps before spending the final extraction call.
                            if len(sources) > before and page_attempts >= INITIAL_PAGES + 2:
                                break
                        recover_people()
                        await discover_with_search()
                        for page in official_people_pages(list(sources.values()), result.domain):
                            if page_attempts >= PAGE_ATTEMPTS:
                                break
                            if canonical_page(page) not in attempted and (
                                not result.company.leadership or any(p.linkedin is None for p in result.company.leadership)
                            ):
                                await visit(context, page, "Follow a first-party organization or person link from discovery.")
                        recover_people()
            except (CrawlError, PlaywrightError) as exc:
                message = str(exc) if isinstance(exc, CrawlError) else "Chromium could not finish navigation."
                result.limitations.append(message)
                log_action(result, "page", home, "Open the company site.", message)

            if not crawl_only:
                await discover_with_search()
                if len(sources) > last_extracted_sources:
                    await extract_pass("Validate added pages and search corroboration against unresolved fields.")
                recover_audience()
                recover_people()
                await resolve_profiles()
                if not search_key and (not result.company.leadership or any(
                    not person.linkedin for person in result.company.leadership
                )):
                    result.limitations.append("Tavily search disabled because TAVILY_API_KEY is unset.")
                    log_action(result, "search", "Tavily", "Consider search for unresolved people or profiles.", "disabled")
    except TimeoutError:
        result.limitations.append("Domain time budget reached. Retained fields verified before the deadline.")
    finally:
        result.elapsed_seconds = round(monotonic() - started, 2)
        result.finished_at = now()
        result.limitations = list(dict.fromkeys(result.limitations))
        if result.company is not None:
            fallback = extractive_overview(result.company, list(sources.values()), result.domain)
            if fallback:
                result.company.overview = fallback
                result.company.overview_fragments = []
                log_action(result, "overview", result.domain,
                           "Complete the overview from a substantive first-party statement.", "retained")
            result.warnings = unresolved_warnings(result.company)
            if not result.company.overview or not result.company.target_audience or fallback:
                errors = [action.outcome for action in result.actions
                          if action.kind == "extract" and action.outcome != "validated fields merged"]
                if errors:
                    result.limitations.append(errors[-1])
            result.company.confidence = score(result.company, result.counts["pages"], result.limitations)
        has_facts = result.company and any((
            result.company.overview, result.company.overview_fragments, result.company.target_audience,
            result.company.contacts, result.company.leadership,
        ))
        if not sources:
            result.error = result.limitations[0] if result.limitations else "No usable sources were retrieved."
            result.status = "failed"
        elif not crawl_only and (not has_facts or missing_topics(result.company) or result.limitations):
            result.status = "partial"
        else:
            result.status = "completed"
        reason = "Domain time budget reached" if monotonic() >= deadline else (
            "Page attempt budget reached" if page_attempts >= PAGE_ATTEMPTS else "No further useful action within this run"
        )
        log_action(result, "stop", result.domain, reason, result.status)
        if diagnostics is not None and result.company is not None:
            diagnostics["final"] = merge_snapshot(result.company)


async def run(
    domains: Iterable[str], *, crawl_only: bool = False, run_directory: Path = RUN_DIR,
    on_progress: Callable[[dict], None] | None = None,
    on_result: Callable[[dict], None] | None = None,
) -> RunResult:
    load_dotenv(ROOT / ".env")
    search_key = "" if crawl_only else os.getenv("TAVILY_API_KEY", "").strip()
    results: list[DomainResult] = []
    targets: list[tuple[DomainResult, str]] = []
    seen: set[str] = set()
    for domain in domains:
        try:
            home = homepage_url(domain)
        except ValueError as exc:
            results.append(DomainResult(domain=domain, error=str(exc), status="failed",
                                        started_at=now(), finished_at=now(), elapsed_seconds=0))
            continue
        label = company_host(urlsplit(home).hostname)
        if label not in seen:
            seen.add(label)
            result = DomainResult(domain=label)
            results.append(result)
            targets.append((result, home))
    client, model = (None, None) if crawl_only or not targets else create_client()
    snapshot = RunResult(
        run_id=uuid4().hex, started_at=now(), mode="crawl" if crawl_only else "enrichment",
        search_enabled=bool(search_key), budgets=BUDGETS, results=results,
    )
    save_run(snapshot, run_directory)
    diagnostics = {"run_id": snapshot.run_id, "runtime_sha256": source_fingerprint(), "model": model,
                   "reasoning_effort": "low" if model and model.startswith("openai/gpt-oss-") else None,
                   "search_enabled": snapshot.search_enabled, "mode": snapshot.mode,
                   "budgets": snapshot.budgets, "domains": {}}

    def progress(active: DomainResult | None = None, stage: str = "") -> None:
        if on_progress:
            on_progress({
                "run_id": snapshot.run_id,
                "domains": [{
                    "domain": item.domain,
                    "status": "running" if item is active else item.status,
                    "stage": stage if item is active else "",
                } for item in snapshot.results],
            })

    progress()

    def publish(result: DomainResult) -> None:
        if on_result:
            index = next(i for i, item in enumerate(snapshot.results) if item is result)
            on_result({"run_id": snapshot.run_id, "index": index, "result": result.model_dump(mode="json")})

    for result in snapshot.results:
        if result.status != "pending":
            publish(result)
    try:
        if targets:
            async with httpx.AsyncClient(timeout=12) as http, async_playwright() as playwright:
                async with await playwright.chromium.launch() as browser:
                    for result, home in targets:
                        result.usage = Usage(
                            model=model, pricing=pricing(model), search_pricing=SEARCH_PRICE if search_key else {},
                            billing_plans={provider: os.getenv(f"{provider.upper()}_BILLING_PLAN", "unknown").lower()
                                           for provider in ("groq", "tavily")},
                        )
                        progress(result, "Opening company site")
                        domain_trace = {"billing_plans": result.usage.billing_plans}
                        diagnostics["domains"][result.domain] = domain_trace
                        try:
                            await enrich_domain(
                                browser, http, client, model, search_key, result, home,
                                crawl_only=crawl_only,
                                on_stage=(lambda stage: progress(result, stage)) if on_progress else None,
                                diagnostics=domain_trace,
                            )
                        except Exception as exc:
                            log.warning("Domain %s stopped (%s)", result.domain, type(exc).__name__)
                            result.error = "An unexpected domain error interrupted enrichment."
                            result.status = "partial" if result.sources else "failed"
                        save_run(snapshot, run_directory)
                        save_diagnostics(snapshot.run_id, run_directory, diagnostics)
                        publish(result)
                        progress()
    except PlaywrightError:
        for result, _ in targets:
            if result.status == "pending":
                result.error = "Could not start Chromium. Run python -m playwright install chromium."
                result.status = "failed"
                result.started_at = result.finished_at = now()
                result.elapsed_seconds = 0
                save_run(snapshot, run_directory)
                publish(result)
    finally:
        if client:
            await client.close()
    snapshot.finished_at = now()
    save_run(snapshot, run_directory)
    save_diagnostics(snapshot.run_id, run_directory, diagnostics)
    progress()
    return snapshot
