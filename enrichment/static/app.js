const form = document.querySelector("#enrichment-form");
const inputs = document.querySelector("#run-inputs");
const domainsInput = document.querySelector("#domains");
const crawlOnly = document.querySelector("#crawl-only");
const submit = document.querySelector("#submit");
const download = document.querySelector("#download");
const runStatus = document.querySelector("#run-status");
const statusLine = document.querySelector("#status");
const progress = document.querySelector("#run-progress");
const emptyState = document.querySelector("#empty-state");
const comparison = document.querySelector("#comparison");
const comparisonRows = document.querySelector("#comparison-rows");
const results = document.querySelector("#results");
const statuses = {
  pending: "Queued", running: "In progress", completed: "Complete",
  partial: "Partial", failed: "Failed", interrupted: "Interrupted",
};
const relationships = {
  current: "Current leadership verified",
  founder: "Founder · current role unverified",
  former: "Former leadership",
  unspecified: "Association verified · current role unverified",
};
let currentRun = null;
let running = false;
const renderedResults = new Map();

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function sourceLink(url, label) {
  try {
    const parsed = new URL(url);
    if (!["https:", "http:"].includes(parsed.protocol)) return element("span", label);
    const anchor = element("a", label);
    anchor.href = parsed.href;
    anchor.target = "_blank";
    anchor.rel = "noopener noreferrer";
    return anchor;
  } catch {
    return element("span", label);
  }
}

function appendEvidence(parent, evidence, label) {
  if (!evidence) return;
  const citation = element("div", undefined, "evidence");
  const sources = element("span", undefined, "evidence-links");
  sources.append(sourceLink(evidence.source_url, label ?? (evidence.source_type === "search" ? "Search source" : "Source page")));
  if (evidence.feature_scope) {
    sources.append(sourceLink(evidence.feature_scope.source_url, "Pricing evidence"));
  }
  citation.append(sources);
  const details = detailsSection(citation, "Evidence quote", "quote-details");
  const quote = element("blockquote", undefined, "citation");
  quote.append(element("p", "“" + evidence.quote.replace(/\s+/g, " ") + "”"));
  const context = [evidence.section, evidence.publisher].filter(Boolean).join(" · ");
  if (context) quote.append(element("p", context, "muted"));
  if (evidence.feature_scope) {
    quote.append(element("p", "Pricing: “" + evidence.feature_scope.quote.replace(/\s+/g, " ") + "”"));
  }
  details.append(quote);
  parent.append(citation);
}

function resultSection(parent, title) {
  const section = element("section", undefined, "card-section");
  section.append(element("h4", title));
  parent.append(section);
  return section;
}

function detailsSection(parent, label, className = "details") {
  const details = element("details", undefined, className);
  details.append(element("summary", label));
  parent.append(details);
  return details;
}

