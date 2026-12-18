import unittest
from unittest.mock import patch

import httpx
from enrichment.browser import Source
from enrichment.evidence import Record, assess_claim, resolve, site_audiences, verified_leader
from enrichment.extraction import context_records
from enrichment.identity import company_identity
from enrichment.models import Evidence, Leader, LineReference, ProposedLeader
from enrichment.search import canonical_search_url, cross_source_evidence


DOMAIN = "fixture.example"
URL = f"https://{DOMAIN}/about"


class SemanticEvidenceTests(unittest.TestCase):
    def test_paraphrases_keep_negation_in_scope(self):
        cases = (
            ("Fixture does not offer encrypted storage for customer records.",
             "It provides encrypted storage for customer records.", False),
            ("Fixture offers encrypted storage for customer records, and does not sell customer records.",
             "It offers encrypted storage for customer records.", True),
            ("Fixture does not require a credit card to create a project.",
             "A credit card is not required to create a project.", True),
        )
        for quote, claim, accepted in cases:
            with self.subTest(quote=quote):
                evidence = Evidence(source_url=URL, quote=quote)
                self.assertEqual(assess_claim(claim, evidence, "capabilities")[0] is not None, accepted)

    def test_first_person_quote_from_another_company_is_not_an_offering(self):
        claim = "It offers a platform with encrypted storage for customer records."
        for quote in (
            'Morgan Doe of OtherCo said, "We offer a platform with encrypted storage for customer records."',
            '"We offer a platform with encrypted storage for customer records," said Morgan Doe of OtherCo.',
        ):
            with self.subTest(quote=quote):
                self.assertIsNone(assess_claim(claim, Evidence(source_url=URL, quote=quote), "product")[0])
        source = Source(URL, "About", "", [], [], site_name="Northstar Robotics")
        quote = 'Morgan Doe of Northstar Robotics said, "We offer a platform with encrypted storage for customer records."'
        identity = company_identity(DOMAIN, [source])
        self.assertIsNotNone(assess_claim(claim, Evidence(source_url=URL, quote=quote), "product", identity)[0])

    def test_founder_does_not_inherit_another_employers_executive_title(self):
        line = "Avery Sample is CEO of OtherCo and founded Fixture in 2018."
        record = Record(Source(URL, "Fixture", line, [], []), [line], ["History"])
        proposal = ProposedLeader(name="Avery Sample", role="CEO", source_id=1, first_line=1, last_line=1)
        leader = verified_leader(proposal, [record], DOMAIN)
        self.assertEqual((leader.relationship, leader.role), ("founder", None))

    def test_rejects_contradictions_and_another_company(self):
        cases = (
            ("Fixture does not provide a database with encrypted storage for customer records.",
             "Fixture provides a database with encrypted storage for customer records."),
            ("Fixture provides a database with encryption enabled by default.",
             "Fixture provides a database with encryption disabled by default."),
            ("CompetitorCo provides a database with encrypted storage for customer records.",
             "It provides a database with encrypted storage for customer records."),
        )
        for quote, claim in cases:
            with self.subTest(claim=claim, quote=quote):
                self.assertIsNone(assess_claim(claim, Evidence(source_url=URL, quote=quote), "product")[0])

    def test_negated_ceo_is_not_positive_evidence(self):
        line = "Avery Sample is not CEO of Fixture."
        record = Record(Source(URL, "Fixture", line, [], []), [line], ["Our leadership"])
        proposal = ProposedLeader(name="Avery Sample", role="CEO", source_id=1, first_line=1, last_line=1)
        self.assertIsNone(verified_leader(proposal, [record], DOMAIN))

    def test_flattened_byline_does_not_create_a_person(self):
        excerpt = "# Foundation ## A message from Dana Riley will continue to serve as CEO of Fixture."
        record = Record(Source(URL, "Fixture", excerpt, [], [], source_type="search"), [excerpt], [""])
        proposal = ProposedLeader(name="Dana Riley", role="", source_id=1, first_line=1, last_line=1)
        self.assertIsNone(verified_leader(proposal, [record], DOMAIN))

    def test_independent_affirmative_sentence_survives_separate_denial(self):
        text = "Fixture uses end-to-end encryption to keep messages and calls secure."
        quote = text + " We can't read your messages or listen to your calls."
        self.assertIsNotNone(assess_claim(text, Evidence(source_url=URL, quote=quote), "capabilities")[0])

    def test_modality_and_restrictions_survive_validation(self):
        negative = "Fixture does not require a credit card when users create a project."
        self.assertIsNotNone(assess_claim(negative, Evidence(source_url=URL, quote=negative), "capabilities")[0])
        for quote, claim in [
            ("Fixture plans to provide a shared database for customer records.",
             "Fixture provides a shared database for customer records."),
            ("Fixture provides encrypted database backups only on paid plans.",
             "Fixture provides encrypted database backups for customer records."),
            ("Fixture provides encrypted database backups for customer records.",
             "Fixture provides encrypted database backups by default for customer records."),
        ]:
            with self.subTest(quote=quote):
                self.assertIsNone(assess_claim(claim, Evidence(source_url=URL, quote=quote), "capabilities")[0])

    def test_first_party_identity_and_team_title_without_diluting_association(self):
        source = Source(URL, "About us", "", [], [], site_name="Northstar Robotics")
        identity = company_identity(DOMAIN, [source])
        self.assertEqual(identity.display_name, "Northstar Robotics")
        self.assertEqual(identity.evidence[0].source_url, URL)
        self.assertNotIn("go", company_identity("go.example", []).aliases)
        claim = "It provides a database with encrypted storage for customer records."
        quote = Evidence(source_url=URL, quote="Northstar Robotics provides a database with encrypted storage for customer records.")
        self.assertIsNotNone(assess_claim(claim, quote, "product", identity)[0])
        for line, section, expected in (
            ("Avery Sample is VP of Engineering at Northstar Robotics.", "Team", "current"),
            ("Avery Sample works at Northstar Robotics.", "Contact", "current"),
            ("Avery Sample cofounded Northstar Robotics in 2018.", "History", "founder"),
            ("Avery Sample is a former CEO of Northstar Robotics.", "History", "former"),
            ("Avery Sample was CEO of Northstar Robotics in 2018.", "History", "unspecified"),
            ("Avery Sample is VP of Engineering at Northstar Robotics.", "Customer testimonials", None),
            ("Avery Sample is Director of Engineering at OtherCo.", "Our leadership", None),
        ):
            with self.subTest(line=line, section=section):
                record = Record(source, [line], [section])
                lead = verified_leader(ProposedLeader(name="Avery Sample", role="VP of Engineering", source_id=1,
                                                     first_line=1, last_line=1), [record], DOMAIN, identity)
                self.assertEqual(lead.relationship if lead else None, expected)

    def test_late_passages_keep_original_coordinates(self):
        filler = ["Marketing slogans and generic introductory copy."] * 80
        lines = filler + ["Avery Sample", "CTO", "Product marketing slogan."] + filler + [
            "For teams building and testing APIs.",
        ]
        source = Source(URL, "Fixture", "\n".join(lines), [], [],
                        ["Intro"] * 80 + ["Our leadership"] * 2 + ["Intro"] * 81 + ["Pricing / Teams"])
        later = Source(URL + "/features", "Fixture", "\n".join(filler + [
            "The platform offers an API for validating incoming data and storing records.",
        ]), [], [], ["Intro"] * 80 + ["Product capabilities"])
        records = context_records([source, later], ["leadership", "audience", "overview"])
        leader, _ = resolve(LineReference(source_id=1, first_line=81, last_line=82), records)
        self.assertIn("Our leadership", leader.section)
        self.assertEqual(leader.quote, "Avery Sample\nCTO")
        self.assertIsNotNone(resolve(LineReference(source_id=1, first_line=164, last_line=164), records))
        self.assertIsNotNone(resolve(LineReference(source_id=2, first_line=81, last_line=81), records))
        self.assertIsNone(resolve(LineReference(source_id=1, first_line=77, last_line=82), records))

    def test_pricing_segments_keep_separate_scopes(self):
        text = "\n".join([
            "For individual developers building and testing APIs.",
            "For teams building and shipping APIs together.",
            "For enterprises deploying and managing APIs.",
        ])
        source = Source("https://fixture.example/pricing", "Pricing", text, [], [],
                        ["Pricing / Free", "Pricing / Team", "Pricing / Enterprise"])
        audiences = site_audiences([source])
        self.assertEqual({a.scope_label for a in audiences}, {"Free", "Team", "Enterprise"})
        self.assertTrue(all(a.scope == "plan" and not a.inferred for a in audiences))

    def test_audience_drops_dangling_second_sentence(self):
        quote = Evidence(source_url=URL, quote="For developers building and testing APIs.\nCommon tasks include:")
        claim, _ = assess_claim("Developers building and testing APIs. Common tasks include.", quote, "audience")
        self.assertEqual(claim.text, "Developers building and testing APIs.")

    def test_copies_are_not_additional_support(self):
        passage = "Avery Sample is CEO of Fixture and leads the engineering team that builds database tools for research."
        leader = Leader(name="Avery Sample", role="CEO", relationship="current",
                        evidence=Evidence(source_url="https://first.example/story", quote=passage,
                                          source_type="search", publisher="first.example"))
        same = Source("https://second.example/story", "", passage, [], [], source_type="search")
        distinct = Source("https://journal.example/post", "", "Avery Sample serves as CEO at Fixture.", [], [],
                          source_type="search", publisher="journal.example")
        self.assertIsNone(cross_source_evidence(leader, [same], DOMAIN))
        self.assertEqual(cross_source_evidence(leader, [distinct], DOMAIN)[0].publisher, "journal.example")


class SearchRedirectTests(unittest.IsolatedAsyncioTestCase):
    async def test_checks_every_redirect_host_and_uses_head(self):
        requested = []

        def handler(request):
            self.assertEqual(request.method, "HEAD")
            self.assertNotIn("authorization", request.headers)
            requested.append(request.url.host)
            if request.url.path == "/out":
                return httpx.Response(302, headers={"Location": "https://publisher.example/report"})
            if request.url.path == "/redirect":
                return httpx.Response(302, headers={"Location": "https://127.0.0.1/private"})
            return httpx.Response(200)

        async def public(host):
            return host.endswith(".example")

        with patch("enrichment.search.is_public_host", side_effect=public):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                self.assertEqual(await canonical_search_url(client, "https://tracker.example/out"),
                                 "https://publisher.example/report")
                self.assertIsNone(await canonical_search_url(client, "https://tracker.example/redirect"))
        self.assertNotIn("127.0.0.1", requested)
