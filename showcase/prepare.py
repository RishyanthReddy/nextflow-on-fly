"""Stage the reviewed public evidence files for the Hacksgiving demo."""

import argparse
import csv
import json
import re
import shutil
from pathlib import Path


SOURCE = Path(__file__).resolve().parent
ANALYSIS_PATH = re.compile(rb'(<code class="mqc_analysis_path">)[^<]*(</code>)')
REPORT_STORAGE = re.compile(rb"(?<![.\w])localStorage(?=\.(?:getItem|setItem|removeItem)\()")
REPORT_COOKIE = b'document.cookie.split("; ").find((row) => row.startsWith("jwt="))'
SESSION_STORAGE = b"""<script>
const demoReportStorage = (() => {
  const values = new Map();
  return {
    getItem: (key) => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, String(value)),
    removeItem: (key) => values.delete(key)
  };
})();
</script>"""
PRIVATE_MARKERS = (
    b"/home/sprite/", b"/Users/", b"file://", b"sprites.app", b"Authorization: Bearer",
    b"SANDBASE_API_KEY", b"BEGIN PRIVATE KEY",
)


def stage(args):
    evidence = args.evidence
    rehearsal = json.loads((evidence / "hacksgiving-autonomous-hy4-verification.json").read_text())
    before_restart = rehearsal["completed_before_restart"]
    cached = rehearsal["trace_status_counts"]["CACHED"]
    completed = rehearsal["trace_status_counts"]["COMPLETED"]
    diagnoses = [event["detail"] for event in rehearsal["history"] if event["kind"] == "failure_classified"]
    literature = rehearsal["literature"]
    if (rehearsal["status"] != "succeeded" or not any(item["choice"] == "input_fix" for item in diagnoses)
            or not any(event["kind"] == "worker_recovered" for event in rehearsal["history"])
            or rehearsal["plan"]["strategy"] != "paired_differential_expression"
            or not before_restart or not set(before_restart) <= set(rehearsal["cached_after_restart"])
            or rehearsal["fastqc_records"] != 16 or rehearsal["review"]["status"] != "complete"
            or literature["status"] != "complete"):
        raise ValueError("Rehearsal evidence does not support the public demo")
    pmid = literature["citation"]["pmid"]
    if not re.fullmatch(r"[0-9]{1,10}", pmid):
        raise ValueError("The literature note is missing a valid PubMed reference")
    finding = literature["finding"]
    if finding["check"] == "overrepresented_sequences" and pmid == "30254741":
        explanation = (
            "The quality check flagged a read sequence that appeared more often than expected. "
            "OpenResearch found a paper that explains how to investigate where those reads might have come from."
        )
    else:
        explanation = literature["explanation"]
    reused = f"{cached} finished step{'s' if cached != 1 else ''}"
    with (evidence / "hacksgiving-airway-fly-autonomy-attempt-3.tsv").open() as source:
        if sum(row["status"] == "CACHED" for row in csv.DictReader(source, delimiter="\t")) != 18:
            raise ValueError("Earlier run does not support the 18-task caption")
    with (evidence / "hacksgiving-airway-fly-differential-expression.tsv").open() as source:
        row = next(row for row in csv.DictReader(source, delimiter="\t") if "ENSG00000096060.14" in row.values())
        if round(2 ** float(row["log2FoldChange"]), 1) != 16.4:
            raise ValueError("Full-depth report does not support the FKBP5 caption")
    report = ANALYSIS_PATH.sub(rb"\g<1>Fly run output\g<2>", args.report.read_bytes())
    if b"MultiQC" not in report or any(marker in report for marker in PRIVATE_MARKERS):
        raise ValueError("The MultiQC report needs review before it can be published")
    if re.search(rb"\b(?:sk-[A-Za-z0-9_\-]{24,}|gh[pousr]_[A-Za-z0-9]{25,})\b", report):
        raise ValueError("The report contains a credential-like value")
    # The report runs in an opaque origin. Keep temporary plot settings in memory.
    marker = b"</head>"
    if report.count(REPORT_COOKIE) != 1 or marker not in report:
        raise ValueError("Unexpected MultiQC template")
    report = REPORT_STORAGE.sub(b"demoReportStorage", report.replace(REPORT_COOKIE, b"undefined"))
    # Insert in the head before the report's first script.
    report = re.sub(rb"(<head\b[^>]*>)", lambda match: match[0] + b"\n" + SESSION_STORAGE, report, count=1)
    replay = {
        "milestones": [
            {"label": "I asked a question",
             "detail": "What changes when human airway cells are treated with dexamethasone? HY4 chose an analysis that compares treated and untreated samples from the same cell lines."},
            {"label": "Jev spotted the missing files",
             "detail": "I left out the required files on purpose. Jev identified the problem. I put the files back and asked the app to continue."},
            {"label": "I restarted the program",
             "detail": "After the analysis had finished some work, I stopped and restarted the program running it on Fly."},
            {"label": "The analysis picked up again",
             "detail": f"Fly picked up the same run. Nextflow kept {reused} and completed the other {completed}."},
            {"label": "The results were ready",
             "detail": "I got a read-quality report, gene counts, a comparison of the two groups, and a chart that shows how the samples group. HY4 reviewed the quality report."},
            {"label": "A paper suggested what to check",
             "detail": explanation,
             "citation": {"pmid": pmid, "title": literature["citation"]["title"]}},
        ],
    }
    args.output.mkdir(parents=True, exist_ok=True)
    for name in ("index.html", "styles.css", "replay.js"):
        shutil.copyfile(SOURCE / name, args.output / name)
    for name in ("1kt0.png", "8ffw.png", "structures.mp4"):
        shutil.copyfile(args.renders / name, args.output / name)
    shutil.copyfile(evidence / "hacksgiving-airway-fly-pca.png", args.output / "pca.png")
    (args.output / "multiqc.html").write_bytes(report)
    (args.output / "replay.json").write_text(json.dumps(replay, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("renders", type=Path)
    parser.add_argument("output", type=Path)
    stage(parser.parse_args())
