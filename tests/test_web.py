import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from playwright.sync_api import expect, sync_playwright

from enrichment.models import DomainResult, RunResult
from enrichment.pipeline import ConfigurationError, now
from enrichment.web import app


class BrowserStreamTests(unittest.TestCase):
    def test_cards_render_early_survive_error_and_reconcile_without_duplicates(self):
        static = Path(__file__).resolve().parents[1] / "enrichment/static"
        result = RunResult(run_id="fixture", started_at=now(), mode="crawl", search_enabled=False,
                           budgets={}, results=[DomainResult(domain="first.example", status="completed"),
                                                DomainResult(domain="second.example", status="failed")])
        run = result.model_dump(mode="json")
        first_event = {"type": "result", "index": 0, "result": run["results"][0]}
        with sync_playwright() as playwright, playwright.chromium.launch() as browser:
            page = browser.new_page()
            page.route("http://fixture.test/**", lambda route: route.fulfill(
                path=str(static / route.request.url.rsplit("/", 1)[-1]) if "/static/" in route.request.url
                else str(static / "index.html"),
            ))
            page.add_init_script("""
                window.fetch = async () => new Response(new ReadableStream({
                    start(controller) { window.testStream = controller; }
                }));
                window.sendEvent = event => window.testStream.enqueue(
                    new TextEncoder().encode(JSON.stringify(event) + '\\n')
                );
            """)
            for terminal in ({"type": "error"}, {"type": "complete", "run": run}):
                page.goto("http://fixture.test/")
                expect(page.get_by_text("Start with a company domain")).to_be_visible()
                page.get_by_label("Company domains").fill("first.example\nsecond.example")
                page.get_by_role("button", name="Run enrichment").click()
                page.wait_for_function("Boolean(window.testStream)")
                table = page.get_by_role("table", name="Company comparison")
                expect(table.get_by_role("row", name="second.example", exact=False)).to_contain_text("Queued")
                expect(table.get_by_role("link", name="first.example")).to_have_count(0)
                page.evaluate("(event) => window.sendEvent(event)", first_event)
                expect(page.locator('article[data-domain="first.example"]')).to_be_visible()
                link = table.get_by_role("link", name="first.example")
                link.focus()
                link.press("Enter")
                expect(page.get_by_role("heading", name="first.example")).to_be_focused()
                expect(page.get_by_role("button", name="Download JSON")).to_be_disabled()
                page.evaluate("(event) => { window.sendEvent(event); window.testStream.close(); }", terminal)
                expect(page.get_by_role("button", name="Run enrichment")).to_be_enabled()
                expect(page.locator('article[data-domain="first.example"]')).to_have_count(1)
                expect(page.locator('article[data-domain="second.example"]')).to_have_count(
                    int(terminal["type"] == "complete"),
                )
                expect(table.get_by_role("link", name="second.example")).to_have_count(
                    int(terminal["type"] == "complete"),
                )
                if terminal["type"] == "error":
                    expect(table.get_by_role("row", name="second.example", exact=False)).to_contain_text("Interrupted")


class WebTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost")
        self.addAsyncCleanup(self.client.aclose)
        self.inputs = {"domains": [f"company-{index}.example" for index in range(1, 7)], "crawl_only": True}

    async def test_stream_and_direct_endpoint_share_validated_final_schema(self):
        result = RunResult(
            run_id="fixture-run", started_at=now(), finished_at=now(), mode="crawl",
            search_enabled=False, budgets={},
            results=[DomainResult(domain=domain, status="completed") for domain in self.inputs["domains"]],
        )

        async def pipeline(domains, *, crawl_only=False, on_progress=None, on_result=None):
            self.assertEqual(domains, self.inputs["domains"])
            self.assertTrue(crawl_only)
            if on_progress:
                on_progress({"run_id": result.run_id, "domains": [{
                    "domain": domains[0], "status": "running", "stage": "Crawling company pages",
                }]})
            if on_result:
                on_result({"run_id": result.run_id, "index": 0, "result": result.results[0].model_dump(mode="json")})
            return result

        with patch("enrichment.web.run", side_effect=pipeline):
            direct = await self.client.post("/api/enrich", json=self.inputs)
            async with self.client.stream("POST", "/api/enrich/stream", json=self.inputs) as response:
                self.assertEqual(response.status_code, 200)
                self.assertIn("application/x-ndjson", response.headers["content-type"])
                events = [json.loads(line) async for line in response.aiter_lines()]
        self.assertEqual(direct.status_code, 200)
        self.assertEqual(events[0]["domains"][0]["status"], "running")
        self.assertEqual(events[1]["type"], "result")
        self.assertEqual(events[1]["result"], direct.json()["results"][0])
        self.assertEqual(events[-1]["type"], "complete")
        self.assertEqual(events[-1]["run"], direct.json())
        self.assertEqual(events[-1]["run"], result.model_dump(mode="json"))

    async def test_user_visible_errors_do_not_include_internal_exception_messages(self):
        secret = "INTERNAL_TEST_VALUE"
        for error, expected in [
            (ConfigurationError(secret), "Server configuration is incomplete."),
            (RuntimeError(secret), "The run could not be completed."),
        ]:
            with self.subTest(error=type(error).__name__), patch(
                "enrichment.web.run", new_callable=AsyncMock, side_effect=error,
            ):
                response = await self.client.post("/api/enrich/stream", json=self.inputs)
                self.assertNotIn(secret, response.text)
                self.assertEqual(response.json(), {"type": "error", "message": expected})
        invalid = await self.client.post("/api/enrich/stream", json={"domains": {"token": secret}})
        self.assertEqual(invalid.status_code, 422)
        self.assertNotIn(secret, invalid.text)