function renderFacts(card, company) {
  const overview = resultSection(card, "Company overview");
  if (company.overview) {
    for (const claim of [company.overview.product, company.overview.capabilities]) {
      overview.append(element("p", claim.text));
      appendEvidence(overview, claim.evidence);
    }
  } else if (company.overview_fragments.length) {
    overview.append(element("p", "Partial overview · verified fragments", "badge partial"));
    for (const fragment of company.overview_fragments) {
      overview.append(element("p", fragment.claim.text));
      appendEvidence(overview, fragment.claim.evidence);
    }
  } else {
    overview.append(element("p", "A two-sentence overview could not be verified.", "muted"));
  }

  const audience = resultSection(card, "Target audience");
  if (company.target_audience) {
    const scopeLabels = { company: "Company-wide", plan: "Plan-specific", use_case: "Use-case-specific" };
    const segments = company.audience_segments?.length ? company.audience_segments : [company.target_audience];
    for (const claim of segments) {
      audience.append(element("span", claim.inferred ? "Inferred audience" : "Stated on site",
        claim.inferred ? "badge inferred" : "badge"));
      if (scopeLabels[claim.scope]) {
        audience.append(" ", element("span", [scopeLabels[claim.scope], claim.scope_label].filter(Boolean).join(" · "), "muted"));
      }
      audience.append(element("p", claim.text));
      appendEvidence(audience, claim.evidence);
    }
  } else {
    audience.append(element("p", "Target audience unavailable.", "muted"));
  }

  const columns = element("div", undefined, "card-columns");
  const contactSection = resultSection(columns, "Public contacts");
  const contacts = element("ul", undefined, "fact-list");
  for (const contact of company.contacts) {
    const row = element("li");
    row.append(element("strong", contact.email),
      element("span", contact.purpose ?? "Purpose unknown", "role-meta muted"));
    if (contact.evidence) appendEvidence(row, contact.evidence, "Contact source");
    else row.append(sourceLink(contact.source_url, "Contact source"));
    contacts.append(row);
  }
  contactSection.append(contacts.childElementCount ? contacts : element("p", "No public email verified.", "muted"));

  const leadership = resultSection(columns, "Leadership");
  const leaders = element("ul", undefined, "fact-list leadership");
  for (const person of company.leadership) {
    const row = element("li");
    row.append(element("strong", person.name), element("span", relationships[person.relationship], "role-meta muted"));
    if (person.role) {
      const roleLabel = person.relationship === "current" ? "Verified title" : "Title in cited source";
      row.append(element("span", roleLabel + " · " + person.role, "role-meta"));
    }
    if (person.linkedin) {
      const links = element("p");
      links.append(sourceLink(person.linkedin.url, "LinkedIn"));
      row.append(links);
      if (person.linkedin.evidence) appendEvidence(row, person.linkedin.evidence, "Profile evidence");
      else row.append(sourceLink(person.linkedin.source_url, "Profile evidence"));
      for (const evidence of person.linkedin.corroboration ?? []) appendEvidence(row, evidence, "Identity corroboration");
    } else {
      const profileStatus = {
        budget_exhausted: "Profile search budget exhausted",
        ambiguous: "Ambiguous profiles",
        insufficient_evidence: "Insufficient public evidence",
      };
      row.append(element("span", profileStatus[person.linkedin_status] ?? "LinkedIn unverified", "role-meta muted"));
    }
    appendEvidence(row, person.evidence);
    for (const evidence of person.corroboration) appendEvidence(row, evidence);
    leaders.append(row);
  }
  leadership.append(leaders.childElementCount ? leaders : element("p", "No person verified", "muted"));
  card.append(columns);

  if (company.confidence) {
    const confidence = company.confidence;
    const section = resultSection(card, "Confidence");
    section.append(element("strong", Math.round(confidence.score * 100) + " / 100 · overall quality"));
    section.append(element("p",
      "Evidence strength " + Math.round(confidence.evidence_quality * 100) + "%"
      + " · Core field completeness " + Math.round(confidence.field_completeness * 100) + "%",
      "muted"));
    section.append(element("p", confidence.explanation, "muted"));
    if (confidence.missing_fields.length) {
      section.append(element("p", "Missing evidence for " + confidence.missing_fields.join(", ") + ".", "muted"));
    }
  }
}

