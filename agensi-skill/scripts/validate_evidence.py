"""Offline quote integrity check; reads one JSON envelope from stdin, no network."""
import json
from datetime import date
import re
import sys
from urllib.parse import urlsplit


def normalize(value):
    return " ".join(value.split()) if isinstance(value, str) else ""


def validate(envelope):
    if not isinstance(envelope, dict):
        return ["Expected a JSON object."]
    sources = envelope.get("sources")
    records = envelope.get("records")
    if not isinstance(sources, dict) or not isinstance(records, list):
        return ["Expected sources URL-to-text map and records list."]
    errors = []

    def check(item, path):
        if not isinstance(item, dict):
            errors.append(f"{path}: expected object")
            return False
        url = item.get("source_url")
        quote = normalize(item.get("quote"))
        if not isinstance(url, str):
            errors.append(f"{path}: missing source URL")
            return False
        try:
            parts = urlsplit(url)
            valid = parts.scheme in ("https", "http") and parts.hostname and not parts.username
        except ValueError:
            valid = False
        if not valid:
            errors.append(f"{path}: invalid URL")
            return False
        if not quote or quote not in normalize(sources.get(url)):
            errors.append(f"{path}: quote not present in retrieved source text")
            return False
        return True

    if not records:
        return ["Expected at least one record."]

    for index, record in enumerate(records):
        p = f"records[{index}]"
        if not isinstance(record, dict):
            errors.append(f"{p}: expected object")
            continue
        domain = record.get("domain")
        if not isinstance(domain, str) or not domain.strip():
            errors.append(f"{p}: missing domain")
            domain = ""
        for key in ("product", "capabilities", "target_audience"):
            if key not in record:
                errors.append(f"{p}.{key}: field missing")
            elif record[key] is not None:
                check(record[key], f"{p}.{key}")
        for key in ("public_business_contacts", "leadership"):
            items = record.get(key)
            if not isinstance(items, list):
                errors.append(f"{p}.{key}: expected list")
                continue
            for j, item in enumerate(items):
                path = f"{p}.{key}[{j}]"
                if not check(item, path):
                    continue
                if key == "public_business_contacts":
                    email = item.get("email")
                    if not isinstance(email, str) or email.count("@") != 1:
                        errors.append(f"{path}: invalid email")
                        continue
                    host = email.rsplit("@", 1)[1].lower()
                    dom = domain.lower().rstrip(".")
                    if not dom or (host != dom and not host.endswith("." + dom)):
                        errors.append(f"{path}: email not on company domain")
                    if not re.search(r"(?<![\\w.+-])" + re.escape(email) + r"(?![\\w@+-])",
                                     item["quote"], flags=re.IGNORECASE):
                        errors.append(f"{path}: email not present in quotation")
                else:
                    if item.get("relationship") == "current" and not item.get("role"):
                        errors.append(f"{path}: current leadership requires a role")
                    if item.get("evidence_date") is not None:
                        event_date = item["evidence_date"]
                        if check(event_date, path + ".evidence_date"):
                            try:
                                value = event_date.get("date")
                                if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                                    raise ValueError("Expected YYYY-MM-DD")
                                date.fromisoformat(value)
                            except ValueError:
                                errors.append(f"{path}.evidence_date: invalid ISO date")
                            if not isinstance(event_date.get("inferred"), bool):
                                errors.append(f"{path}.evidence_date: inferred must be boolean")
                    if item.get("linkedin_url"):
                        link = item["linkedin_url"]
                        try:
                            parts = urlsplit(link)
                            valid = (parts.scheme == "https" and parts.hostname in
                                     ("linkedin.com", "www.linkedin.com") and
                                     parts.path.startswith("/in/") and not parts.username)
                        except (ValueError, TypeError, AttributeError):
                            valid = False
                        if not valid:
                            errors.append(f"{path}: invalid individual LinkedIn URL")
                        check(item.get("profile_evidence"), path + ".profile_evidence")
    return errors


def main():
    try:
        envelope = json.load(sys.stdin)
        errors = validate(envelope)
    except (ValueError, TypeError) as exc:
        errors = [f"Invalid JSON input: {exc}"]
    print(json.dumps({"valid": not errors, "errors": errors,
                      "scope": "quote integrity only, not truth or semantic entailment"}))
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
