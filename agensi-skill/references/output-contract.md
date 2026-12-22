# Output contract

Return one record per domain with:

- domain (normalized hostname)
- product and capabilities: each null or {text, source_url, quote}
- target_audience: null or {text, inferred, source_url, quote}
- public_business_contacts: list of {email, purpose, source_url, quote}; only role-based public company inboxes; no guessed addresses
- leadership: list of {name, role, relationship: current/founder/former/unspecified, source_url, quote, role_context: null or short description (e.g. role at dated event), evidence_date: null or {date, inferred, source_url, quote}, linkedin_url: null or verified public profile URL, profile_evidence: null or {source_url, quote}}
- field_status: product, capabilities, target_audience, public_business_contacts, current_leadership and linkedin, each supported/partial/unavailable
- limitations: list of specific missing fields, conflicts, inaccessible pages or exhausted budgets
- tool_usage: tool names, actual calls and reported charges; unknown if not reported
- status: completed/partial/failed; completed requires all requested fields supported, partial means some are unresolved, failed means no usable evidence

A non-null claim must have an actual quotation and source URL from retrieved content. A source reference is not a guarantee that the source is true. Label audience inference explicitly. Evidence date is distinct from current-role status; for an inferred year disclose the inference and cite the exact evidence. Verify date quotations as well as role quotations; the offline validator checks date-quote presence and ISO date format, not whether the year or tenure interpretation follows from that quote. No numerical confidence unless independently calibrated.
