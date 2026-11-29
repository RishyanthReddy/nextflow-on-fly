"""Rank documented Nextflow incidents with the Pinecone Sprite connector."""

import json
from urllib.request import Request, urlopen

from failure_diagnosis import JAVA_FONTS, LOG_MARKERS, MISSING_INPUTS, log_evidence


INCIDENT_MARKERS = {**LOG_MARKERS, "fontconfig head is null": JAVA_FONTS}
STORAGE_RECOVERY_JOB = "23225231562445518a7e5fd54fe515bd"
STORAGE_SYMPTOMS = (
    LOG_MARKERS["read-only file system"],
    LOG_MARKERS["dead connection, failed to find a fallback"],
)
INCIDENTS = (
    {
        "title": "Airway inputs were missing",
        "symptoms": (MISSING_INPUTS,),
        "fix": "The operator restored the pinned inputs, requested resume, and verified the completed report.",
        "href": "/demo",
        "source": "Restart rehearsal",
    },
    {
        "title": "The Fly filesystem turned read-only",
        "symptoms": STORAGE_SYMPTOMS,
        "fix": "The serial Nextflow profile reduced concurrent I/O. The next attempt reused eight tasks and finished.",
        "href": f"/?job={STORAGE_RECOVERY_JOB}",
        "source": "Completed airway recovery",
    },
    {
        "title": "FastQC could not load fonts on Fly",
        "symptoms": (JAVA_FONTS,),
        "fix": "Installing Fontconfig and DejaVu fonts let the bundled Java runtime render the FastQC plots.",
        "href": "/?job=ac574cfe945945d1b26697a51dd788cd",
        "source": "Completed yeast QC run",
    },
)


def incident_evidence(job, log):
    if job["error"] in ("The airway inputs have not been staged.", "Some staged airway files are missing."):
        return (MISSING_INPUTS,)
    if not log.is_file():
        return ()
    # The log reader returns only fixed descriptions of recognized markers.
    return tuple(log_evidence(log, "", INCIDENT_MARKERS)[1:])


def find_incident(url, evidence):
    compatible = {index for index, incident in enumerate(INCIDENTS)
                  if any(cue in evidence for cue in incident["symptoms"])}
    if not compatible:
        return None
    payload = {
        "model": "bge-reranker-v2-m3",
        "query": " ".join(evidence),
        "documents": [{"text": f"{incident['title']}. {' '.join(incident['symptoms'])}"}
                      for incident in INCIDENTS],
        "top_n": len(INCIDENTS),
        "return_documents": False,
    }
    request = Request(url, data=json.dumps(payload).encode(), headers={
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-Pinecone-Api-Version": "2025-10",
    })
    with urlopen(request, timeout=8) as response:
        data = json.loads(response.read(65536))
    if not isinstance(data["data"], list):
        raise ValueError("Invalid Pinecone ranking")
    for ranked in data["data"]:
        index = ranked["index"]
        if type(index) is not int or not 0 <= index < len(INCIDENTS):
            raise ValueError("Invalid Pinecone result index")
        if index in compatible:
            return {key: INCIDENTS[index][key] for key in ("title", "fix", "href", "source")}
    return None
