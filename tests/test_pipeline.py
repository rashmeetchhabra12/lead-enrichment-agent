import json
import tempfile
import unittest
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from time import monotonic
from unittest.mock import patch

import httpx
from groq import AsyncGroq
from playwright.async_api import async_playwright

from enrichment.browser import READ_PAGE, CrawlError, Source, discovery_links, homepage_url, make_source, pagination_links, read_source
from enrichment.evidence import (
    Record, assess_claim, audience_claim, distinct_capabilities, extractive_overview, grounded, score, site_audience, site_contacts,
    verified_leader,
)
from enrichment.extraction import ExtractionError, extract, pricing, verify
from enrichment.models import (
    Attempt, Claim, Company, DomainResult, Evidence, GroqExtraction, Leader, OverviewFragment, ProposedLeader,
    RunResult, Usage,
)
from enrichment.pipeline import BUDGETS, choose_page, duplicates, enrich_domain, merge_company, now, run, unresolved_warnings
from enrichment.search import SearchError, cross_source_evidence, search, unique_profile


DOMAIN = "fixture.example"
URL = f"https://{DOMAIN}/about"
PRODUCT = "Fixture provides a database platform for storing and querying records."
CAPABILITIES = "Developers can run SQL queries and receive real-time data updates."
FOUNDER = "Avery Sample founded Fixture."
SITE = Source(
    URL, "About Fixture", "\n".join([PRODUCT, CAPABILITIES, FOUNDER]), ["legal@fixture.example"], [],
    ["Product", "Capabilities", "The founders"],
    contact_context={"legal@fixture.example": "Talk to sales. Legal inquiries: legal@fixture.example"},
)


def citation(line: int) -> dict:
    return {"source_id": 1, "first_line": line, "last_line": line}


def payload() -> dict:
    return {
        "product": {"text": PRODUCT, **citation(1)},
        "capabilities": {"text": CAPABILITIES, **citation(2)},
        "target_audience": {"text": "Developers running SQL queries on changing data.", **citation(2)},
        "leadership": [{"name": "Avery Sample", "role": "", **citation(3)}],
    }


