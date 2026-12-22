# V2 experiment and Agensi skill design (2026-12-22)

This branch adds experimental components only; the original CLI/FastAPI execution path is unchanged.

## Baseline measurement

From the repository root:

    python -m benchmarks.run_verification --output benchmarks/baseline_results.json

This runs the actual original check_claim on 36 manually constructed capability/evidence pairs
(12 entailment, 12 contradiction, 12 neutral), using fictional sources. It measures binary
claim acceptance, not end-to-end accuracy, retrieval, contacts, leaders, or repairs made by assess_claim.
Labels are author-assigned, not independently adjudicated. Do not tune and then claim generalization
using the same data; add independently labelled held-out examples from varied domains and especially
scope, role/date, quantities, and negation cases.

Baseline: TP 5, FP 2, FN 7, TN 22, precision 71.43%, recall 41.67%, F1 52.63%.
Two false accepts are c10 (all users versus admins only) and n12 (unsupported automatic deployment).
Seven supported examples were rejected. See the full report and review reasons.

## Experimental NLI

Use a Python version with supported PyTorch wheels (e.g. Python 3.12). In a separate environment
install the project's dependencies and optional requirements-nli.txt, then run:

    python -m benchmarks.run_verification --nli --threshold 0.8 --output nli_results.json

Requires model download from Hugging Face and CPU inference. The model is
cross-encoder/nli-deberta-v3-small (Apache-2.0 model card:
https://huggingface.co/cross-encoder/nli-deberta-v3-small).
No external LLM API key is needed. The threshold is illustrative; scores are not calibrated probabilities.
Compare NLI-only and the conservative baseline-plus-NLI gate. The latter cannot recover baseline false
negatives by design: a future fallback must retain original citation, domain, scope, numerical and
attribution guards while distinguishing lexical rejection from hard rejection. Validate on held-out
human labels before adding any production flags. Model download/inference not run in this workspace
because the ML runtime and weights are unavailable. The adapter has an offline mock-label-order test.

## Coverage reporting

enrichment/coverage_experimental.py separates field availability from fact correctness.
It counts the current-leadership field only when at least one current leader has a role, and separately
reports role and verified-LinkedIn counts. The report is experimental, not integrated in the existing
JSON schema or pipeline. It deliberately makes no claim of calibrated correctness.

## Agensi prototype decision

Use Tavily-native retrieval first; no separate buyer keys, CLI or hosted service. Keep the
public-source, claim-evidence focus instead of adding private contact enrichment.
Catalogue snapshot (prices in USD, checked 2026-12-22; live pricing may vary):

| Tool | Published unit price | Use |
| --- | --- | --- |
| Tavily Map a website | 0.0104/10 pages | Discover company URLs |
| Tavily Extract Page Content | 0.0208/10 URLs | Read selected official pages |
| Tavily Search the open web | 0.0104/call | Leadership/profile discovery |
| Tavily Crawl a website | 0.0312/10 results | Possible combined alternative |
| Firecrawl Map | 0.0065/call | Alternative URL discovery |
| Hunter company enrichment | 0.0064/call | Optional firmographics; not needed for MVP |
| Apollo people search | Listed free | Optional candidate discovery; not proof of current association |

Illustrative reference charge: one ten-page map price unit, one ten-URL extraction price unit,
two searches = 0.0520; not a quote or guarantee, extra extracts and provider billing can change it.
Check live Agensi tool schemas, minimum charges and exact estimates using the connected agent before
any paid call; buyer tool charges are separate from the skill purchase.

Sources:
- https://www.agensi.io/tools/tavily
- https://www.agensi.io/tools/firecrawl
- https://www.agensi.io/tools/hunter
- https://www.agensi.io/tools/apollo
- https://www.agensi.io/docs/skills-that-use-tools
- https://www.agensi.io/docs/packaging
- https://www.agensi.io/docs/tools-in-skills

The agensi-skill/ folder is a portable draft with an optional offline quote-integrity validator. The creator confirmed three exact IDs (tavily.web.map, tavily:extract, tavily.web.search) and input schemas using Codex catalogue discovery. The skill uses these IDs and explicit request limits. Response schemas, actual charges, title availability and output quality still require a live, approved test. Four local assertion checks passed for the quote validator (valid, fabricated quote, absent email, missing role/profile evidence). It is not a production-ready or submitted listing. See agensi-skill/references/tool-inputs.md for the first live test. The skill contains no credentials and uses no hosted
FastAPI service. It is limited to legitimate public business research. Confirm commercial rights in
the original project before publishing; this branch is not a publication to the marketplace.

To package only after live checks: zip the contents of agensi-skill (SKILL.md at ZIP root),
attach each of the three listed tools in Creator Studio and verify the tool list. Do not zip the
entire development repo, local .env, model caches or dependencies.

## First live retrieval smoke test (creator-reported)

Supabase: Map succeeded with 2 URLs at $0.0021; Extract succeeded on both at $0.0042; total $0.0063. The account balance was reported as $0.9837 afterward. The returned pages were the homepage and privacy notice; product, capabilities, inferred audience and privacy inbox were obtained, but sales/support contacts and leadership/LinkedIn remained unavailable. Output was partial. The bundled validator reportedly passed against full retrieved Markdown (exit 0, zero errors), which establishes quote integrity for the submitted record, not semantic accuracy. No live Search was run. Sparse Map output and the full Extract data_file format are now handled explicitly in the skill instructions. Next: paid, approved targeted leadership search, optionally extract supporting pages, then test additional domains before release.

## Completed Supabase end-to-end smoke test (creator-reported)

One basic Search cost $0.0104 and returned five results; one was an official event agenda. A follow-up Extract cost $0.0021 and returned the full agenda, with no failed results. All three Agensi tool types have now executed successfully; overall spent $0.0188, reported balance $0.9712. Four event-time roles had source quotations but current tenure did not follow; the event date year was inferred from branding. Current leadership, founder status, sales/support inboxes and verified LinkedIn profiles remained unavailable. The merged record was partial and the quote-integrity validator reportedly exited 0 without errors. This is one smoke test, not an independent accuracy benchmark. Search response shape, price fields and date-sensitive role handling have been added to the skill. Test another SaaS and a non-tech domain with separate capped approvals before packaging.

## Cross-industry batch smoke test (creator-reported)

Postman and Patagonia at revision d3bb97b; elapsed 4m10s total, $0.0584 combined ($0.0292 each). Ten calls attempted, eight succeeded; both Map calls failed without charge. Four pages were extracted per company, with zero page failures. Search fallback recovered both partial records. Postman: product, capabilities, direct audience, two general office inboxes, two present-tense executive roles, one founder with conflicting title; no verified LinkedIn profiles. Patagonia: outdoor gear, used gear offering, inferred sport-specific audience, no public inbox; CEO candidate backed by dated event and matching public profile, founder with no current executive role. A dated event and profile match are not by themselves conclusive of present tenure. Both reported citation validator passes; date and context reviewed manually. Full original page text was not shared with the chat, so these are creator-reported smoke test outcomes, not independently replicated semantic accuracy metrics. Total three-domain tool spend $0.0772. Map reliability (1/3 success) is a limitation, and completeness was partial on 3/3. The upload draft includes explicit Map failure handling and optional date-quote integrity checks. No live re-run of the revised package yet.
