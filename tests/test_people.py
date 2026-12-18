import unittest
from contextlib import asynccontextmanager
from unittest.mock import patch

from playwright.async_api import async_playwright

from enrichment.browser import READ_PAGE, Source, canonical_linkedin_url, make_source
from enrichment.identity import company_identity
from enrichment.models import Attempt, Company, DomainResult, Evidence, Leader
from enrichment.people import discovered_leaders, official_people_pages
from enrichment.pipeline import enrich_domain
from enrichment.search import resolve_profile


DOMAIN = "fixture.example"
HOME = f"https://{DOMAIN}/"
NAME = "Avery Sample"
PROFILE = "https://www.linkedin.com/in/avery-sample/"
LEADER = Leader(name=NAME, role="CEO", relationship="current",
                evidence=Evidence(source_url=HOME, quote=f"{NAME} is CEO of Fixture."))
IDENTITY = company_identity(DOMAIN, [Source(HOME, "Fixture", "", [], [], site_name="Fixture")])


def indexed(url, text, title=f"{NAME} | LinkedIn"):
    return Source(url, title, text, [], [], source_type="search")


class ProfileResolutionTests(unittest.TestCase):
    def test_company_news_can_establish_employer_but_guest_titles_cannot(self):
        announcement = HOME + "blog/annual-event"
        found = indexed(announcement, "Our CEO, Avery Sample, spoke at the event.", "Event recap")
        self.assertEqual(official_people_pages([found], DOMAIN), [announcement])
        page = Source(announcement, "Event recap", "Our CEO, Avery Sample, spoke at the event.\n"
                      "Dana Test\nFounder & CTO @ Fixture\nRobin Jones\nCEO @ OtherCo", [], [])
        people, _ = discovered_leaders([page], DOMAIN, IDENTITY)
        self.assertEqual({person.name for person in people}, {NAME, "Dana Test"})
    def test_wrong_employer_and_plausible_slug_are_insufficient(self):
        for source in (
            indexed(PROFILE, f"{NAME} is CEO of OtherCo.", f"{NAME} - CEO of OtherCo | LinkedIn"),
            indexed(PROFILE, f"{NAME} · About"),
            indexed(PROFILE, "Experience: Fixture", "Jordan Wells | LinkedIn"),
        ):
            profile, status, trace = resolve_profile(LEADER, [source], DOMAIN, IDENTITY)
            self.assertIsNone(profile)
            self.assertEqual(status, "insufficient_evidence")
            self.assertTrue(trace)
            self.assertEqual(trace[0]["title"], source.title)
            self.assertIn("indexed_passage", trace[0])

    def test_canonical_variants_and_distinct_same_name_profiles(self):
        local = "https://in.linkedin.com/in/Avery-Sample?trk=a"
        evidence = f"{NAME} is CEO of Fixture."
        first = indexed(PROFILE, evidence)
        second = indexed(local, evidence)
        self.assertEqual(canonical_linkedin_url(local), PROFILE)
        self.assertEqual(resolve_profile(LEADER, [first, second], DOMAIN, IDENTITY)[0].url, PROFILE)
        other = indexed("https://linkedin.com/in/avery-other", evidence)
        self.assertEqual(resolve_profile(LEADER, [first, other], DOMAIN, IDENTITY)[:2], (None, "ambiguous"))

    def test_public_evidence_chain_and_index_company_field(self):
        index = indexed(PROFILE, f"{NAME} | LinkedIn")
        press = indexed("https://journal.example/story",
                        f"{NAME} is CEO of Fixture.\n{NAME}, CEO at Fixture: {PROFILE}", "Interview")
        profile, status, _ = resolve_profile(LEADER, [index, press], DOMAIN, IDENTITY)
        self.assertEqual(status, "verified")
        self.assertEqual(profile.method, "public_evidence_chain")
        self.assertEqual(profile.corroboration[0].source_url, press.url)
        field = indexed(PROFILE, f"{NAME} | LinkedIn\nExperience: Fixture")
        profile, status, _ = resolve_profile(LEADER, [field], DOMAIN, IDENTITY)
        self.assertEqual(status, "verified")
        self.assertEqual(profile.corroboration, [LEADER.evidence])

    def test_index_headline_at_company_requires_exact_company_and_name(self):
        excerpt = f"{NAME}\nHeadline: CEO @ fixture.example."
        self.assertEqual(resolve_profile(LEADER, [indexed(PROFILE, excerpt)], DOMAIN, IDENTITY)[0].url, PROFILE)
        self.assertIsNone(resolve_profile(LEADER, [indexed(PROFILE, excerpt.replace("fixture.example", "other.example"))],
                                          DOMAIN, IDENTITY)[0])
        self.assertIsNone(resolve_profile(LEADER, [indexed(PROFILE, excerpt, "Avery S | LinkedIn")],
                                          DOMAIN, IDENTITY)[0])

    def test_external_founder_roster_needs_distinct_corroboration(self):
        first = indexed("https://press.example/founders", "Fixture's founders are Avery Sample and Dana Test.",
                        "Fixture Founders")
        second = indexed("https://news.example/history", "Avery Sample co-founded Fixture in 2020.", "History")
        self.assertFalse(discovered_leaders([first], DOMAIN, IDENTITY)[0])
        people, _ = discovered_leaders([first, second], DOMAIN, IDENTITY)
        self.assertEqual([person.name for person in people], [NAME])
        self.assertEqual(people[0].relationship, "founder")


class DiscoveryFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_single_publisher_triggers_named_corroboration_before_profiles(self):
        queries = []

        @asynccontextmanager
        async def context(*args):
            yield None

        async def read(_context, url, _host):
            return Source(url, "Fixture", "Fixture offers database tooling.", [], [], site_name="Fixture")

        async def lookup(_http, _key, query, usage, **kwargs):
            queries.append(query)
            usage.attempts.append(Attempt(provider="tavily", status="HTTP 200", search_credits=1))
            return [
                [indexed("https://press.example/founding", f"{NAME} co-founded Fixture.")],
                [indexed("https://journal.example/founding", f"{NAME} founded Fixture in 2019.")],
                [indexed(PROFILE, f"{NAME} is a founder of Fixture.")],
            ][len(queries) - 1]

        result = DomainResult(domain=DOMAIN)
        with (patch("enrichment.pipeline.site_context", side_effect=context),
              patch("enrichment.pipeline.read_source", side_effect=read),
              patch("enrichment.pipeline.search", side_effect=lookup),
              patch("enrichment.pipeline.extract", return_value=(Company(), []))):
            await enrich_domain(None, None, None, "fixture", "enabled", result, HOME, crawl_only=False)
        self.assertEqual(len(queries), 3)
        self.assertIn(f'"{NAME}"', queries[1])
        self.assertEqual(result.company.leadership[0].linkedin.url, PROFILE)

    async def test_icon_only_links_are_bound_to_adjacent_cards(self):
        async with async_playwright() as pw, await pw.chromium.launch() as browser:
            page = await browser.new_page()
            await page.route(HOME, lambda route: route.fulfill(content_type="text/html", body=f"""
                <title>Fixture</title><main><h1>About Fixture</h1><h2>Our team</h2>
                <div><h3>Avery Sample</h3><p>CEO</p><span><a href="{PROFILE}">
                <svg width="16" height="16"><title>LinkedIn</title></svg></a></span></div>
                <div><h3>Dana Test</h3><p>CTO</p><a href="https://uk.linkedin.com/in/dana-test/?trk=n">LinkedIn</a></div>
                <h2>Customer testimonials</h2><div><h3>Robin Example</h3><p>CEO</p>
                <a href="https://linkedin.com/in/robin-example">LinkedIn</a></div></main>
            """))
            await page.goto(HOME)
            source = make_source(HOME, await page.evaluate(READ_PAGE))
        people, _ = discovered_leaders([source], DOMAIN, IDENTITY)
        self.assertEqual({person.name for person in people}, {NAME, "Dana Test"})
        resolved = {person.name: resolve_profile(person, [source], DOMAIN, IDENTITY)[0].url for person in people}
        self.assertEqual(resolved, {NAME: PROFILE, "Dana Test": "https://www.linkedin.com/in/dana-test/"})
        self.assertIsNone(resolve_profile(LEADER.model_copy(update={"name": "Robin Example"}),
                                          [source], DOMAIN, IDENTITY)[0])

    async def test_search_recovers_person_when_model_never_proposes_one(self):
        about = HOME + "about/team"
        visited = []
        queries = []
        trace = {}

        @asynccontextmanager
        async def context(*args):
            yield None

        async def read(_context, url, _host):
            visited.append(url)
            text = f"{NAME} co-founded Fixture." if url == about else "Fixture offers database tooling."
            return Source(url, "Fixture", text, [], [], site_name="Fixture")

        async def lookup(_http, _key, query, usage, **kwargs):
            queries.append(query)
            usage.attempts.append(Attempt(provider="tavily", status="HTTP 200", search_credits=1))
            if len(queries) == 1:
                return [indexed(about, "Company leadership", "Fixture team")]
            if len(queries) == 2:
                return [indexed(PROFILE, f"{NAME} | LinkedIn")]
            return [indexed(PROFILE, f"{NAME} is a founder of Fixture.")]

        result = DomainResult(domain=DOMAIN)
        with (patch("enrichment.pipeline.site_context", side_effect=context),
              patch("enrichment.pipeline.read_source", side_effect=read),
              patch("enrichment.pipeline.search", side_effect=lookup),
              patch("enrichment.pipeline.extract", return_value=(Company(), []))):
            await enrich_domain(None, None, None, "fixture", "enabled", result, HOME,
                                crawl_only=False, diagnostics=trace)
        self.assertIn(about, visited)
        self.assertEqual(result.company.leadership[0].linkedin.url, PROFILE)
        self.assertEqual(len(queries), 3)
        self.assertIn('"Avery Sample" "Fixture" LinkedIn', queries)
        self.assertEqual(trace["profiles"][NAME]["status"], "verified")
