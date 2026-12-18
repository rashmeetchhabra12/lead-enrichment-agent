import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from .browser import EMAIL, Source, canonical_linkedin_url, company_host
from .identity import company_identity, company_token
from .models import Audience, Claim, Company, CompanyIdentity, Confidence, Contact, Evidence, FeatureScope, Leader, LineReference, Overview, OverviewFragment, Profile
from .semantics import MODAL, NEGATION, explicit_conflict, statements


EXCLUDED = re.compile(
    r"\b(testimonials?|customer stories|customer spotlight|case studies|our customers|"
    r"what (?:our )?customers say|trusted by|partners?|investors?|advisors?|backed by|community champions)\b",
    re.I,
)
TEAM = re.compile(r"\b(?:our team|leadership(?: team)?|executive team|management team|the founders|our founders)\b", re.I)
ROLE = (r"(?:co[- ]?founder|founder|ceo|cto|cfo|coo|chief [\w -]{2,35} officer|"
        r"(?:vice\s+)?president|vp|head|director|manager|lead|(?:staff|principal|senior) engineer)"
        r"(?:\s+of\s+[\w&-]+(?:\s+[\w&-]+){0,4}?(?=\s+(?:at|for|with)\b|[.,;:]|$))?")
PRODUCT = re.compile(
    r"\b(platform|software|apps?|applications?|tools?|services?|agents?|database|apis?|"
    r"system|marketplace|infrastructure|products?|provider|solutions?|network|suite|devices?|"
    r"framework|engine|editors?|dashboard|automation|analytics|payments?|security|messag(?:ing|ers?)|newsletters?)\b", re.I,
)
AFFILIATION = re.compile(
    r"\b(?:is (?:an? |the )?(?:member|subsidiary|division|partner|part) of|"
    r"is (?:affiliated with|funded by|owned by|sponsored by)|belongs to)\b", re.I,
)
FEATURE_QUALIFIER = re.compile(r"\b(?:paid|optional|add[- ]on|premium|enterprise plan|free plan|"
                              r"integration with|(?:through|via) (?:an?|the) (?:[\w.-]+ )?integration|"
                              r"requires? (?:an?|the) (?:[\w.-]+ )?(?:plan|subscription|integration))\b", re.I)
PRICE = re.compile(r"(?:[$€£]\s*[1-9]\d*|\b[1-9]\d*(?:\.\d+)?\s*(?:USD|EUR|GBP)\b)", re.I)
FORMAT_TOKEN = re.compile(r"\b[A-Z][A-Z0-9]{1,7}\b")
DIRECTION = re.compile(r"\b(import|export)(?:s|ed|ing)?\b", re.I)
WORDS = re.compile(r"[a-z][a-z0-9-]+|\d+(?:\.\d+)?", re.I)
ACTION = re.compile(
    r"^(?:(?:easily|quickly)\s+)?(?:add|build|configure|create|deploy|find|generate|integrate|manage|"
    r"monitor|query|run|start|store|test|track|use|write)\b",
    re.I,
)
FUNCTIONAL_OFFERING = re.compile(
    r"\b(?:helps?|enables?|allows?|lets?|supports?)\b(?:[^.!?;]|\.(?=\d)){0,150}", re.I,
)
OFFERING_ACTIONS = r"write|run|share|build|test|deploy|publish|execute|edit"
COORDINATED_ACTIONS = re.compile(
    rf"\b((?:{OFFERING_ACTIONS})(?:(?:,\s*(?:and\s+)?|\s+and\s+)(?:{OFFERING_ACTIONS}))+)"
    r"\s+([^.!?]+)$", re.I,
)
DANGLING_ACTION = re.compile(rf"\b(?:{OFFERING_ACTIONS}|read|retrieve|embed|configure|manage)$", re.I)
AUDIENCE = re.compile(
    r"\b(developers?|engineers?|teams?|builders?|organizations?|companies|businesses|administrators?|"
    r"creators?|individuals?|designers?|illustrators?|operators?|professionals?|analysts?|researchers?|students?|"
    r"enterprises?|startups?|staff|qa engineers?|devops)\b", re.I,
)
GENERIC_AUDIENCE = re.compile(
    r"^(?:developers?|builders?|teams?|individuals?|organizations?|businesses|companies)$", re.I,
)
AUDIENCE_DIRECT = re.compile(
    rf"\b(?:for|serves|supports|helps?|targets|accessible to)\s+(?:the\s+)?"
    rf"(?:(?:over\s+)?[\d.,]+\s+(?:million\s+|billion\s+)?)?(?:{AUDIENCE.pattern})(?![-\w])|"
    rf"(?:{AUDIENCE.pattern})\s+(?:can|use|who)\b|\bwhether you are\s+(?:an?\s+)?(?:{AUDIENCE.pattern})", re.I,
)
AUDIENCE_SCOPE = re.compile(
    r"\b(?:healthcare|hospitals?|medical|clinical|finance|banks?|insurance|retail|schools?|governments?|agencies|"
    r"regulated|small businesses|enterprise(?:-scale|s)?(?![-\w])|startups?|large|mid[- ]size(?:d)?|"
    r"web and mobile|web applications?|mobile (?:apps?|applications?)|frontend|back[- ]?ends?|"
    r"quality assurance|qa|devops|production|no[- ]code|compliance|on[- ]premises)\b", re.I,
)
TASK_ONE = re.compile(
    r"\b(?:start\w*|build\w*|design\w*|develop(?:ing|s|ed)?|creat\w*|test\w*|deploy\w*|"
    r"manag\w*|run(?:ning|s)?|writ\w*|quer(?:y|ies|ying)|maintain\w*|inspect\w*|"
    r"stor(?:e|es|ing)|configur\w*|integrat\w*|automat\w*|cod(?:ing|e(?=\s+online\b))|"
    r"shar(?:e|es|ing)|seek(?:s|ing)?|access\w*|adopt\w*|remember\w*|recall\w*|execut\w*)\b", re.I,
)
PROJECT = re.compile(r"\b(?:start|build|creat|develop)(?:e|es|ed|ing|s)?\b", re.I)
BILLING_LINE = re.compile(r"\b(?:pay (?:only|monthly)|per month|free plan|billed|credit card)\b", re.I)
USAGE_COMMAND = re.compile(
    r"\b(?:run|type|paste|execute)\s+[\w.-]+\s+[^.!?]{0,60}\b(?:status|install|init|config|login|terminal)\b",
    re.I,
)
COMPONENT = re.compile(r"\b(?:provides|offers|is)\s+(?:an?\s+)?(?:plugin|extension|sdk|integration)\b", re.I)
TECHNICAL = re.compile(r"\b(?:apis?|postgres(?:ql)?|databases?|sql|voice agents?|applications?|code|"
                       r"software|workflows?|datasets?|scripts?|integrations?|automation|iot|vector (?:imagery|graphics)|"
                       r"ai(?:/ml)?|machine learning|cloud|development)\b", re.I)
