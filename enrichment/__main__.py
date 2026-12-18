import argparse
import asyncio
import sys
from pathlib import Path

from .pipeline import ConfigurationError, run


def main() -> int:
    parser = argparse.ArgumentParser(description="Enrich public company domains with Groq.")
    parser.add_argument("domains", nargs="+", help="Company domains or homepage URLs")
    parser.add_argument("--output", type=Path, help="Write the JSON results to this file")
    parser.add_argument("--crawl-only", action="store_true", help="List crawled sources without calling Groq")
    args = parser.parse_args()
    try:
        results = asyncio.run(run(args.domains, crawl_only=args.crawl_only))
    except ConfigurationError as exc:
        print(exc, file=sys.stderr)
        return 2
    payload = results.model_dump_json(indent=2)
    if args.output:
        args.output.write_text(payload + "\n", encoding="utf-8")
    else:
        print(payload)
    print(f"Run {results.run_id}: {results.summary}", file=sys.stderr)
    return int(bool(results.summary["failed"]))


if __name__ == "__main__":
    raise SystemExit(main())