function renderDetails(card, { sources, warnings, limitations, usage, actions, elapsed_seconds }) {
  if (warnings.length || limitations.length) {
    const notices = detailsSection(card, "Warnings and limitations (" + (warnings.length + limitations.length) + ")");
    const list = element("ul", undefined, "detail-list");
    for (const message of [...warnings, ...limitations]) list.append(element("li", message));
    notices.append(list);
  }
  if (sources.length || actions.length) {
    const activity = detailsSection(card, "Sources and crawl activity");
    const list = element("ul", undefined, "detail-list");
    for (const source of sources) {
      const row = element("li");
      row.append(sourceLink(source.url, source.title || source.url));
      if (source.source_type === "search") row.append(" · Search excerpt");
      list.append(row);
    }
    for (const action of actions) {
      list.append(element("li", [action.kind, action.target, action.reason + " " + action.outcome].join(" · ")));
    }
    activity.append(list);
  }
  if (usage.attempts.length) {
    const details = detailsSection(card, "Usage and estimated cost");
    const used = usage.totals;
    details.append(element("p", [
      (elapsed_seconds ?? "Unknown") + " s", used.groq_calls + " Groq calls",
      used.groq_retries + " retries", used.search_calls + " searches",
    ].join(" · ")));
    details.append(element("p", "Reported Groq tokens " + (used.reported_total_tokens ?? "unknown")
      + " · Calls with unknown usage " + used.groq_calls_with_unknown_usage));
    if (used.list_price_estimate_usd !== null) {
      details.append(element("p", "Groq list-price estimate $" + used.list_price_estimate_usd.toFixed(6)
        + (used.list_price_estimate_partial ? " (partial)" : "")));
    }
    if (used.search_calls) {
      details.append(element("p", "Reported search credits " + (used.reported_search_credits ?? "unknown")));
      if (used.search_list_price_estimate_usd !== null) {
        details.append(element("p", "Search list-price estimate $" + used.search_list_price_estimate_usd.toFixed(3)));
      }
    }
  }
}

function renderResult(data, index) {
  const { domain, company, error, counts } = data;
  const card = element("article", undefined, "result-card");
  card.dataset.domain = domain;
  const heading = element("div", undefined, "card-heading");
  const title = element("h3", domain);
  title.id = "company-" + index;
  title.tabIndex = -1;
  heading.append(title, element("span", statuses[data.status], "badge " + data.status));
  card.append(heading, element("p", [
    counts.pages + " pages", counts.contacts + " contacts", counts.leaders + " leaders",
    counts.linkedin_profiles + " LinkedIn profiles",
  ].join(" · "), "muted card-counts"));
  if (company?.identity?.evidence.length) {
    const identity = element("p", company.identity.display_name + " · ", "metadata");
    identity.append(sourceLink(company.identity.evidence[0].source_url, "Company identity source"));
    card.append(identity);
  }
  if (error) card.append(element("p", error, "error"));
  if (company) renderFacts(card, company);
  renderDetails(card, data);
  return card;
}

function renderComparison(index, { domain, status, stage, company, counts }) {
  let row = comparisonRows.rows[index];
  if (!row) {
    row = comparisonRows.insertRow();
    const header = element("th");
    header.scope = "row";
    row.append(header);
    for (let column = 1; column < 8; column++) row.insertCell();
  }
  const [name, overview, audience, contacts, leaders, linkedin, quality, state] = row.cells;
  const unavailable = counts ? "Unavailable" : "—";
  if (counts) {
    if (!name.firstElementChild || name.textContent !== domain) {
      const link = element("a", domain);
      link.href = "#company-" + index;
      name.replaceChildren(link);
    }
  } else {
    name.textContent = domain;
  }
  overview.textContent = company?.overview ? "Available" : company?.overview_fragments.length ? "Partial" : unavailable;
  audience.textContent = company?.target_audience ? "Available" : unavailable;
  contacts.textContent = counts?.contacts ?? "—";
  leaders.textContent = counts?.leaders ?? "—";
  linkedin.textContent = counts?.linkedin_profiles ?? "—";
  quality.textContent = company?.confidence ? Math.round(company.confidence.score * 100) + " / 100" : "—";
  state.replaceChildren(element("span", statuses[status], "badge " + status));
  if (stage) state.append(element("span", stage, "stage muted"));
  comparison.hidden = false;
}

comparisonRows.addEventListener("click", event => {
  if (event.target.closest("a") || window.getSelection()?.toString()) return;
  event.target.closest("tr")?.querySelector("th a")?.click();
});

function renderProgress(domains) {
  const done = domains.filter(item => !["pending", "running"].includes(item.status)).length;
  statusLine.textContent = "Processed " + done + " of " + domains.length + " companies.";
  progress.max = domains.length || 1;
  progress.value = done;
  progress.hidden = false;
  while (comparisonRows.rows.length > domains.length) comparisonRows.deleteRow(-1);
  domains.forEach((item, index) => {
    if (!renderedResults.has(index)) renderComparison(index, item);
  });
}

