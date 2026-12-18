import asyncio
import ipaddress
import re
import socket
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

from playwright.async_api import Browser, BrowserContext, Error, Route, TimeoutError

from .models import SourceSummary


PAGE_TIMEOUT = 9_000
DOMAIN_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
EMAIL_ATOM = r"[a-z0-9_+!#$%&*/=?^\x60{|}~-]+"
EMAIL = re.compile(rf"(?<![\w@+!#$%&*/=?^\x60{{|}}~-])(?<![\w.]\.)"
                   rf"{EMAIL_ATOM}(?:\.{EMAIL_ATOM})*@{DOMAIN_LABEL.pattern}(?:\.{DOMAIN_LABEL.pattern})+"
                   r"(?![\w@+-]|\.[\w.-])", re.I)
LOCALE = re.compile(
    r"^(?:af|am|ar|az|be|bg|bn|bs|ca|cs|cy|da|de|el|en|eo|es|et|eu|fa|fi|fil|fr|ga|gl|gu|he|hi|hr|hu|"
    r"hy|id|is|it|ja|jp|ka|kk|km|kn|ko|ky|lo|lt|lv|mk|ml|mn|mr|ms|my|ne|nl|no|pa|pl|pt|ro|ru|si|sk|"
    r"sl|sq|sr|sv|sw|ta|te|th|tr|uk|ur|uz|vi|zh)(?:[-_][a-z0-9]{2,8}){0,2}$", re.I,
)
RELEVANT = re.compile(
    r"\b(leadership|team|board|founders?|about|company|contact|pricing|people|who we are|plans|product|platform|features|customers|careers|support|solutions|use cases)\b",
    re.I,
)

READ_PAGE = """() => {
    const clean = node => (node.innerText || '').trim();
    const language = document.documentElement.lang;
    const headingSelector = 'h1,h2,h3,h4,h5,h6,[role="heading"]';
    const pageHeadings = Array.from(document.querySelectorAll(headingSelector)).slice(0, 200);
    const nameLike = /^[\\p{Lu}][\\p{L}.'’–-]+(?:\\s+[\\p{Lu}][\\p{L}.'’–-]+){1,4}$/u;
    const roleLike = /\\b(founder|co-founder|ceo|cto|cfo|coo|chief|president|head of|director|vp)\\b/i;
    function personCard(anchor) {
        if (!anchor.getClientRects().length || anchor.closest('footer,nav,aside,[role="navigation"],[hidden]')) return {};
        let node = anchor.parentElement;
        for (let depth = 0; node && depth < 5 && !['MAIN','BODY'].includes(node.tagName); depth++, node = node.parentElement) {
            const text = clean(node);
            if (text.length > 650) break;
            const headings = Array.from(node.querySelectorAll(headingSelector)).filter(h => h.getClientRects().length);
            if (headings.length > 1) break;
            // Stop at a container with links for several people.
            if (new Set(Array.from(node.querySelectorAll('a[href*="linkedin.com/in/"]'), link =>
                new URL(link.href).pathname.replace(/\\/$/, '').toLowerCase())).size > 1) break;
            const lines = text.split('\\n').map(line => line.trim()).filter(Boolean);
            const heading = headings[0];
            const name = heading ? clean(heading) : lines[0];
            const role = lines[lines.indexOf(name) + 1] || '';
            if (!nameLike.test(name || '') || !roleLike.test(role) || lines.indexOf(name) < 0) continue;
            const stack = [];
            for (const h of pageHeadings) {
                if (node.contains(h) || !(h.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING)) continue;
                const level = Number(h.tagName[1] || h.getAttribute('aria-level') || 3);
                while (stack.length && stack.at(-1)[0] >= level) stack.pop();
                stack.push([level, clean(h)]);
            }
            if (heading) {
                const level = Number(heading.tagName[1] || heading.getAttribute('aria-level') || 3);
                while (stack.length && stack.at(-1)[0] >= level) stack.pop();
            }
            return { person: name, role, section: stack.map(entry => entry[1]).join(' / '), card: text };
        }
        return {};
    }
    const links = Array.from(document.querySelectorAll('a[href], link[rel~="next"], link[rel="alternate"][hreflang]')).slice(0, 1200).map(a => {
        const text = clean(a) || a.getAttribute('aria-label') || a.getAttribute('title') || '';
        const profile = /linkedin\\.com\\/in\\//i.test(a.href);
        const bio = a.hostname === location.hostname && (/\\b(bio|biography)\\b/i.test(text) || nameLike.test(text));
        return {
            url: a.href, text, language: a.hreflang, alternate: a.relList.contains('alternate'),
            next: a.relList.contains('next') || (
                !!a.closest('[aria-label*="pagination" i], .pagination, [data-pagination]') &&
                /^(?:next(?: page)?|older(?: posts)?|[›»→])$/i.test(a.getAttribute('aria-label') || text)
            ),
            context: clean(a.closest('article, li, figure, address') || a.parentElement).slice(0, 350),
            ...(profile || bio ? personCard(a) : {})
        };
    });
    document.querySelectorAll(
        'script, style, svg, template, noscript, nav, [role="navigation"], ' +
        'aside, iframe, [role="dialog"], [hidden], body > header'
    ).forEach(node => node.remove());
    const main = document.querySelector('main, [role="main"]');
    const textNodes = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (walker.nextNode() && textNodes.length < 80) {
        const node = walker.currentNode;
        if (node.nodeValue.includes('@') && node.parentElement.getClientRects().length) {
            const wrapper = node.parentElement.closest('a[href^="mailto:"], address') || node.parentElement;
            const context = clean(wrapper);
            if (context.length <= 12000) textNodes.push({ context });
        }
    }
    document.querySelectorAll('footer, [role="contentinfo"]').forEach(node => node.remove());
    const root = main || document.body;
    const headings = Array.from(root.querySelectorAll('h1,h2,h3,h4,h5,h6'), node => [
        Number(node.tagName[1]), clean(node)
    ]);
    return {
        title: document.title.trim().slice(0, 200),
        siteName: (document.querySelector('meta[property="og:site_name"]')?.content || '').trim().slice(0, 100),
        text: ((main && clean(main)) || clean(document.body)).slice(0, 24_000),
        textNodes, links, headings, language
    };
}"""


