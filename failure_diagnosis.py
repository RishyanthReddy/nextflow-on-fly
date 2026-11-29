"""Get an advisory Jev classification without sharing raw Nextflow logs."""

import json
import math
import re
from urllib.request import Request, urlopen


MODEL = "typesafe/jev-1.14"
MISSING_INPUTS = "A required workflow input file is absent from the staging directory."
JAVA_FONTS = "Java could not load fonts while producing FastQC plots."
CRITERIA = {
    "transient_infrastructure": "Explicit temporary storage, network, or executor failure",
    "input_fix": "Explicit missing, corrupt, or invalid workflow input",
    "insufficient_evidence": "Only generic symptoms, or the evidence does not establish one of the other classes",
}
LOG_MARKERS = {
    "read-only file system": "A process reported a read-only job filesystem.",
    "dead connection, failed to find a fallback": "The network block device reported a dead connection.",
    "connection reset by peer": "A process reported a network connection reset.",
    "temporary failure in name resolution": "A process reported a temporary DNS failure.",
    "checksum did not match": "A pinned input failed its checksum verification.",
    "no such file or directory": "A process reported a missing file. The excerpt does not identify its purpose.",
}


def log_evidence(path, symptom, markers=LOG_MARKERS):
    with path.open("rb") as log:
        size = log.seek(0, 2)
        log.seek(max(0, size - 65536))
        tail = log.read(65536).decode(errors="replace").lower()
    return [symptom, *(description for marker, description in markers.items() if marker in tail)]


def request_decisions(url, state, questions):
    payload = {"model": MODEL, "state": state, "questions": questions}
    request = Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=8) as response:
        data = json.loads(response.read(65536))
    request_id = data.get("id")
    if (data["model"] != MODEL or not isinstance(request_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", request_id)):
        raise ValueError("Invalid Jev decision envelope")
    return data


def diagnose(url, evidence):
    data = request_decisions(url, " ".join(evidence), {"failure_class": {
        "type": "choice",
        "instructions": "Which category fits the observed workflow failure? Use the evidence provided.",
        "criteria": CRITERIA,
    }})
    answer = data["answers"]["failure_class"]
    choice, confidence = answer["choice"], answer["confidence"]
    if (answer["type"] != "choice" or choice not in CRITERIA
            or type(confidence) not in (int, float) or not math.isfinite(confidence) or not 0 <= confidence <= 1):
        raise ValueError("Invalid Jev decision")
    return {"model": MODEL, "choice": choice, "confidence": confidence, "request_id": data["id"]}