function renderRun(data) {
  currentRun = data;
  const totals = data.summary;
  statusLine.textContent = [
    totals.domains + " processed", totals.completed + " complete",
    totals.partial + " partial", totals.failed + " failed",
  ].join(" · ");
  progress.hidden = true;
  while (comparisonRows.rows.length > data.results.length) comparisonRows.deleteRow(-1);
  const summary = element("p", "Run " + data.run_id + " · "
    + new Date(data.finished_at ?? data.started_at).toLocaleString(), "metadata");
  summary.id = "run-summary";
  data.results.forEach((result, index) => renderFinalized(index, result));
  results.prepend(summary);
  download.disabled = false;
}

function renderFinalized(index, result) {
  const content = JSON.stringify(result);
  const previous = renderedResults.get(index);
  if (previous?.content === content) return;
  const card = renderResult(result, index);
  if (previous) {
    previous.card.replaceWith(card);
  } else {
    const next = [...renderedResults.keys()].filter(value => value > index).sort((a, b) => a - b)[0];
    results.insertBefore(card, renderedResults.get(next)?.card ?? null);
  }
  renderedResults.set(index, { content, card });
  renderComparison(index, result);
}

async function readEvents(response) {
  if (!response.ok || !response.body) throw new Error("Run unavailable");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let complete = false;
  try {
    while (!complete) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let end = buffer.indexOf("\n");
      while (end >= 0) {
        const event = JSON.parse(buffer.slice(0, end));
        buffer = buffer.slice(end + 1);
        if (event.type === "progress") renderProgress(event.domains);
        if (event.type === "result") renderFinalized(event.index, event.result);
        if (event.type === "error") throw new Error(event.message === "Server configuration is incomplete."
          ? event.message : "Run unavailable");
        if (event.type === "complete") {
          renderRun(event.run);
          complete = true;
        }
        end = buffer.indexOf("\n");
      }
    }
    if (!complete) throw new Error("Run unavailable");
  } finally {
    reader.releaseLock();
  }
}

crawlOnly.addEventListener("change", () => {
  submit.textContent = crawlOnly.checked ? "Crawl sources" : "Run enrichment";
});

form.addEventListener("submit", async event => {
  event.preventDefault();
  if (running) return;
  const domains = domainsInput.value.split(/[,\r\n]+/).map(value => value.trim()).filter(Boolean);
  runStatus.hidden = false;
  statusLine.classList.remove("error");
  if (domains.length === 0 || domains.some(domain => domain.length > 300)) {
    statusLine.textContent = "Enter at least one domain. Each entry can have up to 300 characters.";
    statusLine.classList.add("error");
    return;
  }
  const sourceMode = crawlOnly.checked;
  currentRun = null;
  running = true;
  inputs.disabled = true;
  download.disabled = true;
  results.replaceChildren();
  comparisonRows.replaceChildren();
  emptyState.hidden = true;
  if (window.location.hash.startsWith("#company-")) history.replaceState(null, "", "#results-heading");
  renderedResults.clear();
  renderProgress(domains.map(domain => ({ domain, status: "pending" })));
  try {
    const response = await fetch("/api/enrich/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ domains, crawl_only: sourceMode }),
    });
    await readEvents(response);
  } catch (error) {
    statusLine.textContent = error.message === "Server configuration is incomplete."
      ? "Server configuration is incomplete. Check the local setup before retrying."
      : "The run could not be completed. Try again.";
    statusLine.classList.add("error");
    progress.hidden = true;
    Array.from(comparisonRows.rows).forEach((row, index) => {
      if (!renderedResults.has(index)) {
        renderComparison(index, { domain: row.cells[0].textContent, status: "interrupted" });
      }
    });
  } finally {
    inputs.disabled = false;
    running = false;
  }
});

download.addEventListener("click", () => {
  if (!currentRun) return;
  const blob = new Blob([JSON.stringify(currentRun, null, 2) + "\n"], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const anchor = element("a");
  anchor.href = url;
  anchor.download = "lead-enrichment-" + currentRun.run_id + ".json";
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});
