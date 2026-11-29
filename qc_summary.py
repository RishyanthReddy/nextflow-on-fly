"""Review a completed MultiQC run with a configured chat model."""

import argparse
import json
import os
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


DEFAULT_MODEL = "tencent/hy4-flash"
DEFAULT_REPORT = Path("results/multiqc_data/multiqc_data.json")
QC_STATUSES = {"pass", "warn", "fail"}


class InvalidReview(ValueError):
    def __init__(self, message, usage):
        super().__init__(message)
        self.usage = usage


def read_qc_facts(report_path):
    report = json.loads(report_path.read_text())
    records = report["report_saved_raw_data"]["multiqc_fastqc"]
    if not records:
        raise ValueError("MultiQC did not contain any FastQC records")

    facts = {}
    for read_id, record in sorted(records.items()):
        checks = {
            name: status
            for name, status in record.items()
            if isinstance(status, str) and status in QC_STATUSES and status != "pass"
        }
        facts[read_id] = {"total_sequences": int(record["Total Sequences"]), "flags": checks}
    return facts


def validate_findings(reply, facts):
    if not isinstance(reply, dict) or not isinstance(reply.get("findings"), list):
        raise ValueError("The model did not return a findings list")

    findings = []
    seen = set()
    for finding in reply["findings"]:
        if not isinstance(finding, dict):
            raise ValueError("The model returned a finding with the wrong format")
        read_id, check, status = (finding.get(key) for key in ("read_id", "check", "status"))
        if not all(isinstance(value, str) for value in (read_id, check, status)):
            raise ValueError("The model omitted a finding's read ID, check, or status")
        if facts.get(read_id, {}).get("flags", {}).get(check) != status:
            raise ValueError("A model finding did not match the FastQC evidence")
        key = (read_id, check)
        if key in seen:
            raise ValueError("The model repeated a finding")
        seen.add(key)
        findings.append({"read_id": read_id, "check": check, "status": status})

    failed_reads = {read_id for read_id, fact in facts.items() if "fail" in fact["flags"].values()}
    covered_reads = {finding["read_id"] for finding in findings if finding["status"] == "fail"}
    if failed_reads - covered_reads:
        raise ValueError("The model missed one or more reads with a failed QC check")
    return findings


def chat_completion(base_url, model, instructions, inputs, max_tokens, api_key):
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": json.dumps(inputs)},
        ],
        "response_format": {"type": "json_object"},
        "max_tokens": max_tokens,
        "stream": False,
    }
    request = Request(
        f"{base_url.rstrip('/')}/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    if api_key:
        request.add_unredirected_header("Authorization", f"Bearer {api_key}")

    with urlopen(request, timeout=45) as response:
        return json.load(response)


def request_review(base_url, model, facts, api_key=None):
    instructions = (
        "You review FastQC results produced by MultiQC. Return one JSON object with a findings array. "
        "Each finding contains read_id, check, and status copied exactly from the supplied facts. "
        "Prioritize failed checks and include at least one failed check for each read with a failure. "
        "Include at most two findings per read. Do not infer whether a sample should be discarded."
    )
    result = chat_completion(base_url, model, instructions, facts, 1200, api_key)
    usage = result.get("usage")
    try:
        reply = json.loads(result["choices"][0]["message"]["content"])
        findings = validate_findings(reply, facts)
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise InvalidReview(str(exc), usage) from exc
    return {
        "model": model,
        "findings": findings,
        "usage": usage,
    }


def request_airway_review(base_url, model, facts, api_key=None, on_retry=None):
    """Select findings by ID to keep the model output small and evidence-bound."""
    instructions = (
        'Return {"selected":[1,2]} with integer IDs from the supplied rows. '
        'Rows are [id, read, check, status]. Include at least one fail ID for every read with a fail. '
        'Select at least one ID. Include at most two IDs per read. Add warnings only when useful. '
        'Do not repeat IDs or return any other fields.'
    )
    by_read = {}
    evidence = {}
    for read_id, fact in facts.items():
        if not fact["flags"]:
            continue
        by_read[read_id] = rows = []
        for check, status in fact["flags"].items():
            number = len(evidence) + 1
            rows.append([number, read_id, check, status])
            evidence[number] = {"read_id": read_id, "check": check, "status": status}

    usage = Counter()
    requests = 0

    def review(reads):
        nonlocal requests
        requests += 1
        rows = [row for read in reads for row in by_read[read]]
        try:
            result = chat_completion(base_url, model, instructions, rows, 2400, api_key)
        except HTTPError as exc:
            if exc.code not in (408, 429, 500, 502, 503, 504):
                raise
            raise InvalidReview("Transient model endpoint error", dict(usage)) from exc
        except (URLError, TimeoutError) as exc:
            raise InvalidReview("Model endpoint unavailable", dict(usage)) from exc
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            value = (result.get("usage") or {}).get(key)
            if isinstance(value, int):
                usage[key] += value
        try:
            reply = json.loads(result["choices"][0]["message"]["content"])
            allowed = {row[0] for row in rows}
            if not isinstance(reply, dict) or set(reply) != {"selected"}:
                raise ValueError("Expected only selected IDs")
            selected = reply["selected"]
            if not isinstance(selected, list) or not selected or any(
                type(number) is not int or number not in allowed for number in selected
            ):
                raise ValueError("Expected IDs from this batch")
            findings = [evidence[number] for number in selected]
            if any(count > 2 for count in Counter(item["read_id"] for item in findings).values()):
                raise ValueError("Too many findings for one read")
            return validate_findings({"findings": findings}, {read: facts[read] for read in reads})
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise InvalidReview(str(exc), dict(usage)) from exc

    reads = list(by_read)
    findings = []
    if reads:
        try:
            findings = review(reads)
        except InvalidReview:
            if on_retry:
                on_retry()
            for start in range(0, len(reads), 4):
                findings.extend(review(reads[start:start + 4]))
    return {"model": model, "findings": findings, "usage": dict(usage), "requests": requests}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--model", default=os.environ.get("QC_MODEL_ID", DEFAULT_MODEL))
    parser.add_argument("--call", action="store_true", help="Make one configured model request")
    args = parser.parse_args()

    try:
        facts = read_qc_facts(args.report)
        if not args.call:
            print(json.dumps({"model": args.model, "mode": "preview", "facts": facts}, indent=2))
            return
        base_url = os.environ.get("QC_MODEL_BASE_URL")
        if not base_url:
            parser.error("QC_MODEL_BASE_URL is required with --call")
        result = request_review(base_url, args.model, facts, os.environ.get("QC_MODEL_API_KEY"))
        print(json.dumps(result, indent=2))
    except InvalidReview as exc:
        print(json.dumps({"model": args.model, "error": str(exc), "usage": exc.usage}, indent=2))
        parser.exit(2)
    except HTTPError as exc:
        parser.exit(1, f"Model request failed (HTTP {exc.code})\n")
    except (URLError, TimeoutError) as exc:
        parser.exit(1, f"Model request failed ({type(exc).__name__})\n")
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        parser.exit(1, f"Could not review the QC report: {exc}\n")


if __name__ == "__main__":
    main()
