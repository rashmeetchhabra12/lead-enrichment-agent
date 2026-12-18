import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from enrichment.browser import Source, discovery_links, make_source
from enrichment.evidence import Record, assess_claim, attach_feature_scope, extractive_overview, priced_scopes, site_contacts, verified_leader
from enrichment.extraction import context_records, verify
from enrichment.identity import company_identity
from enrichment.models import Company, Evidence, GroqExtraction, ProposedLeader
from enrichment.pipeline import choose_page, save_diagnostics


DOMAIN = "northstar.example"
URL = f"https://{DOMAIN}/"


class RecordedFailureTests(unittest.TestCase):
    def test_overview_can_start_from_public_text_after_total_model_failure(self):
        source = Source(URL, "Northstar", "Build, deploy, and improve voice agents.\n"
                        "Build, test, and deploy in minutes.\n"
                        "Configure voice, conversation flow, telephony and integrations.", [], [],
                        ["Product", "Product", "Product features"], site_name="Northstar")
        overview = extractive_overview(Company(), [source], DOMAIN)
        self.assertIsNotNone(overview)
        self.assertIn("voice agents", overview.product.text)
        self.assertIn("telephony", overview.capabilities.text)
        self.assertNotEqual(overview.product.evidence.quote, overview.capabilities.evidence.quote)
        source.sections[2] = "Pricing / Paid add-on"
        company = Company()
        self.assertIsNone(extractive_overview(company, [source], DOMAIN))
        self.assertEqual([part.kind for part in company.overview_fragments], ["product"])

    def test_fallback_prefers_company_description_and_distinct_features(self):
        sources = [
            Source(URL, "Northstar", "Every project is a full Postgres database.\n"
                   "Start your project with a Postgres database. Add authentication, file storage, and realtime updates.\n"
                   "Northstar is the best product experience I've had in years.",
                   [], [], site_name="Northstar"),
            Source(URL + "careers", "Careers", "Northstar is a Postgres development platform built for developers.\n"
                   "Apply for an engineering role to join our marketing team.", [], []),
            Source(URL + "pricing", "Pricing", "It provides premium private networking and dedicated support.", [], []),
        ]
        overview = extractive_overview(Company(), sources, DOMAIN)
        self.assertIn("development platform", overview.product.text)
        self.assertIn("authentication", overview.capabilities.text)
        self.assertNotIn("start their project", overview.text)
        self.assertNotIn("premium", overview.text)
        self.assertNotIn("best product experience", overview.text)

    def test_public_contact_page_outranks_support_and_sales(self):
        links = [URL + "support", URL + "sales", URL + "contact-us", URL + "features/photo-editing"]
        self.assertEqual(choose_page(URL, links, set(), ["contacts", "overview"]),
                         (URL + "contact-us", "contacts"))

    def test_explicit_homepage_title_is_preferred_to_company_values(self):
        source = Source(URL, "Northstar | The Postgres Development Platform",
                        "Northstar is built in the open because we believe great developer tools should be transparent.\n"
                        "Add authentication and file storage to your project.", [], [], site_name="Northstar")
        result = extractive_overview(Company(), [source], DOMAIN)
        self.assertEqual(result.product.text, "Northstar is the Postgres Development Platform.")
        self.assertIn("authentication", result.capabilities.text)
    def test_contact_suffix_is_never_inferred_from_full_context(self):
        source = make_source(URL, {"title": "", "text": "", "headings": [], "textNodes": [
            {"text": "port@northstar.example", "context": "support@northstar.example"},
            {"text": "(support@northstar.example), +support@northstar.example; ops@northstar.example!",
             "context": "(support@northstar.example), +support@northstar.example; ops@northstar.example!"},
        ], "links": [{"url": "mailto:sales%2Bweb%40northstar.example?subject=test&cc=ignore@northstar.example",
                      "text": "Sales inquiries"}]})
        self.assertEqual({contact.email for contact in site_contacts([source], DOMAIN)}, {
            "support@northstar.example", "+support@northstar.example", "ops@northstar.example",
            "sales+web@northstar.example",
        })

    def test_scoped_feature_must_not_be_published_as_core(self):
        feature = "Version history for notes. Collaboration on shared files."
        citation = Evidence(source_url=URL, quote=feature, section="Pricing / Sync add-on")
        claim = "Northstar provides version history for notes and collaboration on shared files."
        self.assertIsNone(assess_claim(claim, citation, "capabilities")[0])
        scoped = "The Sync add-on provides version history for notes and collaboration on shared files."
        self.assertIsNotNone(assess_claim(scoped, citation, "capabilities")[0])
        self.assertIsNone(assess_claim(scoped.replace("Sync add-on", "free Sync add-on"),
                                       citation, "capabilities")[0])

    def test_shared_format_list_does_not_establish_both_directions(self):
        claim = "It can import and export files in SVG and AI formats."
        shared = Evidence(source_url=URL, quote="It can import and export various file formats, including SVG and AI.")
        self.assertIsNone(assess_claim(claim, shared, "capabilities")[0])
        separately = Evidence(source_url=URL, quote="It can import SVG and AI files. It can export SVG and AI files.")
        self.assertIsNotNone(assess_claim(claim, separately, "capabilities")[0])
        partial = Evidence(source_url=URL, quote="It can import SVG and AI files. It can export SVG files.")
        self.assertIsNone(assess_claim(claim, partial, "capabilities")[0])
        self.assertIsNotNone(assess_claim("It imports AI files and exports SVG files.", partial, "capabilities")[0])

    def test_pricing_card_links_scope_to_a_heading_and_requires_paid_label(self):
        source = make_source(URL + "pricing", {"title": "Pricing", "text": "Pricing\nSync\n$4\nVersion history",
                            "headings": [(1, "Pricing"), (2, "Sync")], "links": []})
        citation = Evidence(source_url=URL, quote="Version history for your notes.", section="Product / Sync securely.")
        supported = attach_feature_scope(citation, priced_scopes([source]))
        self.assertEqual(supported.feature_scope.quote, "Sync\n$4")
        self.assertIsNone(assess_claim("It provides version history for notes.", supported, "capabilities")[0])
        self.assertIsNotNone(assess_claim("The paid Sync service provides version history for notes.",
                                         supported, "capabilities")[0])
        integration = Evidence(source_url=URL, quote="It delivers report alerts through the Slack integration.")
        self.assertIsNone(assess_claim("It delivers report alerts natively.", integration, "capabilities")[0])
        self.assertIsNotNone(assess_claim("It delivers report alerts through the Slack integration.",
                                         integration, "capabilities")[0])

    def test_offering_and_unrelated_pixel_denial(self):
        product = "Northstar is a free and open source vector graphics editor for GNU/Linux, Windows and macOS."
        quote = product + (" It uses vector graphics to allow sharp renderings "
                           "and is not bound to a fixed number of pixels like raster graphics.")
        self.assertIsNotNone(assess_claim(product, Evidence(source_url=URL, quote=quote), "product")[0])
        affiliation = "Northstar is a member of the Software Freedom Conservancy, a nonprofit organization."
        self.assertIsNone(assess_claim(affiliation, Evidence(source_url=URL, quote=affiliation), "product")[0])

    def test_spaced_identity_and_adjacent_roster_lines(self):
        lines = ["Avery Sample", "@asample • Co-founder • CTO", "Robin Jones", "@robin • CEO"]
        source = make_source(URL, {"title": "Learn for free", "text": "North Star\n" + "\n".join(lines),
                                   "headings": [(1, "North Star")], "links": []})
        identity = company_identity(DOMAIN, [source])
        self.assertEqual(identity.display_name, "North Star")
        record = Record(source, lines, ["Who makes North Star?"] * 4)
        good = ProposedLeader(name="Avery Sample", role="Co-founder • CTO", source_id=1, first_line=1, last_line=4)
        leader = verified_leader(good, [record], DOMAIN, identity)
        self.assertEqual((leader.relationship, leader.role), ("founder", "Co-founder • CTO"))
        wrong = good.model_copy(update={"role": "CEO", "first_line": 1, "last_line": 4})
        self.assertIsNone(verified_leader(wrong, [record], DOMAIN, identity).role)
        record.sections = ["Customer testimonials / Who makes North Star?"] * 4
        self.assertIsNone(verified_leader(good, [record], DOMAIN, identity))

    def test_audience_late_line_is_prioritized_over_generic_sections(self):
        lines = ["A platform for work."] * 25 + [
            "Whether you are an illustrator, designer, or just someone who needs to create vector imagery, Northstar is for you!"
        ]
        source = Source(URL, "Northstar", "\n".join(lines), [], [], ["Overview"] * len(lines))
        record = context_records([source], ["audience"])[0]
        self.assertIn(26, record.numbers())

    def test_nested_discovered_organization_links_beat_localized_duplicates(self):
        found = discovery_links([
            {"url": URL + "ar/about", "text": "About"},
            {"url": URL + "bn/about", "text": "About"},
            {"url": URL + "organization/story", "text": "About us"},
            {"url": URL + "organization/our-board", "text": "Leadership"},
        ], URL)
        self.assertEqual(set(found), {URL + "organization/story", URL + "organization/our-board"})
        self.assertEqual(choose_page(URL, found, set(), ["leadership"]),
                         (URL + "organization/our-board", "leadership"))

    def test_rejected_person_is_recorded_without_secrets_in_sidecar(self):
        line = "Avery Sample is CEO of OtherCo."
        source = Source(URL, "Northstar", line, [], [])
        proposal = ProposedLeader(name="Avery Sample", role="CEO", source_id=1, first_line=1, last_line=1)
        empty = {"text": "", "source_id": 0, "first_line": 0, "last_line": 0}
        output = GroqExtraction.model_validate(dict(product=empty, capabilities=empty, target_audience=empty,
                                                     leadership=[proposal.model_dump()]))
        details = {}
        company, _ = verify(output, [Record(source, [line], ["Our team"])], [source], DOMAIN, diagnostics=details)
        self.assertFalse(company.leadership)
        event = details["verification"][-1]
        self.assertFalse(event["accepted"])
        self.assertEqual(event["proposal"]["name"], "Avery Sample")
        self.assertEqual(event["proposal"]["first_line"], 1)
        with tempfile.TemporaryDirectory() as folder, patch.dict("os.environ", {"GROQ_API_KEY": "fixture-secret"}):
            details["source_url"] = URL + "?test=fixture-secret"
            details["evidence_text"] = "public fixture-secret"
            save_diagnostics("run", Path(folder), details)
            raw = Path(folder, "run.diagnostics.json").read_text("utf-8")
            self.assertNotIn("fixture-secret", raw)
            self.assertEqual(json.loads(raw)["source_url"], URL)
