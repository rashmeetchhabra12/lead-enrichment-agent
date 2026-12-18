# Lead Enrichment

Lead Enrichment takes a list of public company domains and returns cited company overviews, target audiences, public email addresses, and leadership information. The command-line tool and FastAPI web interface share the same Python pipeline and JSON schema.

## Setup

From the project folder in PowerShell, create a virtual environment and install the dependencies and Chromium. The project was tested with Python 3.14.

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

Edit the local `.env`. Set `GROQ_API_KEY` for extraction and use a model that supports strict JSON Schema. Set `TAVILY_API_KEY` to enable optional public search. Crawl-only mode needs neither key. Keep credentials in the ignored `.env`.

```dotenv
GROQ_API_KEY=<your-groq-key>
GROQ_MODEL=openai/gpt-oss-120b
TAVILY_API_KEY=<your-tavily-key>
GROQ_BILLING_PLAN=unknown
TAVILY_BILLING_PLAN=unknown
```

## Run

```powershell
.\.venv\Scripts\python.exe -m enrichment postman.com supabase.com vapi.ai --output output.json
```

Replace the inputs with the public domains you want to research. Omit `--output` to write JSON to stdout, or use `--crawl-only` to collect source metadata without extraction. Domains are processed sequentially. A failed domain does not stop the rest of the run.

```powershell
.\.venv\Scripts\python.exe -m uvicorn enrichment.web:app --host 127.0.0.1 --port 8002
```

Open [http://127.0.0.1:8002/](http://127.0.0.1:8002/), enter domains one per line or separated by commas, and select **Run enrichment**. Review the sources in each company card and select **Download JSON** to export the completed run.

## Pipeline

| Step | Implementation |
| --- | --- |
| Browse and discover | [browser.py](enrichment/browser.py) renders JavaScript pages with Playwright, discovers relevant same-company pages, and captures clean text, headings, and public contacts. |
| Select context and extract | [extraction.py](enrichment/extraction.py) selects bounded text passages and asks Groq for strict structured output. [models.py](enrichment/models.py) validates the result with Pydantic. |
| Verify evidence | [evidence.py](enrichment/evidence.py) checks citations and scope for a two-sentence overview, target audience, and public contacts. [people.py](enrichment/people.py) checks company association before retaining a leader. Titles and LinkedIn URLs stay unavailable when evidence is insufficient. |
| Recover and save | [pipeline.py](enrichment/pipeline.py) handles timeouts, access challenges, missing pages, and rate limits. It preserves partial results and saves a checkpoint after each domain. |

Adaptive browsing prioritizes pages that can fill missing fields. Each domain has a 180-second deadline, up to eight page attempts, two extraction passes, and at most three Tavily calls. Tavily can find public leadership sources and indexed LinkedIn profiles. Results include provider-reported token and search usage, elapsed time, retries, and list-price estimates. Unreported usage stays unknown.

The confidence score ranges from 0 to 1. It multiplies core field completeness by a weighted combination of evidence strength (85%) and retrieval quality (15%). Public sources can omit information or block access, so some fields may remain unavailable.

## Sample output

[examples/output.json](examples/output.json) contains a live export for `postman.com`, `supabase.com`, and `vapi.ai`. Run `28ba1b5cc4764d58afaea7679d39d346` used Groq GPT-OSS 120B and Tavily. The export records partial results and preserves unknown fields. It predates later changes to leadership discovery.

## Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
```
