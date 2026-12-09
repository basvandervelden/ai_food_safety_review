"""Small, read-only benchmark of open full-text routes."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import random
from urllib.parse import urlencode
from urllib.request import urlopen

try:
    from . import fulltext_sources as sources
except ImportError:
    import fulltext_sources as sources

ORDER = ("plos_xml", "pmc_native", "openalex", "europe_pmc", "openalex_location", "publisher_landing", "unpaywall")
# A publisher-confirmed CC-BY article with explicit Methods and Results.
POSITIVE_CONTROL = {"doi": "10.1371/journal.pone.0185809"}

def select_records(raw, limit, seed):
    candidates = {}
    for record in raw["papers"]:
        doi = (record.get("doi") or "").strip().lower()
        if record.get("source_group") == "automated_candidate" and doi.startswith("10."):
            candidates.setdefault(doi, record)
    population = [candidates[doi] for doi in sorted(candidates)]
    if not 1 <= limit <= min(30, len(population)):
        raise ValueError(f"limit must be between 1 and {min(30, len(population))}")
    return random.Random(seed).sample(population, limit)

def run(records, config, routes=ORDER, workers=1):
    def evaluate(record):
        results = []
        for source in routes:
            result = getattr(sources, f"fetch_{source}")(record, config)
            # Do not publish, print, or persist article text or section headings.
            status = result.get("status", "error")
            sections = result.get("sections") or {}
            detected = sources.usable_sections(sections) if status == "ok" else {}
            results.append({
                "source": source, "status": status, "format": result.get("format"),
                "license": result.get("license"), "reason": result.get("detail"),
                "copy_listed": result.get("discovered"),
                "processing_allowed": result.get("processing_allowed"),
                "body_retrieved": status in {"ok", "retrieved_needs_parsing"},
                "section_state": result.get("section_state"),
                "methods_detected": detected.get("methods"), "results_detected": detected.get("results"),
                "methods_and_results": bool(detected) and all(detected.values()),
                "retained_section_count": len(sections) if status == "ok" else None,
            })
        return {"doi": record["doi"], "results": results}

    if workers == 1:
        rows = [evaluate(record) for record in records]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            rows = list(pool.map(evaluate, records))
    seen = set()
    summary = {}
    for source in routes:
        outcomes = [next(x for x in row["results"] if x["source"] == source) for row in rows]
        usable = {i for i, outcome in enumerate(outcomes) if outcome["methods_and_results"]}
        summary[source] = {
            "statuses": dict(Counter(x["status"] for x in outcomes)),
            "reasons": dict(Counter(x["reason"] for x in outcomes if x["reason"])),
            "copy_listed_n": sum(x["copy_listed"] is True for x in outcomes),
            "processing_allowed_n": sum(x["processing_allowed"] is True for x in outcomes),
            "body_retrieved_n": sum(x["body_retrieved"] for x in outcomes),
            "manual_content_review_n": sum(x["body_retrieved"] and not x["methods_and_results"]
                                           for x in outcomes),
            "methods_and_results_n": len(usable),
            "additional_usable_n": len(usable - seen),
        }
        seen |= usable
    return {
        "records_n": len(rows),
        "body_retrieved_across_routes_n": sum(any(x["body_retrieved"] for x in row["results"]) for row in rows),
        "usable_across_routes_n": len(seen),
        "route_order": list(routes), "by_route": summary, "records": rows,
    }

def free_openalex_budget(api_key, limit):
    """Fail closed: test only on a verified free balance, with headroom."""
    try:
        url = "https://api.openalex.org/rate-limit?" + urlencode({"api_key": api_key})
        with urlopen(url, timeout=8) as response:
            rates = json.load(response)["rate_limit"]
        costs = rates["endpoint_costs_usd"]
        file_costs = [float(value) for name, value in costs.items()
                      if "content" in name.lower() or "download" in name.lower()]
        if not file_costs or not all(0 < n <= 0.02 for n in file_costs):
            return False
        return (float(rates["prepaid_balance_usd"]) == 0
                and float(rates["daily_budget_usd"]) == 1
                and float(rates["daily_remaining_usd"]) >= 2 * limit * max(file_costs) + 0.20)
    except (OSError, KeyError, TypeError, ValueError):
        return False

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path("data/papers.json"))
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--seed", type=int, default=20261209)
    parser.add_argument("--free-only", action="store_true", help="Skip metered OpenAlex content unless free-only budget is verified")
    parser.add_argument("--positive-control", action="store_true", help="Run a known open article separately from the sample")
    parser.add_argument("--route", action="append", choices=ORDER)
    parser.add_argument("--output", type=Path, default=Path("output/fulltext-pilot/report.json"))
    args = parser.parse_args()
    routes = tuple(s for s in ORDER if not args.route or s in args.route)
    try:
        records = select_records(json.loads(args.input.read_text()), args.limit, args.seed)
    except ValueError as exc:
        parser.error(str(exc))
    config = {"api_key": os.getenv("OPENALEX_API_KEY", ""), "email": os.getenv("UNPAYWALL_EMAIL", ""), "grobid_url": os.getenv("GROBID_URL", "")}
    verify_budget = args.free_only and "openalex" in routes and bool(config["api_key"])
    budget_status = ("verified" if free_openalex_budget(config["api_key"], args.limit + int(args.positive_control)) else "not_verified") if verify_budget else "not_checked"
    if budget_status == "not_verified":
        config["api_key"] = ""
    report = run(records, config, routes, workers=3)
    if args.positive_control:
        report["positive_control"] = run([POSITIVE_CONTROL], config, routes)["records"][0]
    report["openalex_free_budget"] = budget_status
    report["sample_seed"] = args.seed
    report["input"] = args.input.name
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({key: value for key, value in report.items() if key != "records"}, indent=2))

if __name__ == "__main__":
    main()
