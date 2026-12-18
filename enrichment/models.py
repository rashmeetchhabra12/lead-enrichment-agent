from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator


class StrictOutput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class FeatureScope(StrictOutput):
    label: str
    quote: str
    source_url: str


class Evidence(StrictOutput):
    source_url: str
    quote: str
    section: str | None = None
    source_type: Literal["website", "search"] = "website"
    publisher: str | None = None
    original_url: str | None = None
    feature_scope: FeatureScope | None = None


class Claim(StrictOutput):
    text: str
    evidence: Evidence


class Audience(Claim):
    inferred: bool = False
    scope: Literal["company", "plan", "use_case", "unspecified"] = "unspecified"
    scope_label: str | None = None


class CompanyIdentity(StrictOutput):
    display_name: str
    aliases: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)


class Overview(StrictOutput):
    product: Claim
    capabilities: Claim
    text: str

    @model_validator(mode="after")
    def consistent_text(self):
        if self.text != f"{self.product.text} {self.capabilities.text}":
            raise ValueError("overview text must match the two cited sentences")
        return self


class OverviewFragment(StrictOutput):
    kind: Literal["product", "capabilities"]
    claim: Claim


class Contact(StrictOutput):
    email: str
    source_url: str
    purpose: str | None = None
    evidence: Evidence | None = None


class Profile(StrictOutput):
    url: str
    source_url: str
    evidence: Evidence
    method: Literal["first_party_link", "indexed_profile", "public_evidence_chain"] | None = None
    corroboration: list[Evidence] = Field(default_factory=list)


class Leader(StrictOutput):
    name: str
    role: str | None
    relationship: Literal["current", "founder", "former", "unspecified"]
    evidence: Evidence
    corroboration: list[Evidence] = Field(default_factory=list)
    linkedin: Profile | None = None
    linkedin_status: Literal["verified", "ambiguous", "insufficient_evidence", "budget_exhausted"] | None = None


class Confidence(StrictOutput):
    score: float = Field(ge=0, le=1)
    evidence_quality: float = Field(ge=0, le=1)
    field_completeness: float = Field(ge=0, le=1)
    retrieval_quality: float = Field(ge=0, le=1)
    missing_fields: list[str]
    explanation: str


class Company(StrictOutput):
    identity: CompanyIdentity | None = None
    overview: Overview | None = None
    overview_fragments: list[OverviewFragment] = Field(default_factory=list)
    target_audience: Audience | None = None
    audience_segments: list[Audience] = Field(default_factory=list)
    contacts: list[Contact] = Field(default_factory=list)
    leadership: list[Leader] = Field(default_factory=list)
    confidence: Confidence | None = None


class LineReference(StrictOutput):
    source_id: int
    first_line: int
    last_line: int


class ProposedClaim(LineReference):
    text: str


class ProposedLeader(LineReference):
    name: str
    role: str


class GroqExtraction(StrictOutput):
    product: ProposedClaim
    capabilities: ProposedClaim
    target_audience: ProposedClaim
    leadership: list[ProposedLeader]


class SourceSummary(BaseModel):
    url: str
    title: str
    source_type: Literal["website", "search"] = "website"
    publisher: str | None = None
    original_url: str | None = None


class Attempt(BaseModel):
    provider: Literal["groq", "tavily"]
    status: str = "started"
    elapsed_seconds: float | None = None
    retry: bool = False
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    cached_input_tokens: int | None = None
    search_credits: float | None = None


class Usage(BaseModel):
    model: str | None = None
    attempts: list[Attempt] = Field(default_factory=list)
    reserved_token_budget: int = 0
    pricing: dict = Field(default_factory=dict)
    search_pricing: dict = Field(default_factory=dict)
    billing_plans: dict[str, str] = Field(default_factory=dict)

    @computed_field
    @property
    def totals(self) -> dict:
        groq = [attempt for attempt in self.attempts if attempt.provider == "groq"]
        search = [attempt for attempt in self.attempts if attempt.provider == "tavily"]

        def sum_known(attempts: list[Attempt], field: str) -> int | float | None:
            known = [value for item in attempts if (value := getattr(item, field)) is not None]
            return sum(known) if known else (None if attempts else 0)

        input_tokens = sum_known(groq, "input_tokens")
        output_tokens = sum_known(groq, "output_tokens")
        cached = sum_known(groq, "cached_input_tokens")
        estimate = None
        if input_tokens is not None and output_tokens is not None and groq and self.pricing:
            discount = cached or 0
            estimate = round((
                (input_tokens - discount) * self.pricing["input_per_million"]
                + discount * self.pricing["cached_input_per_million"]
                + output_tokens * self.pricing["output_per_million"]
            ) / 1_000_000, 8)
        unknown = sum(item.input_tokens is None or item.output_tokens is None for item in groq)
        credits = sum_known(search, "search_credits")
        return {
            "groq_calls": len(groq),
            "groq_retries": sum(item.retry for item in groq),
            "reported_input_tokens": input_tokens,
            "reported_output_tokens": output_tokens,
            "reported_total_tokens": sum_known(groq, "total_tokens"),
            "reported_cached_input_tokens": cached,
            "groq_calls_with_unknown_usage": unknown,
            "list_price_estimate_usd": estimate,
            "list_price_estimate_partial": estimate is not None and bool(unknown or any(
                item.cached_input_tokens is None for item in groq
            )),
            "free_plan_groq_charge_usd": 0 if groq and self.billing_plans.get("groq") == "free" else None,
            "search_calls": len(search),
            "search_retries": sum(item.retry for item in search),
            "reported_search_credits": credits,
            "search_list_price_estimate_usd": round(credits * self.search_pricing["per_credit"], 8)
            if search and credits is not None and self.search_pricing else None,
            "search_calls_with_unknown_usage": sum(item.search_credits is None for item in search),
            "free_plan_search_charge_usd": 0 if search and self.billing_plans.get("tavily") == "free" else None,
        }


class Action(BaseModel):
    kind: str
    target: str
    reason: str
    outcome: str


class ClaimReview(BaseModel):
    field: str
    proposed_text: str
    evidence: Evidence | None = None
    line_reference: tuple[int, int, int]
    pass_number: int
    outcome: str


class DomainResult(BaseModel):
    domain: str
    sources: list[SourceSummary] = Field(default_factory=list)
    company: Company | None = None
    error: str | None = None
    warnings: list[str] = Field(default_factory=list)
    actions: list[Action] = Field(default_factory=list)
    claim_reviews: list[ClaimReview] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    elapsed_seconds: float | None = None
    status: Literal["pending", "completed", "partial", "failed"] = "pending"

    @computed_field
    @property
    def counts(self) -> dict[str, int]:
        return {
            "pages": sum(source.source_type == "website" for source in self.sources),
            "contacts": len(self.company.contacts) if self.company else 0,
            "leaders": len(self.company.leadership) if self.company else 0,
            "linkedin_profiles": sum(leader.linkedin is not None for leader in self.company.leadership)
            if self.company else 0,
        }


class RunResult(BaseModel):
    run_id: str
    started_at: datetime
    finished_at: datetime | None = None
    mode: Literal["crawl", "enrichment"]
    search_enabled: bool
    budgets: dict
    results: list[DomainResult]

    @computed_field
    @property
    def summary(self) -> dict[str, int]:
        return {
            "domains": len(self.results),
            **{status: sum(item.status == status for item in self.results)
               for status in ("pending", "completed", "partial", "failed")},
            **{field: sum(item.counts[field] for item in self.results)
               for field in ("pages", "contacts", "leaders", "linkedin_profiles")},
        }
