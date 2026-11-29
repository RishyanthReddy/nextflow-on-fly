"""Approved recovery action and bounded planning context for the airway workflow."""

import csv
import logging
import subprocess
import sys

from failure_diagnosis import MISSING_INPUTS
from incident_search import find_incident
from recovery_graph import assess_edges, supports_prior_fix


ACTION = "check_staged_inputs"
AUTHORISED_RECOVERY = "restore_airway_manifest"
BOOTSTRAP = {
    "id": "airway_inputs",
    "workflow": "airway",
    "lesson": "An earlier airway run stopped because required inputs were missing. "
              "After the operator restored the pinned inputs, it finished.",
    "recommended_preflight": ACTION,
    "evidence": {"diagnosis": "input_fix", "outcome": "report_ready"},
    "href": "/demo#recovery",
}


def airway_inputs_present(directory):
    if not (directory / "gencode.v27.transcripts.fa.gz").is_file():
        return False
    try:
        with (directory / "airway.csv").open(newline="") as source:
            rows = list(csv.DictReader(source))
        return bool(rows) and all(
            row.get(field) and (directory / row[field]).is_file()
            for row in rows for field in ("read1", "read2")
        )
    except (OSError, UnicodeError, csv.Error):
        return False


def check_manifest_recovery(pinecone_url, decisions_url):
    if not pinecone_url or not decisions_url:
        return None
    evidence = (MISSING_INPUTS,)
    try:
        incident = find_incident(pinecone_url, evidence)
        if not incident:
            return None
        judgment = assess_edges(decisions_url, evidence, incident)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        logging.warning("Automatic input recovery could not verify a matching incident")
        return None
    if judgment["failure_class"] != "input_fix" or not supports_prior_fix(judgment):
        return None
    return {"incident": incident["title"], "failure_class": judgment["failure_class"],
            "jev_request_id": judgment["request_id"]}


def rebuild_airway_manifest(root, directory, log, env, stopping, hold_lost):
    # Only reconstruct the sheet from files already present. The pinned
    # manifest and reference checksum are checked by the existing stager.
    with subprocess.Popen(
        [sys.executable, str(root / "airway/prepare.py"), str(directory)],
        cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT,
        start_new_session=True,
    ) as process:
        for _ in range(300):
            if stopping.is_set() or hold_lost.is_set():
                break
            try:
                return process.wait(timeout=1) == 0
            except subprocess.TimeoutExpired:
                pass
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    return False