STOP = set(
    "a an the of and or for at on to by in from as is are was be has have with without that "
    "this it its their them which who can will helps help enables enable allows allow provides "
    "offers includes offering platform product software service tools solution company business "
    "uses using used users teams organizations features businesses quickly easily better scale "
    "scalable enterprise advanced integrated built across designed supports support makes make "
    "such both real new end into your our lets you fast ship need needs want wants intended aimed service".split()
)
CONCEPTS = {
    "authentication": {"authentication", "auth", "login", "identity"},
    "database": {"database", "databases", "postgres", "postgresql", "storage backend"},
    "voice": {"voice", "speech", "telephony", "calls", "calling"},
    "security": {"security", "secure", "protection", "safeguards"},
    "monitoring": {"monitor", "monitoring", "observability", "tracking"},
    "realtime": {"realtime", "real time", "real-time", "live sync"},
    "ai": {"ai", "artificial intelligence", "machine learning", "llm"},
    "code": {"code", "coding", "programming"},
    "recall": {"recall", "remember", "remembering"},
    "execute": {"execute", "execution", "run", "running"},
    "retrieve": {"retrieve", "retrieving", "read", "access"},
    "browser": {"browser", "in-browser", "browser-based"},
}
MATERIAL = re.compile(
    r"\b(authentication|encryption|certificates?|certification|compliance|monitoring|analytics|automation|"
    r"vector embeddings?|serverless|storage|real[- ]?time|machine learning|artificial intelligence|"
    r"ai|apis?|sdk|integrations?|testing|mocking|security|payments?|cloud hosting|"
    r"open[- ]source|enterprise-grade|browser(?:-based)?|[0-9]+(?:\.[0-9]+)?%?)\b", re.I,
)
PURPOSE = {
    "security": r"security|vulnerabilit\w*|responsible disclosure",
    "abuse": r"abuse|misuse|acceptable use",
    "privacy": r"privacy|data protection|gdpr",
    "legal": r"legal|legal inquiries",
    "billing": r"billing|invoice|refund",
    "sales": r"sales|request a demo|talk to sales",
    "support": r"support|help desk|technical help",
    "press": r"press|media inquiries|public relations",
    "events": r"events?|conferences?",
    "general": r"general (?:inquiries|questions|contact)|contact us",
}


def normalized(text: str) -> str:
    return " ".join(text.replace("\u2011", "-").replace("\u2013", "-").replace("\u2014", " - ").split())