class CrawlError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


@dataclass
class Source:
    url: str
    title: str
    text: str
    emails: list[str]
    profiles: list[dict[str, str]]
    sections: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    contact_context: dict[str, str] = field(default_factory=dict)
    source_type: Literal["website", "search"] = "website"
    site_name: str = ""
    publisher: str | None = None
    original_url: str | None = None
    headings: list[str] = field(default_factory=list)
    link_labels: dict[str, str] = field(default_factory=dict)
    person_links: dict[str, str] = field(default_factory=dict)
    next_pages: list[str] = field(default_factory=list)

    def summary(self) -> SourceSummary:
        return SourceSummary(url=self.url, title=self.title, source_type=self.source_type,
                             publisher=self.publisher, original_url=self.original_url)


def homepage_url(value: str) -> str:
    value = value.strip()
    try:
        parts = urlsplit(value if "://" in value else f"https://{value}")
        host = (parts.hostname or "").rstrip(".").encode("idna").decode("ascii")
        labels = host.split(".")
        if (
            parts.scheme not in {"http", "https"}
            or parts.username is not None
            or parts.port is not None
            or parts.path not in {"", "/"}
            or "?" in value or "#" in value or "\\" in value
            or len(host) > 253
            or len(labels) < 2
            or not labels[-1][0:1].isalpha()
            or not all(DOMAIN_LABEL.fullmatch(label) for label in labels)
        ):
            raise ValueError
    except (ValueError, UnicodeError):
        raise ValueError("Enter a company domain or its homepage URL, without a port or path.") from None
    return f"{parts.scheme}://{host}/"


def company_host(host: str | None) -> str:
    return (host or "").lower().rstrip(".").removeprefix("www.")


def canonical_linkedin_url(value: str) -> str | None:
    try:
        parts = urlsplit(value)
        host = company_host(parts.hostname)
        slug = unquote(parts.path).removeprefix("/in/").rstrip("/")
        if (parts.scheme in {"https", "http"} and not parts.username and parts.port is None
                and (host == "linkedin.com" or host.endswith(".linkedin.com"))
                and parts.path.startswith("/in/") and re.fullmatch(r"[\w-]{1,150}", slug)):
            return f"https://www.linkedin.com/in/{quote(slug.lower())}/"
    except ValueError:
        pass
    return None


async def is_public_host(host: str | None) -> bool:
    if not host:
        return False
    try:
        addresses = await asyncio.wait_for(
            asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM),
            timeout=4,
        )
        return bool(addresses) and all(ipaddress.ip_address(item[4][0]).is_global for item in addresses)
    except (OSError, ValueError, asyncio.TimeoutError):
        return False


