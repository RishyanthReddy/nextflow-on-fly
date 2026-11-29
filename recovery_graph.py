"""Link observed Nextflow incidents, typed Jev judgments, and saved artifacts."""

import logging
import math

from failure_diagnosis import CRITERIA, JAVA_FONTS, MISSING_INPUTS, request_decisions
from incident_search import INCIDENT_MARKERS, STORAGE_RECOVERY_JOB, STORAGE_SYMPTOMS, find_incident, incident_evidence


FAILURE_CLASSES = {**CRITERIA, "runtime_dependency": "An explicit missing or broken software dependency"}
ACTION_CHOICES = {
    "review": "Review the current run's evidence before deciding what to change.",
    "prior_fix": "Check the prerequisites for the documented fix before using it.",
}
SUPPORT_LEVELS = [
    "No concrete evidence supports the documented fix for the current symptom.",
    "Some evidence supports the fix, but the symptoms or prerequisites are uncertain.",
    "The current and prior symptoms agree and the documented fix directly addresses them.",
]


def storage_replay(job):
    # This older run predates the job_events table. Its storage incident and
    # final retry are documented in outputs/hacksgiving-sprite-storage-review.md.
    return job["id"] == STORAGE_RECOVERY_JOB and job["status"] == "succeeded" and job["attempt"] == 5


def recorded_recovery(job):
    milestones = {"failure_classified", "worker_recovered", "hold_recovered", "resume_requested", "inputs_restored"}
    return job["status"] == "succeeded" and (
        storage_replay(job) or any(event["kind"] in milestones for event in job.get("history", ()))
    )


def prior_evidence(job, state):
    if storage_replay(job):
        return STORAGE_SYMPTOMS
    known = {*INCIDENT_MARKERS.values(), MISSING_INPUTS}
    for event in reversed(job.get("history", ())):
        if event["kind"] == "inputs_restored":
            return (MISSING_INPUTS,)
        if event["kind"] != "failure_classified" or event["attempt"] >= job["attempt"]:
            continue
        cues = tuple(cue for cue in event["detail"].get("evidence", ()) if cue in known)
        if cues:
            return cues
        log = state / job["id"] / f"attempt-{event['attempt']}.log"
        if cues := incident_evidence({"error": None}, log):
            return cues
    return ()


def recovery_graph(job, state, pinecone_url, decisions_url):
    replay = recorded_recovery(job)
    log = state / job["id"] / f"attempt-{job['attempt']}.log"
    evidence = prior_evidence(job, state) if replay else incident_evidence(job, log)

    unavailable = []
    incident = None
    if evidence and pinecone_url:
        try:
            incident = find_incident(pinecone_url, evidence)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            logging.warning("Pinecone recovery graph lookup unavailable")
            unavailable.append("pinecone")

    assessment = None
    if evidence and decisions_url:
        try:
            assessment = assess_edges(decisions_url, evidence, incident)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            logging.warning("Jev recovery graph judgments unavailable")
            unavailable.append("jev")

    action = "review"
    if replay:
        action = "completed"
    elif incident and supports_prior_fix(assessment):
        action = "prior_fix"

    prerequisite = None
    if MISSING_INPUTS in evidence:
        prerequisite = "Restore and verify the pinned inputs before resuming."
    if JAVA_FONTS in evidence:
        prerequisite = "Verify the Java font dependencies before retrying FastQC."
    return {
        "mode": "replay" if replay else "current", "storage_replay": storage_replay(job),
        "evidence": list(evidence), "incident": incident, "assessment": assessment,
        "unavailable": unavailable, "action": action, "prerequisite": prerequisite,
    }



def supports_prior_fix(assessment):
    return bool(assessment and assessment.get("same_failure", 0) >= 0.7
                and assessment.get("fix_support", 0) >= 1.5
                and assessment.get("next_step") == "prior_fix")

def assess_edges(url, evidence, incident):
    state = {"observed_symptoms": evidence}
    questions = {"failure_class": {
        "type": "choice",
        "instructions": "Which category best fits the observed workflow symptoms?",
        "criteria": FAILURE_CLASSES,
    }}
    if incident:
        state["earlier_incident"] = {"symptom": incident["title"], "fix": incident["fix"]}
        questions.update({
            "same_failure": {
                "type": "noul",
                "instructions": "Do the current symptoms and the earlier incident indicate the same kind of failure?",
                "criteria": {
                    "true": "A concrete symptom matches the earlier incident.",
                    "false": "Only the general outcome is similar or the symptoms differ.",
                },
            },
            "fix_support": {
                "type": "score",
                "instructions": "How strongly does the evidence support checking the documented fix for this incident?",
                "criteria": SUPPORT_LEVELS,
            },
            "next_step": {
                "type": "choice",
                "instructions": "Which manual next step is best supported? Choose review if the evidence is ambiguous.",
                "criteria": ACTION_CHOICES,
            },
        })
    result = request_decisions(url, state, questions)
    answers = result["answers"]
    failure = answers["failure_class"]
    if failure["type"] != "choice" or failure["choice"] not in FAILURE_CLASSES:
        raise ValueError("Invalid Jev recovery classification")
    annotation = {
        "failure_class": failure["choice"],
        "confidence": rating(failure["confidence"], 1),
        "request_id": result["id"],
    }
    if incident:
        same, support, step = (answers[key] for key in ("same_failure", "fix_support", "next_step"))
        if same["type"] != "noul" or support["type"] != "score" or step["type"] != "choice":
            raise ValueError("Invalid Jev recovery edge types")
        if step["choice"] not in ACTION_CHOICES:
            raise ValueError("Invalid Jev recovery action")
        annotation.update(
            same_failure=rating(same["noul"], 1),
            fix_support=rating(support["score"], len(SUPPORT_LEVELS) - 1),
            support_max=len(SUPPORT_LEVELS) - 1,
            next_step=step["choice"],
        )
    return annotation


def rating(value, maximum):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= maximum:
        raise ValueError("Invalid Jev recovery rating")
    return value