class BrowserTests(unittest.IsolatedAsyncioTestCase):
    def test_pagination_stays_in_collection_and_preserves_cursor(self):
        current = URL + "?page=2"
        links = [{"url": url, "next": True} for url in (
            URL + "?page=2&utm_source=nav",
            URL + "?cursor=a%2Bb#content",
            URL + "/page/3/",
            f"https://{DOMAIN}/careers?page=3",
            "https://other.example/about?page=3",
            f"https://user@{DOMAIN}/about?page=3",
        )]
        self.assertEqual(pagination_links(links, current), [URL + "?cursor=a%2Bb", URL + "/page/3/"])

    def test_homepage_validation_and_adaptive_page_selection(self):
        self.assertEqual(homepage_url(" HTTPS://Example.COM/ "), "https://example.com/")
        for invalid in ("127.0.0.1", "example.com:8080", "example.com/team", "https://a@b.com"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                homepage_url(invalid)
        links = [f"https://{DOMAIN}/pricing", f"https://{DOMAIN}/executive-team", f"https://{DOMAIN}/contact"]
        self.assertEqual(choose_page(URL, links, set(), ["leadership", "audience"]), (links[1], "leadership"))
        self.assertEqual(choose_page(URL, links, {f"{DOMAIN}/executive-team"}, ["audience"]), (links[0], "audience"))

    def test_skips_localized_and_redundant_pricing_and_keeps_new_evidence(self):
        links = [f"https://{DOMAIN}/jp/pricing", f"https://{DOMAIN}/pricing/get-started-plans",
                 f"https://{DOMAIN}/customers", f"https://{DOMAIN}/legal/product-terms",
                 f"https://{DOMAIN}/features"]
        seen = {f"{DOMAIN}/pricing"}
        self.assertEqual(choose_page(URL, links, seen, ["leadership", "audience"]), (links[2], "audience"))
        self.assertIsNone(choose_page(URL, links[:2], seen, ["audience"], allow_guess=False))
        self.assertEqual(choose_page(URL, links[:2], seen, ["leadership"]), (f"https://{DOMAIN}/team", "leadership"))
        self.assertEqual(choose_page(URL, links, seen, ["overview"]), (links[4], "overview"))
        replica = Source(f"https://{DOMAIN}/replica", "Fixture", SITE.text, SITE.emails, [])
        self.assertTrue(duplicates(replica, SITE))
        replica.emails = [*SITE.emails, "sales@fixture.example"]
        self.assertFalse(duplicates(replica, SITE))

    async def test_dom_hydration_headings_discovery_and_page_errors(self):
        async with async_playwright() as pw, await (await pw.chromium.launch()).new_context() as context:
            page = await context.new_page()
            await page.route(URL, lambda route: route.fulfill(
                content_type="text/html",
                body="""<title>Fixture</title>
                <link rel="next" href="/about?page=2">
                <nav><a href="/team/#staff">Team</a><a href="https://other.example/team">Team</a>
                Navigation only</nav>
                <main id="content"><h2>Customer testimonials</h2><svg><text>Vector text</text></svg></main>
                <footer><span>8888</span><span>legal@fixture.example</span>
                <a href="mailto:hello@fixture.example">Email us</a></footer>
                <script>setTimeout(() => {
                  document.querySelector('#content').insertAdjacentHTML('beforeend',
                    '<p>Avery Sample is the founder.</p>' +
                    '<a href="https://linkedin.com/in/avery-sample/?trk=test">Avery Sample</a>');
                }, 50);</script>""",
            ))
            await page.goto(URL)
            await page.get_by_text("Avery Sample is the founder.").wait_for()
            data = await page.evaluate(READ_PAGE)
            source = make_source(URL, data)
            self.assertEqual(source.sections[1], "Customer testimonials")
            for unwanted in ("Navigation only", "Vector text", "Email us", "setTimeout"):
                self.assertNotIn(unwanted, source.text)
            self.assertEqual(source.emails, ["hello@fixture.example", "legal@fixture.example"])
            self.assertEqual(source.profiles[0]["url"], "https://www.linkedin.com/in/avery-sample/")
            self.assertEqual(discovery_links(data["links"], URL), [f"https://{DOMAIN}/team/"])
            self.assertEqual(make_source(URL, data).next_pages, [URL + "?page=2"])
            await context.route("**/missing", lambda route: route.fulfill(status=404))
            await context.route("**/blocked", lambda route: route.fulfill(status=403))
            for path, error in [("missing", "HTTP 404"), ("blocked", "HTTP 403")]:
                with self.assertRaisesRegex(CrawlError, error) as failure:
                    await read_source(context, f"https://{DOMAIN}/{path}", DOMAIN)
                self.assertFalse(failure.exception.retryable)


class EvidenceTests(unittest.TestCase):
    def test_concrete_workflows_and_product_quality_are_separate_from_audience_scope(self):
        quote = Evidence(source_url=URL, quote="Fixture helps over 2.5 million developers write, run and share code online.")
        audience, _ = audience_claim("The service is used by over 2.5 million developers who need to code online.", quote)
        self.assertIsNotNone(audience)
        self.assertFalse(audience.inferred)
        self.assertIsNotNone(assess_claim(quote.quote, quote, "product")[0])
        grade = Evidence(
            source_url=URL,
            quote="The goal is to make enterprise-grade AI and automation accessible to businesses.",
        )
        self.assertIsNotNone(audience_claim(grade.quote, grade)[0])
        self.assertIsNone(audience_claim("Enterprises looking to adopt enterprise-grade AI and automation.", grade)[0])
        self.assertIsNone(audience_claim("Businesses looking to adopt enterprise-grade encryption.", grade)[0])

    def test_inferred_candidate_with_direct_actor_evidence_replaces_fallback(self):
        weaker, _ = audience_claim(
            "Developers who build tools using its APIs to run code.",
            Evidence(source_url=URL, quote="Build tools using our APIs to run code."),
        )
        stronger, _ = audience_claim(
            "Developers who write, run and share code online.",
            Evidence(source_url=URL, quote="Many developers write, run and share code online with Fixture."),
        )
        self.assertTrue(weaker.inferred and stronger.inferred)
        company = Company(target_audience=weaker, contacts=site_contacts([SITE], DOMAIN))
        merge_company(company, Company(target_audience=stronger))
        merge_company(company, Company(target_audience=weaker))
        self.assertEqual(company.target_audience, stronger)
        self.assertEqual(len(company.contacts), 1)

    def test_claim_repair_preserves_objects_citations_and_clean_prose(self):
        memory = Evidence(source_url=URL, quote="Fixture helps you remember\npeople\nplaces\nconversations")
        claim, reason = assess_claim(
            "The system enables recall of people, places, conversations, notes, and recipes.", memory, "capabilities",
        )
        self.assertEqual(claim.text, "It helps users recall people, places, and conversations.")
        self.assertEqual(claim.evidence, memory)
        self.assertIn("revalidated subset", reason)
        self.assertIsNone(assess_claim("The system guarantees encrypted storage for recipes.", memory, "capabilities")[0])
        writing = Evidence(source_url=URL, quote="Fixture helps developers write code online.")
        product, _ = assess_claim(
            "Fixture provides an online platform that lets users write, run, and share code in a web browser.",
            writing, "product",
        )
        self.assertTrue(product.text.endswith("write code."))
        api = Evidence(source_url=URL, quote="Build integrations by calling our APIs to run code and read reports etc.,")
        prose, _ = assess_claim(api.quote, api, "capabilities")
        self.assertIn("its APIs", prose.text)
        self.assertNotIn("our APIs", prose.text)
        self.assertFalse(prose.text.endswith(".,."))
        same_fact = Claim(text="It enables execution of code with APIs and retrieval of reports.", evidence=api)
        original = Claim(text="It offers APIs to run code and read reports.", evidence=api)
        self.assertFalse(distinct_capabilities(original, same_fact))

    def test_quality_is_capped_by_complete_fields_and_testimonials_stay_excluded(self):
        fragment = OverviewFragment(kind="product", claim=Claim(
            text=PRODUCT, evidence=Evidence(source_url=URL, quote=PRODUCT),
        ))
        company = Company(overview_fragments=[fragment])
        rated = score(company, 4, [])
        self.assertEqual(rated.evidence_quality, 0.9)
        self.assertEqual(rated.field_completeness, 0)
        self.assertEqual(rated.score, 0)
        company.contacts = site_contacts([SITE], DOMAIN)
        self.assertLessEqual(score(company, 4, []).score, 0.25)
        testimonial = Record(SITE, ["Avery Sample is CEO of Fixture."], ["Customer testimonials"])
        proposal = ProposedLeader(name="Avery Sample", role="CEO", **citation(1))
        self.assertIsNone(verified_leader(proposal, [testimonial], DOMAIN))

    def test_audience_accepts_source_backed_work_and_labels_narrow_inference(self):
        explicit = Evidence(source_url=URL, quote="For individuals building and testing APIs.")
        audience, _ = audience_claim("Individuals who are building and testing APIs.", explicit)
        self.assertIsNotNone(audience)
        self.assertFalse(audience.inferred)
        workflow = Evidence(source_url=URL, quote="Start your project with a PostgreSQL database.")
        audience, _ = audience_claim("Developers who build projects with a Postgres database.", workflow)
        self.assertIsNotNone(audience)
        self.assertTrue(audience.inferred)
        for text in ("Medical teams building projects with a PostgreSQL database.",
                     "Developers who build web and mobile applications with a PostgreSQL database.",
                     "Developers who build projects for fraud detection with a PostgreSQL database."):
            with self.subTest(text=text):
                self.assertIsNone(audience_claim(text, workflow)[0])
        billing = Evidence(source_url=URL, quote="For agents. Pay only for what your agent uses.")
        self.assertIsNone(audience_claim("For agents - Pay only for what your agent uses.", billing)[0])
        inferred = Source(URL, "Fixture", "Build in a weekend.\nStart your project with a PostgreSQL database.", [], [])
        self.assertTrue(site_audience([inferred]).inferred)
        stated = Source(f"https://{DOMAIN}/pricing", "Pricing", explicit.quote, [], [])
        self.assertFalse(site_audience([inferred, stated]).inferred)

    def test_capability_prose_and_final_warnings_after_recovery(self):
        evidence = Evidence(source_url=URL, quote="Easily write custom code without deploying or scaling servers.")
        capability, _ = assess_claim(evidence.quote, evidence, "capabilities")
        self.assertEqual(capability.text, "It lets users write custom code without deploying or scaling servers.")
        self.assertIsNone(assess_claim("Build in a weekend.", evidence, "product")[0])
        record = Record(SITE, SITE.text.splitlines(), SITE.sections)
        reviews = []
        proposed = payload()
        proposed["target_audience"]["text"] = "Pay only for what your agent uses."
        company, _ = verify(GroqExtraction.model_validate(proposed), [record], [SITE], DOMAIN, reviews)
        self.assertTrue(any("audience" in warning for warning in unresolved_warnings(company)))
        self.assertTrue(any("billing" in review.outcome for review in reviews if review.field == "audience"))
        recovered = Source(URL, "Fixture", "For individuals building and testing APIs.", [], [])
        company.target_audience = site_audience([recovered])
        self.assertFalse(any("audience" in warning for warning in unresolved_warnings(company)))
        self.assertEqual(len(reviews), 3)
        features = Evidence(
            source_url=URL, quote="Database client\nMulti-protocol support\nBuilt-in authentication\n"
            "Response visualization\nCookie management",
        )
        verbose = "Fixture provides a database client with multi-protocol support, built-in authentication, response visualization, cookie and certificate management."
        capability, reason = assess_claim(verbose, features, "capabilities")
        self.assertEqual(capability.text, "Fixture provides a database client with multi-protocol support and built-in authentication.")
        self.assertIn("subset", reason)
        cli = Evidence(source_url=URL, quote="Run fixture skills status to keep skills current.")
        self.assertIsNone(assess_claim(cli.quote, cli, "capabilities")[0])
        pitch = Evidence(source_url=URL, quote="Fixture provides a full Postgres database for every project.")
        statement = "Fixture provides a full Postgres database for every project, offering the world's most trusted database."
        self.assertEqual(assess_claim(statement, pitch, "product")[0].text, pitch.quote)
        vague_scale = Evidence(source_url=URL, quote="Scale to millions. Start your project with a Postgres database.")
        self.assertIsNone(audience_claim("Developers who start projects with a Postgres database and scale to millions of users.", vague_scale)[0])

    def test_slogans_and_unsupported_capabilities_are_rejected_but_other_fields_survive(self):
        record = Record(SITE, SITE.text.splitlines(), SITE.sections)
        good = GroqExtraction.model_validate(payload())
        result, _ = verify(good, [record], [SITE], DOMAIN)
        self.assertIsNotNone(result.overview)
        self.assertTrue(grounded("The database allows developers to query records.", PRODUCT))
        for sentences in (
            ("Build in a weekend.", "Scale to millions."),
            (PRODUCT, "Developers can run SQL queries and receive encrypted real-time data updates with SOC 2 compliance."),
        ):
            proposed = payload()
            proposed["product"]["text"], proposed["capabilities"]["text"] = sentences
            result, warnings = verify(GroqExtraction.model_validate(proposed), [record], [SITE], DOMAIN)
            self.assertIsNone(result.overview)
            self.assertIsNotNone(result.target_audience)
            self.assertTrue(warnings)
            self.assertEqual(result.contacts[0].purpose, "legal")
        result.confidence = score(result, 3, ["Search disabled"])
        self.assertIn("overview", result.confidence.missing_fields)
        self.assertLess(result.confidence.score, score(result, 4, []).score)
        repaired_source = Source(URL, "Fixture", "Add SQL queries and receive real-time data updates.", [], [])
        repaired = extractive_overview(result, [repaired_source], DOMAIN)
        self.assertIsNotNone(repaired)
        self.assertNotIn("encryption", repaired.text.lower())
        self.assertIn("SQL queries", repaired.capabilities.evidence.quote)

        duplicate = payload()
        duplicate["capabilities"] = duplicate["product"]
        duplicate["target_audience"] = {"text": "Pay only for what your agent uses.", **citation(4)}
        with_pricing = Record(SITE, [*record.lines, "Pay only for what your agent uses."], [*record.sections, "Pricing"])
        repeated, _ = verify(GroqExtraction.model_validate(duplicate), [with_pricing], [SITE], DOMAIN)
        self.assertIsNone(repeated.overview)
        self.assertIsNone(repeated.target_audience)

    def test_testimonials_unrelated_employers_and_role_status(self):
        def leader(line, section, title):
            record = Record(SITE, [line], [section])
            proposed = ProposedLeader(name="Avery Sample", role=title, **citation(1))
            return verified_leader(proposed, [record], DOMAIN)

        self.assertIsNone(leader("Avery Sample is CEO of Fixture.", "Customer testimonials", "CEO"))
        self.assertIsNone(leader("Avery Sample is CEO of OutsideCo.", "Our leadership", "CEO"))
        self.assertIsNone(leader("Avery Sample is CEO of OutsideCo.", "Partners", "CEO"))
        self.assertEqual(leader(FOUNDER, "The founders", "").relationship, "founder")
        self.assertIsNone(leader(FOUNDER, "The founders", "CEO").role)
        self.assertEqual(leader("Avery Sample is CEO of Fixture.", "Our leadership", "CEO").relationship, "current")
        self.assertEqual(leader("Avery Sample is the former CTO of Fixture.", "Company history", "former CTO").relationship,
                         "former")
        history = "Avery Sample, Fixture's CEO and co-founder, built the platform. Avery's former colleague Morgan Doe joined afterward."
        self.assertEqual(leader(history, "The founders", "CEO and co-founder").relationship, "founder")
        other = ProposedLeader(name="Morgan Doe", role="CEO", **citation(1))
        self.assertIsNone(verified_leader(other, [Record(SITE, [history], ["The founders"])], DOMAIN))
        self.assertEqual(site_contacts([SITE], DOMAIN)[0].purpose, "legal")


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_groq_strict_schema_retry_usage_and_malformed_output(self):
        calls = 0
        usage = Usage(model="openai/gpt-oss-20b", pricing=pricing("openai/gpt-oss-20b"))
        reported = {"prompt_tokens": 100, "completion_tokens": 30, "total_tokens": 130,
                    "prompt_tokens_details": {"cached_tokens": 25}}

        def handler(request):
            nonlocal calls
            calls += 1
            body = json.loads(request.content)
            schema_request = body["response_format"]["json_schema"]
            self.assertTrue(schema_request["strict"])
            schema = schema_request["schema"]
            for obj in (schema, *schema["$defs"].values()):
                self.assertFalse(obj["additionalProperties"])
                self.assertEqual(set(obj["properties"]), set(obj["required"]))
            self.assertNotIn('"anyOf"', json.dumps(schema))
            if calls == 1:
                return httpx.Response(429, headers={"retry-after": "0"})
            if calls == 2:
                return httpx.Response(400, json={"error": {"code": "json_validate_failed"}, "usage": reported})
            wire = payload() if calls == 3 else {"invented": True}
            return httpx.Response(200, json={
                "id": "fixture", "object": "chat.completion", "created": 0, "model": "openai/gpt-oss-20b",
                "usage": reported,
                "choices": [{"index": 0, "finish_reason": "stop", "message": {
                    "role": "assistant", "content": json.dumps(wire),
                }}],
            })

        transport = httpx.MockTransport(handler)
        async with AsyncGroq(api_key="fixture", max_retries=0,
                             http_client=httpx.AsyncClient(transport=transport)) as client:
            company, warnings = await extract(client, "openai/gpt-oss-20b", [SITE], DOMAIN, usage, monotonic() + 10)
            self.assertFalse(warnings)
            self.assertEqual(company.leadership[0].relationship, "founder")
            self.assertEqual(usage.totals["groq_calls"], 3)
            self.assertEqual(usage.totals["groq_retries"], 2)
            self.assertEqual(usage.totals["reported_total_tokens"], 260)
            self.assertEqual(usage.totals["groq_calls_with_unknown_usage"], 1)
            self.assertTrue(usage.totals["list_price_estimate_partial"])
            with self.assertRaises(ExtractionError):
                await extract(client, "openai/gpt-oss-20b", [SITE], DOMAIN, Usage(), monotonic() + 10)

    async def test_tavily_budget_credits_and_two_source_attribution(self):
        profile = "https://www.linkedin.com/in/avery-sample/"
        usage = Usage()

        def handler(request):
            self.assertEqual(request.headers["Authorization"], "Bearer fixture")
            self.assertTrue(json.loads(request.content)["include_usage"])
            return httpx.Response(200, json={"usage": {"credits": 1}, "results": [
                {"url": profile, "title": "Avery Sample | LinkedIn", "content": "Avery Sample is CEO of Fixture."}
            ]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            for _ in range(3):
                results = await search(client, "fixture", "profile query", usage)
            with self.assertRaises(SearchError):
                await search(client, "fixture", "exceeds budget", usage)
        self.assertEqual(usage.totals["reported_search_credits"], 3)
        leader = Leader(name="Avery Sample", role="CEO", relationship="current",
                        evidence=Evidence(source_url="https://news.example/story", quote="Avery Sample is CEO of Fixture.",
                                          source_type="search"))
        self.assertIsNone(cross_source_evidence(leader, results, DOMAIN))
        corroboration = Source("https://journal.example/interview", "", "Avery Sample is CEO of Fixture.", [], [],
                               source_type="search")
        self.assertEqual(len(cross_source_evidence(leader, [corroboration], DOMAIN)), 1)
        self.assertEqual(unique_profile(leader, results, DOMAIN).url, profile)
        ambiguous = Source("https://www.linkedin.com/in/another-avery/", "Avery Sample",
                           "Avery Sample is CEO of Fixture.", [], [], source_type="search")
        self.assertIsNone(unique_profile(leader, [*results, ambiguous], DOMAIN))


class RunTests(unittest.IsolatedAsyncioTestCase):
    async def test_crawl_paginates_collection_without_revisiting_or_exceeding_cap(self):
        home = f"https://{DOMAIN}/"
        team = home + "team"
        targets = {
            home: Source(home, "Fixture", PRODUCT, [], [], links=[team]),
            team: Source(team, "Team", "Our founders and executives", [], [], next_pages=[team + "?page=2"]),
            team + "?page=2": Source(team + "?page=2", "Team", FOUNDER, [], [],
                                     next_pages=[team + "?utm_source=nav&page=2", team + "?page=3"]),
            team + "?page=3": Source(team + "?page=3", "Team", "Dana Test is CEO of Fixture.", [], [],
                                     next_pages=[team + "?page=4"]),
        }
        visits = []

        @asynccontextmanager
        async def context(*args):
            yield None

        async def read(_, url, __):
            visits.append(url)
            if url not in targets:
                raise CrawlError("Page returned HTTP 404.")
            return targets[url]

        result = DomainResult(domain=DOMAIN)
        with (patch("enrichment.pipeline.site_context", side_effect=context),
              patch("enrichment.pipeline.read_source", side_effect=read)):
            await enrich_domain(None, None, None, None, "", result, home, crawl_only=True)
        self.assertEqual(visits, list(targets))
        self.assertEqual(result.counts["pages"], 4)
        self.assertEqual(sum("Follow explicit pagination" in a.reason for a in result.actions), 2)

    async def test_adaptation_and_search_use_verified_company_and_respect_bounds(self):
        targets = {
            f"https://{DOMAIN}/": Source(f"https://{DOMAIN}/", "Fixture", PRODUCT, [], [], links=[
                URL, f"https://{DOMAIN}/contact", f"https://{DOMAIN}/pricing",
                f"https://{DOMAIN}/executive-team",
            ]),
            URL: Source(URL, "About Fixture", CAPABILITIES, [], []),
            f"https://{DOMAIN}/contact": replace(SITE, url=f"https://{DOMAIN}/contact"),
            f"https://{DOMAIN}/pricing": Source(f"https://{DOMAIN}/pricing", "Fixture pricing", PRODUCT, [], []),
            f"https://{DOMAIN}/executive-team": Source(f"https://{DOMAIN}/executive-team", "Our team", FOUNDER, [], []),
        }
        linked = Source("https://www.linkedin.com/in/avery-sample/", "Avery Sample | LinkedIn",
                        "Avery Sample is CEO of Fixture.", [], [], source_type="search")
        press = Source(f"https://{DOMAIN}/press", "Press", "Avery Sample is CEO of Fixture.", [], [],
                       source_type="search")
        result = DomainResult(domain=DOMAIN)

        @asynccontextmanager
        async def context(*args):
            yield None

        async def read(_, url, __):
            if url not in targets:
                raise CrawlError("Page returned HTTP 404.")
            return targets[url]

        async def extract_stub(_client, _model, sources, _domain, _usage, _deadline, **kwargs):
            if not any(source.source_type == "search" for source in sources):
                return Company(), []
            person = Leader(name="Avery Sample", role="CEO", relationship="current", evidence=Evidence(
                source_url=press.url, quote=press.text, source_type="search",
            ))
            return Company(leadership=[person]), []

        async def search_stub(_http, _key, query, usage, **kwargs):
            usage.attempts.append(Attempt(provider="tavily", status="HTTP 200", search_credits=1))
            return [linked] if "LinkedIn" in query or "site:linkedin.com/in" in query else [press]

        with (
            patch("enrichment.pipeline.site_context", side_effect=context),
            patch("enrichment.pipeline.read_source", side_effect=read),
            patch("enrichment.pipeline.extract", side_effect=extract_stub),
            patch("enrichment.pipeline.search", side_effect=search_stub),
        ):
            await enrich_domain(None, None, None, "fixture", "enabled", result, f"https://{DOMAIN}/", crawl_only=False)
        self.assertTrue(any("Reassess" in action.reason and action.outcome == "retrieved"
                            for action in result.actions))
        self.assertEqual(result.counts["leaders"], 1)
        self.assertEqual(result.counts["linkedin_profiles"], 1)
        self.assertEqual(result.usage.totals["search_calls"], 2)
        self.assertLessEqual(sum(action.kind == "page" for action in result.actions), BUDGETS["page_attempts"])
        self.assertEqual(result.actions[-1].kind, "stop")

    async def test_domain_isolation_incremental_checkpoints_and_canonical_counts(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)

            async def domain(*args, **kwargs):
                result = args[5]
                result.started_at = result.finished_at = now()
                if result.domain == "broken.example":
                    checkpoint_path = next(path for path in directory.glob("*.json") if not path.name.endswith(".diagnostics.json"))
                    checkpoint = json.loads(checkpoint_path.read_text("utf-8"))
                    self.assertEqual(checkpoint["results"][0]["status"], "completed")
                    self.assertEqual(checkpoint["results"][1]["status"], "pending")
                    raise RuntimeError("fixture")
                result.sources = [SITE.summary()]
                result.company = Company(contacts=site_contacts([SITE], DOMAIN))
                result.status = "completed"

            with patch("enrichment.pipeline.enrich_domain", side_effect=domain):
                result = await run(["one.example", "broken.example", "two.example"], crawl_only=True,
                                   run_directory=directory)
            self.assertEqual([item.status for item in result.results], ["completed", "failed", "completed"])
            persisted = (directory / f"{result.run_id}.json").read_text("utf-8")
            self.assertEqual(json.loads(persisted), result.model_dump(mode="json"))
            self.assertEqual(RunResult.model_validate_json(persisted).summary, result.summary)
            self.assertEqual(result.summary["contacts"], sum(item.counts["contacts"] for item in result.results))
            self.assertEqual(result.summary["contacts"], 2)