def localized_path(url: str, home: str) -> bool:
    segments = urlsplit(url).path.strip("/").split("/")
    primary = urlsplit(home).path.strip("/").split("/")[0]
    return len(segments) > 1 and bool(LOCALE.fullmatch(segments[0])) and segments[0].casefold() != primary.casefold()


def pagination_query(query: str) -> str:
    return urlencode(sorted((key, value) for key, value in parse_qsl(query, keep_blank_values=True)
                            if not key.lower().startswith("utm_") and key.lower() not in {"gclid", "fbclid"}))


def pagination_links(links: list[dict], current: str) -> list[str]:
    origin = urlsplit(current)
    collection = re.compile(r"/(?:page|p)/\d+$", re.I)
    base = collection.sub("", origin.path.rstrip("/"))
    if not base:
        return []
    found = []
    for link in links:
        if not link.get("next") or len(link["url"]) > 1500:
            continue
        try:
            target = urlsplit(link["url"])
            if (target.scheme not in {"http", "https"} or target.username is not None
                    or target.port is not None or company_host(target.hostname) != company_host(origin.hostname)
                    or collection.sub("", target.path.rstrip("/")) != base):
                continue
        except ValueError:
            continue
        query = pagination_query(target.query)
        path = target.path.rstrip("/")
        if (path, query) == (origin.path.rstrip("/"), pagination_query(origin.query)):
            continue
        if path == base and not query:
            continue
        url = urlunsplit((target.scheme, target.netloc, target.path, target.query, ""))
        if url not in found:
            found.append(url)
    return found[:2]


def discovery_links(links: list[dict[str, str]], home: str, language: str = "") -> list[str]:
    ranked: dict[str, tuple[int, int]] = {}
    for link in links:
        if link.get("next"):
            continue
        try:
            parts = urlsplit(link["url"])
            if (
                parts.scheme not in {"http", "https"}
                or company_host(parts.hostname) != company_host(urlsplit(home).hostname)
                or parts.username is not None
                or parts.port is not None
                or localized_path(link["url"], home)
            ):
                continue
        except ValueError:
            continue
        path = parts.path.rstrip("/")
        link_language = (link.get("language") or "").split("-")[0].casefold()
        if link.get("alternate") or (language and link_language and link_language != language.split("-")[0].casefold()):
            continue
        if not path or re.search(r"\.[a-z0-9]{2,5}$", path, re.I):
            continue
        words = re.sub(r"[-_]", " ", unquote(path.rsplit("/", 1)[-1]))
        match = RELEVANT.search(words) or RELEVANT.search(link["text"][:100])
        if not match:
            continue
        keyword = match[0].lower()
        priority = {
            "leadership": 0, "team": 0, "board": 0, "people": 0, "founder": 0, "founders": 0,
            "about": 0, "company": 0, "who we are": 0,
            "contact": 1, "pricing": 1, "plans": 1,
            "product": 1, "platform": 1, "features": 1, "support": 1, "solutions": 1,
            "use cases": 1, "customers": 2, "careers": 2,
        }[keyword]
        url = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
        ranked[url] = (priority, path.count("/"))
    return sorted(ranked, key=ranked.__getitem__)


