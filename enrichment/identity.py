import re
from urllib.parse import urlsplit

from .browser import Source, company_host
from .models import CompanyIdentity, Evidence


COMMON = {"the", "home", "about", "company", "group", "app", "web", "one", "get", "our", "you", "team"}


def compact(name: str) -> str:
    return re.sub(r"[\W_]+", "", name.casefold())


def domain_name(domain: str) -> str:
    host = company_host(domain)
    labels = host.split(".")
    if len(labels) > 2 and len(labels[-1]) == 2 and labels[-2] in {"co", "com", "net", "org"}:
        return labels[-3]
    return labels[-2] if len(labels) > 1 else host


def company_identity(domain: str, sources: list[Source]) -> CompanyIdentity:
    base = domain_name(domain)
    aliases = {}
    for source in sources:
        if source.source_type != "website" or company_host(urlsplit(source.url).hostname) != company_host(domain):
            continue
        candidates = [*source.headings, *re.split(r"\s+[|–—-]\s+|\s*\|\s*", source.title)]
        for value in (source.site_name, *candidates):
            candidate = re.sub(r"^(?:about|meet)\s+", "", value.strip(), flags=re.I)
            key = compact(candidate)
            if len(key) < 3 or key in COMMON or len(candidate) > 55 or len(candidate.split()) > 6:
                continue
            # Compact matching discovers an observed spelling from the target's
            # own metadata. Later attribution uses only the observed aliases.
            if value != source.site_name and key != compact(base):
                continue
            aliases.setdefault(candidate, Evidence(source_url=source.url, quote=value))
    names = list(aliases)
    if len(base) >= 3 and base not in COMMON and not any(base.casefold() == name.casefold() for name in names):
        names.append(base)
    return CompanyIdentity(display_name=names[0] if names else domain, aliases=names,
                           evidence=list(aliases.values()))


def company_token(domain: str, identity: CompanyIdentity | None = None) -> str:
    names = [*(identity.aliases if identity else company_identity(domain, []).aliases), company_host(domain)]
    return rf"(?<![\w.-])(?:{'|'.join(re.escape(name) for name in sorted(names, key=len, reverse=True))})(?![\w-])"
