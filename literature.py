"""Attach a public literature reference to an observed FastQC flag."""

import json
import os
import subprocess


CHECKS = {
    "sequence_duplication_levels": (
        "27156886",
        "FastQC flags repeated read sequences. In the RNA-seq protocols studied, sampling and fragmentation "
        "also explained many computationally identified duplicates. The PCR contribution in this run is unknown.",
    ),
    "overrepresented_sequences": (
        "30254741",
        "FastQC found a sequence above its frequency threshold. This finding alone does not identify its origin. "
        "Wingett and Andrews describe mapping reads to a panel of references to investigate sample origin and contamination.",
    ),
}


def research_flag(executable, facts, review):
    if not executable:
        return {"status": "disabled"}
    preferred = [
        (item["read_id"], item["check"])
        for item in review.get("findings", [])
        if item["check"] in CHECKS
    ]
    candidates = [
        (read, check)
        for read, fact in facts.items()
        for check in CHECKS
        if fact["flags"].get(check) in ("warn", "fail")
    ]
    if not candidates:
        return {"status": "no_supported_flag"}
    read, check = (preferred or candidates)[0]
    pmid, explanation = CHECKS[check]
    fact = facts[read]
    finding = {"read_id": read, "check": check, "status": fact["flags"][check],
               "total_sequences": fact["total_sequences"]}
    env = {name: os.environ[name] for name in ("HOME", "PATH", "SSL_CERT_FILE", "SSL_CERT_DIR") if name in os.environ}
    try:
        result = subprocess.run(
            [executable, "--no-telemetry", "discover", "pubmed", f"{pmid}[PMID]", "--limit", "1"],
            env=env, check=True, capture_output=True, text=True, timeout=30,
        )
        paper, = json.loads(result.stdout)
        if (paper["id"] != pmid or paper["source"] != "pubmed"
                or not isinstance(paper["title"], str) or not 0 < len(paper["title"]) <= 500):
            raise ValueError("Unexpected PubMed result")
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return {"status": "unavailable", "finding": finding}
    return {
        "status": "complete", "provider": "OpenResearch", "finding": finding,
        "explanation": explanation,
        "citation": {"title": paper["title"], "pmid": pmid, "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"},
    }