def make_source(url: str, data: dict) -> Source:
    lines = [" ".join(line.split()) for line in data["text"].splitlines() if line.strip()]
    heading_positions: dict[int, tuple[int, str]] = {}
    after = 0
    for level, title in data.get("headings", []):
        if not title:
            continue
        first = " ".join(title.splitlines()[0].split())
        try:
            position = lines.index(first, after)
        except ValueError:
            continue
        heading_positions[position] = (level, " ".join(title.split()))
        after = position + 1
    stack: list[tuple[int, str]] = []
    sections = []
    for index, _ in enumerate(lines):
        heading = heading_positions.get(index)
        if heading:
            level, title = heading
            stack = [(rank, name) for rank, name in stack if rank < level]
            stack.append((level, title))
        sections.append(" / ".join(title for _, title in stack))
    contact_context: dict[str, str] = {}
    for node in data.get("textNodes", []):
        context = node.get("context") or node.get("text", "")
        for match in EMAIL.finditer(context):
            start, end = match.span()
            quote = context[max(0, start - 95):end + 95].strip()
            # The exact token stays inside the excerpt even near a capture limit.
            if match[0].lower() not in {email.lower() for email in EMAIL.findall(quote)}:
                quote = match[0]
            contact_context.setdefault(match[0].lower(), quote)
    profiles: dict[tuple[str, str, str], dict[str, str]] = {}
    people_links = {}
    for link in data["links"]:
        href = link["url"]
        if href.lower().startswith("mailto:"):
            for address in unquote(href[7:].split("?", 1)[0]).split(","):
                email = address.strip()
                if not EMAIL.fullmatch(email):
                    continue
                context = " ".join((link.get("context", "") or link["text"]).split())
                if email.lower() not in {token.lower() for token in EMAIL.findall(context[:300])}:
                    context = f"{context[:300]} <{email}>".strip()
                contact_context.setdefault(email.lower(), context[:350] if len(context) <= 350 else email)
            continue
        profile = canonical_linkedin_url(href)
        if profile:
            entry = {key: (link[key][:650] if key == "card" else link[key][:200])
                     for key in ("person", "role", "section", "card") if link.get(key)}
            label = " ".join(link["text"].split())[:120]
            profiles[(profile, entry.get("person", ""), label)] = {
                "url": profile, "label": label, "context": " ".join(link.get("context", "").split())[:350], **entry,
            }
            continue
        try:
            parts = urlsplit(href)
            if (link.get("person") and parts.scheme in {"http", "https"}
                    and company_host(parts.hostname) == company_host(urlsplit(url).hostname)
                    and not parts.username and parts.port is None and parts.path not in {"", "/"}
                    and not localized_path(href, url)):
                bio = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
                people_links[bio] = link["person"]
        except ValueError:
            continue
    discovered = discovery_links(data["links"], url, data.get("language", ""))
    link_labels = {}
    discovered_set = set(discovered)
    for link in data["links"]:
        try:
            parts = urlsplit(link["url"])
        except ValueError:
            continue
        target = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
        if target in discovered_set and RELEVANT.search(link["text"][:100]):
            link_labels.setdefault(target, link["text"][:100])
    return Source(
        url, data["title"], "\n".join(lines), sorted(contact_context)[:20],
        list(profiles.values())[:15], sections, discovered, contact_context,
        site_name=data.get("siteName", ""), publisher=company_host(urlsplit(url).hostname),
        headings=[title for level, title in data.get("headings", []) if level == 1],
        link_labels=link_labels, person_links=dict(list(people_links.items())[:8]),
        next_pages=pagination_links(data["links"], url),
    )


@asynccontextmanager
async def site_context(browser: Browser, home: str):
    host = urlsplit(home).hostname
    home_host = company_host(host)
    if not await is_public_host(host):
        raise CrawlError("The domain did not resolve to a public address.")

    async with await browser.new_context(service_workers="block", accept_downloads=False) as context:
        host_checks: dict[str, asyncio.Task[bool]] = {}

        async def check_request(route: Route) -> None:
            request = route.request
            parts = urlsplit(request.url)
            host = parts.hostname
            if request.resource_type in {"image", "font", "media"} or not host:
                await route.abort()
                return
            if request.is_navigation_request() and company_host(host) != home_host:
                await route.abort()
                return
            if host not in host_checks:
                host_checks[host] = asyncio.create_task(is_public_host(host))
            public = await host_checks[host]
            await (route.continue_() if public else route.abort())

        await context.route("**/*", check_request)
        yield context


async def read_source(context: BrowserContext, url: str, host: str) -> Source:
    page = await context.new_page()
    try:
        response = await page.goto(url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT)
        if response is None or response.status >= 400:
            status = response.status if response else 0
            detail = f"HTTP {status}" if status else "no response"
            raise CrawlError(f"Page returned {detail}.", retryable=status in {0, 408, 429, 500, 502, 503, 504})
        try:
            await page.wait_for_load_state("load", timeout=1_800)
            await page.wait_for_function(
                "() => document.body && document.body.innerText.trim().length >= 80", timeout=1_300
            )
        except TimeoutError:
            pass
        if company_host(urlsplit(page.url).hostname) != host:
            raise CrawlError("The page redirected outside the company domain.")
        data = await asyncio.wait_for(page.evaluate(READ_PAGE), timeout=3)
        if re.search(r"^(just a moment|access denied|attention required|verify you are human)", data["title"], re.I) or (
            len(data["text"]) < 1000 and re.search(
                r"verifying your browser|verify (?:that )?you are human|checking your browser", data["text"], re.I,
            )
        ):
            raise CrawlError("The site presented an access challenge.")
        source = make_source(page.url, data)
        if not (source.text or source.emails or source.profiles):
            raise CrawlError("No readable content was found.")
        return source
    except (TimeoutError, asyncio.TimeoutError) as exc:
        raise CrawlError("Page timed out.", retryable=True) from exc
    except Error as exc:
        raise CrawlError("Chromium could not open this page.", retryable=True) from exc
    finally:
        await page.close()