def stem(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    root = re.sub(r"(?:ing|ed|es|s)$", "", word) if len(word) > 4 else word.rstrip("s")
    if word.endswith(("ing", "ed")) and len(root) >= 4 and root[-1] == root[-2]:
        return root[:-1]
    return root


def concepts(text: str) -> set[str]:
    plain = normalized(text).casefold()
    words = {stem(word) for word in WORDS.findall(plain) if word not in STOP}
    for name, equivalents in CONCEPTS.items():
        if any(re.search(rf"\b{re.escape(term)}\b", plain) for term in equivalents):
            words.add(name)
    return words


@dataclass
class Record:
    source: Source
    lines: list[str]
    sections: list[str]
    source_id: int = 0
    line_numbers: list[int] | None = None

    def numbers(self) -> list[int]:
        return self.line_numbers if self.line_numbers is not None else list(range(1, len(self.lines) + 1))


def resolve(reference: LineReference, records: list[Record]) -> tuple[Evidence, Record] | None:
    record = next((item for index, item in enumerate(records, 1)
                   if (item.source_id or index) == reference.source_id), None)
    if not record:
        return None
    first, last = reference.first_line, reference.last_line
    if not 1 <= first <= last or last - first >= 12:
        return None
    numbers = record.numbers()
    if first not in numbers:
        return None
    offset = numbers.index(first)
    end = offset + last - first + 1
    if numbers[offset:end] != list(range(first, last + 1)):
        return None
    lines = record.lines[offset:end]
    if "[…]" in lines or sum(map(len, lines)) > 950:
        return None
    sections = list(dict.fromkeys(filter(None, record.sections[offset:end])))
    return Evidence(
        source_url=record.source.url, quote="\n".join(lines),
        section=" | ".join(sections) or None, source_type=record.source.source_type,
        publisher=record.source.publisher, original_url=record.source.original_url,
    ), record


def priced_scopes(sources: list[Source]) -> list[FeatureScope]:
    scopes = {}
    for source in sources:
        if source.source_type != "website" or not re.search(r"/(?:pricing|plans)(?:/|$)", urlsplit(source.url).path, re.I):
            continue
        lines = source.text.splitlines()
        for index, (line, section) in enumerate(zip(lines, source.sections)):
            label = section.rsplit(" / ", 1)[-1]
            if line != label or not re.fullmatch(r"[\w][\w -]{1,38}", label):
                continue
            for detail, detail_section in zip(lines[index + 1:index + 5], source.sections[index + 1:index + 5]):
                if detail_section != section or len(detail) > 100:
                    break
                if PRICE.search(detail):
                    scopes.setdefault(label.casefold(), FeatureScope(
                        label=label, source_url=source.url, quote=f"{line}\n{detail}",
                    ))
                    break
    return sorted(scopes.values(), key=lambda scope: -len(scope.label))


def attach_feature_scope(evidence: Evidence, scopes: list[FeatureScope]) -> Evidence:
    scope = matching_feature_scope(evidence.section or "", scopes)
    return evidence.model_copy(update={"feature_scope": scope}) if scope else evidence


def matching_feature_scope(section: str, scopes: list[FeatureScope]) -> FeatureScope | None:
    headings = re.split(r" / | \| ", section)
    return next((scope for scope in scopes if any(
        re.match(rf"^{re.escape(scope.label)}\b", heading, re.I) for heading in headings
    )), None)


def feature_scope_conflict(text: str, evidence: Evidence, lines: list[str]) -> str | None:
    section = evidence.section or ""
    leaf = section.rsplit(" / ", 1)[-1]
    price_scope = evidence.feature_scope
    if price_scope and (not mentions(text, price_scope.label) or not re.search(r"\bpaid\b", text, re.I)):
        return "The claim omits the named paid service or plan that provides the feature."
    if leaf and re.fullmatch(r"(?:free|[\w-]+ plan|pro|enterprise|starter|business|standard)", leaf, re.I):
        if "pricing" in section.casefold() or re.search(r"/(?:pricing|plans)(?:/|$)", urlsplit(evidence.source_url).path):
            if not mentions(text, leaf):
                return "The claim omits the plan named in the citation."
    if FEATURE_QUALIFIER.search(leaf) and not mentions(text, leaf):
        return "The claim omits the feature scope in the cited heading."
    for line in lines:
        if FEATURE_QUALIFIER.search(line) and concepts(line) & concepts(text):
            words = [item[0] for item in FEATURE_QUALIFIER.finditer(line)]
            if any(not mentions(text, word) for word in words):
                return "The claim omits a material qualifier in the cited feature description."
    for word in ("free", "paid", "optional", "included", "built-in", "native", "natively"):
        if mentions(text, word) and not mentions(section + "\n" + "\n".join(lines), word):
            if word != "paid" or not price_scope:
                return f"The citation does not establish that the feature is {word}."
    directional = {match[1].lower() for match in DIRECTION.finditer(text)}
    formats = set(FORMAT_TOKEN.findall(text))
    if directional and formats:
        required = {direction: set() for direction in directional}
        supported = {direction: set() for direction in directional}
        split_at_action = r"(?:[,;]\s*|\s+and\s+)(?=(?:it\s+)?(?:can\s+)?(?:import|export))"
        for clauses, target in (([text], required), (lines, supported)):
            for clause in (part for line in clauses for part in re.split(split_at_action, line, flags=re.I)):
                actions = list(DIRECTION.finditer(clause))
                if len(actions) != 1 or NEGATION.search(clause):
                    continue
                action = actions[0]
                direction = action[1].lower()
                if direction in target:
                    target[direction].update(FORMAT_TOKEN.findall(clause[action.end():]))
        if any(not (required[direction] or formats) <= supported[direction] for direction in directional):
            return "The citation does not establish each format in the stated import or export direction."
    return None


def substantive(text: str) -> bool:
    return len(WORDS.findall(text)) >= 7 and len(concepts(text)) >= 3


def distinct_capabilities(product: Claim, capabilities: Claim) -> bool:
    def canonical(text: str) -> set[str]:
        tokens = concepts(text) - {"efficiently", "rapidly", "online", "web", "digital"}
        for concept, equivalents in CONCEPTS.items():
            if concept in tokens:
                tokens -= {stem(term) for term in equivalents if term != concept and " " not in term}
        return tokens

    detail = canonical(capabilities.text)
    new = detail - canonical(product.text)
    framing = {"start", "project", "build", "create", "develop", "deploy", "use", "add", "provide"}
    return bool(new - framing) and len(new) / len(detail) >= 0.28


def workflow_actions(text: str) -> set[str]:
    return set().union(*(concepts(match[0]) for match in TASK_ONE.finditer(text)))


def audience_rank(audience: Audience) -> tuple:
    quote = audience.evidence.quote
    stated = {stem(match[0].lower()) for match in AUDIENCE.finditer(quote)}
    actors = {stem(match[0].lower()) for match in AUDIENCE.finditer(audience.text)}
    return (
        audience.scope == "company",
        not audience.inferred,
        bool(stated & actors),
        min(3, len(workflow_actions(audience.text) & workflow_actions(quote))),
        -len(WORDS.findall(audience.text)),
    )


def product_rank(claim: Claim) -> tuple:
    path = urlsplit(claim.evidence.source_url).path
    narrow = COMPONENT.search(claim.text) or re.search(
        r"\b(?:calling|embedding)\s+(?:its|the)\b|\bmore complex use[- ]cases\b", claim.text, re.I,
    )
    return not bool(AFFILIATION.search(claim.text)), not bool(narrow), bool(re.search(r"/(?:about|company)(?:/|-|$)", path))


def grounded(text: str, quote: str, *, audience: bool = False) -> bool:
    """Conservative lexical review of paraphrases and individual capability terms."""
    support = concepts(quote)
    content = concepts(text)
    if not content or len(content & support) < min(3, len(content)):
        return False
    if len(content & support) / len(content) < (0.32 if audience else 0.46):
        return False
    for term in MATERIAL.findall(normalized(text).casefold()):
        if not concepts(term) & support:
            return False
    if not audience:
        for item in re.split(r",|;|\band\b|\bincluding\b|\bsuch as\b", text, flags=re.I):
            part = concepts(item)
            if part and not part & support:
                return False
    return True


def audience_claim(text: str, evidence: Evidence) -> tuple[Audience | None, str]:
    text = normalized(text).rstrip(".!?")
    if BILLING_LINE.search(text):
        return None, "The proposal describes billing rather than who uses the product."
    audience_text = re.sub(r"\benterprise-grade\b", "", text, flags=re.I)
    actors = [match[0] for match in AUDIENCE.finditer(audience_text)]
    if not actors or not TASK_ONE.search(text):
        return None, "The proposal needs a named audience and a concrete task."
    quote = normalized(evidence.quote)
    for amount in re.findall(r"\b(?:thousands?|millions?|billions?)\s+of\s+[\w-]+", text, re.I):
        if not re.search(rf"\b{re.escape(amount)}\b", quote, re.I):
            return None, "The citation does not establish the proposed scale and its unit."
    support = concepts(quote)
    asserted_scope = AUDIENCE_SCOPE.findall(text)
    quoted_scope = {stem(term.casefold()) for term in AUDIENCE_SCOPE.findall(quote)}
    for term in asserted_scope:
        if stem(term.casefold()) not in quoted_scope:
            return None, f"The citation does not establish the audience qualifier {term!r}."
    inferred = not AUDIENCE_DIRECT.search(quote) or bool(EXCLUDED.search(evidence.section or ""))
    for actor in actors:
        if stem(actor.lower()) in {stem(match[0].lower()) for match in AUDIENCE.finditer(quote)}:
            continue
        if not GENERIC_AUDIENCE.fullmatch(actor):
            return None, f"The citation does not establish the audience role {actor!r}."
        inferred = True
    # Judge the work people do separately from the names of the people doing it.
    # A product task can support a narrow inferred audience even without an ICP label.
    workflow = AUDIENCE.sub(" ", audience_text)
    overlap = concepts(workflow) & support
    actions_match = bool(workflow_actions(workflow) & workflow_actions(quote)) or bool(
        PROJECT.search(workflow) and PROJECT.search(quote)
    )
    if not (TECHNICAL.search(quote) and overlap and (actions_match or not inferred)):
        return None, "The citation does not establish the proposed workflow."
    for term in MATERIAL.findall(workflow):
        if not concepts(term) & support:
            return None, f"The citation does not establish {term!r}."
    for clause in re.split(r"[,;]|\b(?:and|or|for|with|using|without)\b", workflow, flags=re.I):
        clause_tokens = concepts(clause)
        if clause_tokens and not clause_tokens & support and not (
            PROJECT.search(clause) and PROJECT.search(quote)
        ):
            return None, "Part of the proposed audience task is absent from the citation."
    path = urlsplit(evidence.source_url).path
    section = evidence.section or ""
    scope = "company"
    label = None
    if re.search(r"(?:^|/)(?:pricing|plans)(?:/|$)", path, re.I) or re.search(r"\bpricing\b", section, re.I):
        scope = "plan"
        label = section.rsplit(" / ", 1)[-1].strip() or None
    elif re.search(r"(?:^|/)(?:use-cases?|solutions|customers)(?:/|$)", path, re.I) or re.search(r"\buse cases?\b", section, re.I):
        scope = "use_case"
        label = section.rsplit(" / ", 1)[-1].strip() or None
    return Audience(text=text + ".", evidence=evidence, inferred=inferred, scope=scope, scope_label=label), (
        "Accepted as an inference from the cited product task." if inferred else "Accepted as source-stated."
    )


def clean_statement(text: str) -> str:
    text = re.sub(r"\s+etc[\s.,;:!?]*$", "", normalized(text), flags=re.I)
    text = re.sub(r"\bour\b", "its", text, flags=re.I)
    text = re.sub(r"\byour\b", "their", text, flags=re.I).rstrip(" .,!?:;")
    text = re.sub(r"\bomniscient\s+(?=AI\b)", "", text, flags=re.I)
    text = re.sub(r"\b(?:their|its) trusted (?=technology partner\b)", "a ", text, flags=re.I)
    text = re.sub(r"\s+to let users remember everything$", "", text, flags=re.I)
    text = re.sub(r"\bthat augments human cognition$", "designed to augment human cognition", text, flags=re.I)
    return re.sub(
        r"(?:,\s+(?:(?:offering|giving you)\s+)?the world['’]s (?:most|best|leading)\b.*"
        r"|\s+as fast as you ship)$", "", text, flags=re.I,
    )


def capability_wording(text: str, quote: str) -> str:
    if ACTION.match(text):
        text = re.sub(r"^(?:easily|quickly)\s+", "", text, flags=re.I)
        return f"It lets users {text[0].lower()}{text[1:]}"
    # A command to a user supports the user's ability to do that work, rather
    # than automatic execution by the product.
    for line in quote.splitlines():
        command = clean_statement(line)
        if ACTION.match(command) and len(concepts(command) & concepts(text)) >= 3 and (
            concepts(command) <= concepts(text) and len(concepts(text) - concepts(command)) <= 2
        ):
            command = re.sub(r"^(?:easily|quickly)\s+", "", command, flags=re.I)
            return f"It lets users {command[0].lower()}{command[1:]}"
    return text


def concise_capabilities(text: str, quote: str) -> str:
    # A long feature list tends to bury the main capability and can attach an
    # unsupported item to a supported one. Retain a short, cited prefix.
    if text.count(",") < 3:
        return text
    listed = re.fullmatch(r"(.+?\b(?:with|including|such as))\s+(.+)", text, re.I)
    if not listed:
        return text
    features = [item.strip() for item in listed[2].split(",")]
    for count in (2, 1):
        items = features[:count]
        if all(concepts(item) and concepts(item) <= concepts(quote) for item in items):
            return f"{listed[1]} {' and '.join(items)}"
    return text


def check_claim(text: str, evidence: Evidence | None, kind: str,
                identity: CompanyIdentity | None = None) -> tuple[Claim | None, str]:
    if not text:
        return None, "No claim proposed."
    if not evidence or evidence.source_type != "website":
        return None, "The reference does not resolve to a first-party citation."
    label = evidence.feature_scope.label if evidence.feature_scope else None
    conflict, lines = explicit_conflict(text, statements(evidence.quote), urlsplit(evidence.source_url).hostname or "",
                                        identity, concepts, label)
    if conflict:
        return None, conflict
    supported_quote = "\n".join(lines)
    if kind == "audience":
        if len(WORDS.findall(text)) > 32 or re.search(r"[.!?]\s+[A-Z][a-z]", text):
            return None, "The audience should be one concise description."
        claim, reason = audience_claim(text, evidence.model_copy(update={"quote": supported_quote}))
        return (claim.model_copy(update={"evidence": evidence}) if claim else None), reason
    original = text
    scope_error = feature_scope_conflict(text, evidence, lines)
    if scope_error:
        return None, scope_error
    if kind == "capabilities":
        text = concise_capabilities(capability_wording(text, supported_quote), supported_quote)
        if text != original and (scope_error := feature_scope_conflict(text, evidence, lines)):
            return None, scope_error
        if USAGE_COMMAND.search(text):
            return None, "The proposal gives a usage command rather than describing a capability."
    word_count = len(WORDS.findall(text))
    substantive_product = kind == "product" and word_count >= 6 and len(concepts(text)) >= 3
    if (not substantive(text) and not substantive_product) or word_count > 32 or re.search(r"[.!?]\s+[A-Z][a-z]", text):
        return None, "The proposal must be one concise, substantive sentence."
    if DANGLING_ACTION.search(text):
        return None, "A transitive action is missing the thing it acts on."
    offering = FUNCTIONAL_OFFERING.search(text)
    functional = offering and TECHNICAL.search(offering[0]) and workflow_actions(offering[0])
    if kind == "product" and (AFFILIATION.search(text) or ACTION.match(text) or not (PRODUCT.search(text) or functional)):
        return None, "The product sentence must describe what the company offers."
    context_label = label or (evidence.section or "").rsplit(" / ", 1)[-1]
    if not label and not FEATURE_QUALIFIER.search(context_label):
        context_label = ""
    if not grounded(text, f"{supported_quote}\n{context_label}"):
        return None, "The citation does not cover all parts of the claim."
    reason = "Accepted with claim-level evidence."
    if kind == "capabilities" and len(text) < len(original):
        reason = "Retained a concise subset covered by the citation."
    return Claim(text=text + ".", evidence=evidence), reason


def claim_repairs(text: str, quote: str) -> list[str]:
    """Try short subsets of a proposal without supplying new factual terms."""
    if re.search(r"\b(?:not|never|only|without|except|unless)\b", text, re.I):
        return []
    candidates = []
    support = concepts(quote)
    match = re.match(r"^(.+?\b(?:recall of|helps? users remember|including|such as|with))\s+(.+)$", text, re.I)
    if match and "," in match[2]:
        items = re.split(r",\s*(?:and\s+)?|\s+and\s+", match[2])
        kept = [item for item in items if concepts(item) and concepts(item) <= support][:3]
        if kept:
            listing = " and ".join(kept) if len(kept) < 3 else f"{kept[0]}, {kept[1]}, and {kept[2]}"
            if match[1].lower().endswith("recall of"):
                candidates.append("It helps users recall " + listing)
            else:
                candidates.append(match[1] + " " + listing)
    actions = COORDINATED_ACTIONS.search(text)
    if actions:
        verbs = [verb for verb in re.split(r",\s*(?:and\s+)?|\s+and\s+", actions[1])
                 if concepts(verb) & support]
        if verbs:
            supported_actions = ", ".join(verbs[:-1]) + " and " + verbs[-1] if len(verbs) > 1 else verbs[0]
            direct_object = re.split(r"\s+(?:in|from|on)\s+(?:an? |the )", actions[2], maxsplit=1)[0]
            for obj in dict.fromkeys((actions[2], direct_object)):
                if concepts(obj) & support:
                    candidates.append(f"{text[:actions.start()]}{supported_actions} {obj}")
    # Drop an unsupported appended detail only at a grammatical boundary.
    for boundary in list(re.finditer(r",\s+|\s+and\s+", text, re.I))[-3:][::-1]:
        prefix = text[:boundary.start()].rstrip(" ,;")
        if len(WORDS.findall(prefix)) >= 7:
            candidates.append(prefix)
    return list(dict.fromkeys(candidates))


def assess_claim(text: str, evidence: Evidence | None, kind: str,
                 identity: CompanyIdentity | None = None) -> tuple[Claim | None, str]:
    text = clean_statement(text)
    claim, outcome = check_claim(text, evidence, kind, identity)
    if claim or not evidence or evidence.source_type != "website" or not text:
        return claim, outcome
    conflict, _ = explicit_conflict(text, statements(evidence.quote), urlsplit(evidence.source_url).hostname or "",
                                    identity, concepts, evidence.feature_scope.label if evidence.feature_scope else None)
    if conflict or feature_scope_conflict(text, evidence, statements(evidence.quote)):
        return None, outcome
    candidates = claim_repairs(text, evidence.quote)
    if kind == "audience":
        sentences = statements(text)
        if len(sentences) > 1:
            candidates.insert(0, sentences[0])
    for candidate in candidates:
        repaired, _ = check_claim(candidate, evidence, kind, identity)
        if repaired:
            return repaired, f"Retained a revalidated subset. Original check: {outcome}"
    return None, outcome


def prefer_company_description(product: Claim, sources: list[Source], domain: str) -> Claim:
    if not COMPONENT.search(product.text):
        return product
    identity = company_identity(domain, sources)
    scopes = priced_scopes(sources)
    brand = company_token(domain, identity)
    sites = sorted(
        (item for item in sources if item.source_type == "website"),
        key=lambda item: not bool(re.search(r"/(?:about|company)(?:/|-|$)", urlsplit(item.url).path)),
    )
    for source in sites:
        for index, line in enumerate(source.text.splitlines()[:45]):
            section = source.sections[index] if index < len(source.sections) else ""
            if EXCLUDED.search(section) or EXCLUDED.search(line):
                continue
            for sentence in re.split(r"(?<=[.!?])\s+", line):
                if not re.match(rf"^{brand}\s+(?:is|provides|offers|builds|develops)\b", sentence, re.I):
                    continue
                if COMPONENT.search(sentence) or not PRODUCT.search(sentence):
                    continue
                evidence = Evidence(source_url=source.url, quote=sentence, section=section or None)
                claim, _ = assess_claim(sentence, attach_feature_scope(evidence, scopes), "product", identity)
                if claim:
                    return claim
    return product


def mentions(text: str, name: str) -> bool:
    return bool(re.search(rf"(?<!\w){re.escape(normalized(name))}(?!\w)", normalized(text), re.I))


def associated_statement(evidence: Evidence, name: str, domain: str, official: bool,
                         identity: CompanyIdentity | None = None, role_hint: str | None = None) -> tuple[str, str] | None:
    section = evidence.section or ""
    if len(name.split()) < 2 or not mentions(evidence.quote, name) or EXCLUDED.search(section):
        return None
    entity = company_token(domain, identity)
    person = rf"(?<!\w){re.escape(normalized(name))}(?!\w)"
    # An explicit employer or first-party roster can establish association for
    # a cited job title outside the vocabulary used to discover candidates.
    hinted = normalized(role_hint or "")
    role = rf"(?:{ROLE}|{re.escape(hinted)})" if re.fullmatch(r"[A-Za-z][\w &,/-]{1,70}", hinted) else ROLE
    patterns = (
        rf"{person}[^.!?;]{{0,85}}\b{role}\b\s*(?:at|of|for|@|,|[-:])\s*(?:the\s+)?{entity}",
        rf"{person}[^.!?;]{{0,60}}{entity}(?:['’]s)?\s+(?:current\s+|former\s+)?{role}\b",
        rf"{entity}(?:['’]s)?\s+(?:current\s+|former\s+)?{role}\b[^.!?;]{{0,30}}{person}",
        rf"{person}[^.!?;]{{0,85}}\b(?:co[- ]?founded|founded|started|created)\s+(?:the\s+)?{entity}",
        rf"\b(?:co[- ]?founded|founded|started|created)\s+(?:by\s+)?{person}[^.!?;]{{0,30}}{entity}",
        rf"{entity}[^.!?;]{{0,40}}\b(?:co[- ]?founded|founded|started|created)\s+by\s+[^.!?;]{{0,50}}{person}",
        rf"{person}\s+(?:works? (?:at|for)|joined|is employed by|serves at)\s+(?:the\s+)?{entity}",
    )
    team = official and bool(TEAM.search(section) or any(
        heading.casefold() == "team" for heading in section.split(" / ")
    ) or re.search(
        rf"\bwho (?:makes|builds|runs|leads)\s+{entity}\s*\?", section, re.I,
    ))
    lines = evidence.quote.splitlines()
    for index, line in enumerate(lines[:-1]):
        if normalized(line).casefold() != normalized(name).casefold():
            continue
        presented = re.sub(r"^@[\w.-]+\s*[•·|]\s*", "", normalized(lines[index + 1]))
        if re.match(rf"^(?:former\s+)?{role}\b", presented, re.I) and team:
            local = normalized(presented)
            if EXCLUDED.search(local) or NEGATION.search(local) or MODAL.search(local):
                continue
            if re.search(rf"(?:\b(?:at|for|(?:ceo|cto|founder)\s+of)\s+|@\s*)(?!{entity})[\w.-]+", local, re.I):
                continue
            relationship = ("former" if re.match(r"former\b", local, re.I) else
                            "founder" if re.search(r"\b(?:co[- ]?)?founder\b", local, re.I) else "current")
            return relationship, f"{line}\n{lines[index + 1]}"
    passages = statements(evidence.quote)
    executive_role = role.replace("co[- ]?founder|founder|", "")
    for statement in passages:
        local = normalized(statement)
        if not mentions(local, name) or EXCLUDED.search(local) or NEGATION.search(local) or MODAL.search(local):
            continue
        # Search engines can flatten bylines into the next sentence and join
        # the author's first name to another person's first name.
        if re.search(rf"\b(?:message|letter|note|statement|update|post)\s+from\s+{person}", local, re.I):
            continue
        explicit = any(re.search(pattern, local, re.I) for pattern in patterns)
        team_entry = team and bool(re.match(rf"^{person}\s*[,–—:-]?\s*(?:former\s+)?{role}\b", local, re.I))
        other_employer = re.search(
            rf"\b(?:{role}\s+(?:at|for)|(?:ceo|cto|cfo|coo)\s+of)\s+(?!{entity})[\w-]+",
            local, re.I,
        )
        if not explicit and (not team_entry or other_employer):
            continue
        # An unrelated title in a clause that also establishes founding must
        # not decide the person's relationship with the target company.
        if other_employer:
            local = local[:other_employer.start()] + local[other_employer.end():]
        if re.search(rf"\b(?:former\s+|ex[- ]|previously served as (?:the )?){role}\b", local, re.I):
            return "former", statement
        if re.search(r"\b(?:co[- ]?founder|founder|(?:co[- ]?)?founded)\b", local, re.I) and not re.search(
            r"\b(?:currently|now|serves|runs|leads)\b", local, re.I
        ):
            return "founder", statement
        if re.search(rf"{person}\s+(?:works? (?:at|for)|is employed by)\b", local, re.I) or (
            re.search(executive_role, local, re.I) and (team_entry or re.search(
            rf"\b(?:current|currently|serves|leads)\b|\bis\s+(?:(?:the|our|a)\s+)?{executive_role}\b",
            local, re.I
        ))):
            return "current", statement
        if re.search(r"\b(?:co[- ]?founder|founder|(?:co[- ]?)?founded)\b", local, re.I):
            return "founder", statement
        return "unspecified", statement
    return None


def association(evidence: Evidence, name: str, domain: str, official: bool,
                identity: CompanyIdentity | None = None, role_hint: str | None = None) -> str | None:
    result = associated_statement(evidence, name, domain, official, identity, role_hint)
    return result[0] if result else None


def site_profile_candidates(name: str, sources: list[Source], domain: str,
                            identity: CompanyIdentity | None) -> dict[str, Profile]:
    candidates: dict[str, Profile] = {}
    entity = company_token(domain, identity)
    owners: dict[str, set[str]] = {}
    for source in sources:
        if source.source_type == "website":
            for entry in source.profiles:
                if entry.get("person"):
                    owners.setdefault(entry["url"], set()).add(normalized(entry["person"]).casefold())
    for source in sources:
        if source.source_type != "website":
            continue
        for profile in source.profiles:
            label = profile.get("label", "")
            context = profile.get("context", "")
            person = profile.get("person", "")
            role = profile.get("role", "")
            section = profile.get("section", "")
            card = profile.get("card", "")
            if EXCLUDED.search(" ".join((section, card or context))):
                continue
            same_person = normalized(person).casefold() == normalized(name).casefold()
            named_label = re.fullmatch(rf"(?:LinkedIn(?: profile)? (?:of|for) )?{re.escape(name)}"
                                       r"(?:[’']s LinkedIn(?: profile)?)?", label, re.I)
            url = canonical_linkedin_url(profile["url"])
            foreign_role = re.search(rf"\b(?:at|for|(?:ceo|cto|founder)\s+of)\s+(?!{entity})[\w.-]+", role, re.I)
            if (not url or len(owners.get(profile["url"], ())) > 1 or foreign_role
                    or (person and not same_person) or not (same_person or named_label)):
                continue
            candidates[url] = Profile(
                url=url, source_url=source.url, method="first_party_link",
                evidence=Evidence(source_url=source.url, quote=f"{card or label}\nOutbound LinkedIn: {url}",
                                  section=section or None),
            )
    return candidates


def site_contacts(sources: list[Source], domain: str) -> list[Contact]:
    contacts: dict[str, Contact] = {}
    for source in sources:
        if source.source_type != "website":
            continue
        for email in source.emails:
            context = source.contact_context.get(email, "")
            if email.casefold() not in {token.casefold() for token in EMAIL.findall(context)}:
                continue
            local, host = email.rsplit("@", 1)
            if host != domain and not host.endswith(f".{domain}"):
                continue
            local_label = local.replace("-", " ").replace(".", " ").replace("_", " ")
            purpose = next((name for name, pattern in PURPOSE.items()
                            if re.search(rf"\b(?:{pattern})\b", local_label, re.I)), None)
            if purpose is None:
                found = [name for name, pattern in PURPOSE.items()
                         if re.search(rf"\b(?:{pattern})\b", context, re.I)]
                purpose = found[0] if len(found) == 1 else None
            contact = Contact(email=email, source_url=source.url, purpose=purpose, evidence=Evidence(
                source_url=source.url, quote=context,
            ))
            existing = contacts.get(email)
            if existing is None or (existing.purpose is None and purpose is not None):
                contacts[email] = contact
    return list(contacts.values())


def missing_fields(company: Company) -> list[str]:
    missing = [field for field in ("overview", "target_audience", "contacts", "leadership")
               if not getattr(company, field)]
    if company.leadership and any(leader.role is None for leader in company.leadership):
        missing.append("some leadership roles")
    if company.leadership and any(leader.linkedin is None for leader in company.leadership):
        missing.append("some LinkedIn profiles")
    if company.contacts and any(contact.purpose is None for contact in company.contacts):
        missing.append("some contact purposes")
    return missing


def merge_audiences(*groups: list[Audience]) -> list[Audience]:
    unique = {}
    for audience in (item for group in groups for item in group):
        # Separate plan labels keep a supported tier from overwriting another.
        key = (audience.scope, (audience.scope_label or "").casefold(),
               frozenset(concepts(audience.text)))
        if key not in unique or audience_rank(audience) > audience_rank(unique[key]):
            unique[key] = audience
    return sorted(unique.values(), key=audience_rank, reverse=True)[:8]


def site_audiences(sources: list[Source]) -> list[Audience]:
    """Keep the explicitly supported segments, with a workflow inference as a fallback."""
    inferred = None
    segments = []
    identity = company_identity(urlsplit(sources[0].url).hostname or "", sources) if sources else None
    for source in sources:
        if source.source_type != "website":
            continue
        for index, line in enumerate(source.text.splitlines()):
            section = source.sections[index] if index < len(source.sections) else ""
            if EXCLUDED.search(section) or EXCLUDED.search(line) or BILLING_LINE.search(line):
                continue
            explicit = re.match(r"^(?:built for |designed for |for )(.{8,155})$", line, re.I)
            source_stated = line if len(line) <= 175 and AUDIENCE_DIRECT.search(line) else None
            if explicit or source_stated:
                audience, _ = assess_claim(explicit[1] if explicit else source_stated, Evidence(
                    source_url=source.url, quote=line, section=section or None,
                ), "audience", identity)
                if audience and not audience.inferred:
                    segments.append(audience.model_copy(update={"text": audience.text[0].upper() + audience.text[1:]}))
            workflow = re.match(r"^(start|build|create|develop|deploy|test)\s+([^.!?;]+)", line, re.I)
            if inferred or not workflow or not TECHNICAL.search(workflow[0]) or len(workflow[0]) > 145:
                continue
            actor = "Developers" if re.search(r"\b(?:apis?|databases?|postgres(?:ql)?|sql|code)\b", line, re.I) else "Teams"
            activity = re.sub(r"\bits\s+APIs\b", "the service's APIs", clean_statement(workflow[0]), flags=re.I)
            inferred, _ = assess_claim(f"{actor} who {activity[0].lower()}{activity[1:]}", Evidence(
                source_url=source.url, quote=workflow[0], section=section or None,
            ), "audience", identity)
    return merge_audiences(segments or ([inferred] if inferred else []))


def site_audience(sources: list[Source]) -> Audience | None:
    candidates = site_audiences(sources)
    return candidates[0] if candidates else None


def extractive_overview(company: Company, sources: list[Source], domain: str) -> Overview | None:
    """Build or complete an overview from separately verified website passages."""
    parts = {fragment.kind: fragment.claim for fragment in company.overview_fragments}
    if company.overview:
        return None
    identity = company_identity(domain, sources)
    scopes = priced_scopes(sources)
    brand = company_token(domain, identity)
    candidates = {kind: [(-1, parts[kind])] if kind in parts else [] for kind in ("product", "capabilities")}
    for source in sources:
        path = urlsplit(source.url).path
        if source.source_type != "website" or re.search(
            r"/(?:blog|news|support|legal|pricing|plans)(?:/|$)", path, re.I,
        ):
            continue
        recruiting = bool(re.search(r"/(?:careers|jobs)(?:/|$)", path, re.I))
        display_name = identity.display_name
        if "product" not in parts and not path.strip("/"):
            title = re.split(r"\s*\|\s*|\s+[–—-]\s+", source.title, maxsplit=1)
            if len(title) == 2 and re.fullmatch(brand, title[0].strip(), re.I):
                descriptor = title[1].strip()
                if (re.match(r"^(?:a|an|the)\s+", descriptor, re.I)
                        and PRODUCT.search(descriptor) and len(concepts(descriptor)) >= 2):
                    evidence = Evidence(source_url=source.url, quote=source.title, section="Page title")
                    text = f"{display_name} is {descriptor[0].lower()}{descriptor[1:]}"
                    if claim := assess_claim(text, evidence, "product", identity)[0]:
                        candidates["product"].append((1, claim))
        for index, line in enumerate(source.text.splitlines()[:160]):
            section = source.sections[index] if index < len(source.sections) else ""
            if (EXCLUDED.search(section) or EXCLUDED.search(line) or line.startswith(('"', "“", "@"))
                    or re.search(r"\b(?:join the community|what (?:our |the )?community (?:says|has to say)|"
                                 r"trusted by|customer reviews)\b", section, re.I)):
                continue
            for sentence in re.split(r"(?<=[.!?])\s+", line):
                statement = clean_statement(sentence)
                if not statement or len(WORDS.findall(statement)) > 32:
                    continue
                evidence = Evidence(source_url=source.url, quote=sentence, section=section or None)
                evidence = attach_feature_scope(evidence, scopes)
                if "product" not in parts and PRODUCT.search(statement):
                    text = None
                    priority = 0
                    if re.match(rf"^{brand}\s+(?:is\s+(?:an?|the)|provides|offers|builds|makes|develops)\b",
                                statement, re.I):
                        if not re.search(r"\b(?:I|my|me|best (?:product|app|tool) experience)\b", statement, re.I):
                            text = statement
                    elif not recruiting and re.match(r"^(?:each|every) project (?:is|includes|gets|starts with)\b", statement, re.I):
                        text = re.sub(r"\bproject\b", f"{display_name} project", statement.split(",")[0], count=1, flags=re.I)
                        priority = 2
                    elif not recruiting and re.match(r"^(?:build|create|develop|deploy)\b", statement, re.I):
                        text = f"{display_name} provides tools to {statement[0].lower()}{statement[1:]}"
                        priority = 2
                    if text and (claim := assess_claim(text, evidence, "product", identity)[0]):
                        candidates["product"].append((priority, claim))
                if "capabilities" not in parts and not recruiting:
                    text = None
                    priority = 1
                    if re.match(r"^(?:it|the platform|the product)\s+(?:provides|offers|supports|includes|lets)\b", statement, re.I):
                        text = statement
                        priority = 0
                    elif ACTION.match(statement) and len(
                        concepts(statement) - workflow_actions(statement) - {"minute", "second", "hour", "fast", "quickly"}
                    ) >= 2:
                        text = capability_wording(statement, sentence)
                        text = re.sub(r"\byour\b", "their", text, flags=re.I)
                        text = re.sub(r"\beverything from (.+?),?\s+to\s+(.+)$", r"\1, plus \2", text, flags=re.I)
                    if text and (claim := assess_claim(text, evidence, "capabilities", identity)[0]):
                        candidates["capabilities"].append((priority, claim))
    details = sorted(candidates["capabilities"], key=lambda item: (
        item[0], -min(4, len(concepts(item[1].text) - workflow_actions(item[1].text))),
    ))
    for _, product in sorted(candidates["product"], key=lambda item: item[0]):
        for _, detail in details:
            # Prefer a separate passage and reject descriptions that merely
            # expand the same introductory sentence.
            if product.evidence.quote != detail.evidence.quote and distinct_capabilities(product, detail):
                return Overview(product=product, capabilities=detail, text=f"{product.text} {detail.text}")
    if not parts:
        for kind in ("product", "capabilities"):
            if candidates[kind]:
                _, claim = min(candidates[kind], key=lambda item: item[0])
                company.overview_fragments = [OverviewFragment(kind=kind, claim=claim)]
                break
    return None


def score(company: Company, pages: int, limitations: list[str]) -> Confidence:
    fields = [company.overview, company.target_audience, company.contacts, company.leadership]
    completeness = sum(bool(item) for item in fields) / 4
    quality = []
    if company.overview:
        quality.extend([0.9, 0.9])
    else:
        quality.extend(0.9 for _ in company.overview_fragments)
    if company.target_audience:
        quality.append(0.75 if company.target_audience.inferred else 0.9)
    quality.extend(1 if contact.purpose else 0.8 for contact in company.contacts)
    quality.extend(
        (0.9 if leader.evidence.source_type == "website" else 0.7) * (1 if leader.role else 0.8)
        for leader in company.leadership
    )
    quality.extend(0.9 if leader.linkedin.evidence.source_type == "website" else 0.7
                   for leader in company.leadership if leader.linkedin)
    evidence_quality = sum(quality) / len(quality) if quality else 0
    retrieval = max(0, min(pages / 4, 1) - min(len(limitations) * 0.12, 0.48))
    value = completeness * (0.85 * evidence_quality + 0.15 * retrieval)
    return Confidence(
        score=round(value, 2), evidence_quality=round(evidence_quality, 2),
        field_completeness=completeness, retrieval_quality=round(retrieval, 2),
        missing_fields=missing_fields(company),
        explanation=f"Core field completeness × (85% evidence strength + 15% retrieval quality). "
        f"{round(completeness * 4)} of 4 core fields supported across {pages} website pages. "
        f"{len(limitations)} recorded retrieval limitations. Evidence strength weights source type and attribution checks.",
    )


def verified_leader(proposal, records: list[Record], domain: str,
                    identity: CompanyIdentity | None = None) -> Leader | None:
    resolved = resolve(proposal, records)
    if not resolved:
        return None
    evidence, record = resolved
    official = record.source.source_type == "website" or (
        company_host(urlsplit(record.source.url).hostname) == domain
    )
    attributed = associated_statement(evidence, proposal.name, domain, official, identity, proposal.role)
    if not attributed:
        return None
    relationship, statement = attributed
    role = proposal.role.strip()
    role_linked = role and mentions(statement, role)
    if role_linked:
        entity = company_token(domain, identity)
        attached = rf"(?<!\w){re.escape(normalized(role))}(?!\w)\s+(?:at|of|for)\s+(?:the\s+)?"
        local = normalized(statement)
        if re.search(rf"{attached}(?!{entity})[\w-]+", local, re.I):
            role_linked = bool(re.search(rf"{attached}{entity}", local, re.I))
    return Leader(name=proposal.name.strip(), role=role if role_linked else None,
                  relationship=relationship, evidence=evidence.model_copy(update={"quote": statement}))
