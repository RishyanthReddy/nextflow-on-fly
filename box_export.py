"""Save a completed public-data report and summary through the Fly Box gateway."""

import hashlib
import json
import re
import uuid
from urllib.error import HTTPError
from urllib.request import Request, urlopen


MAX_REPORT_BYTES = 49 * 1024 * 1024
ANALYSIS_PATH = re.compile(rb'(<code class="mqc_analysis_path">)[^<]*(</code>)')


def _json_request(url, fields=None, content_type=None):
    headers = {"Content-Type": content_type} if content_type else {}
    with urlopen(Request(url, data=fields, headers=headers), timeout=25) as response:
        return json.loads(response.read(65536))


def _upload(base, upload_path, folder, name, media_type, content):
    boundary = f"nextflow-{uuid.uuid4().hex}"
    attributes = json.dumps({"name": name, "parent": {"id": folder}})
    prefix = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"attributes\"\r\n"
        f"Content-Type: application/json\r\n\r\n{attributes}\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
        f"Content-Type: {media_type}\r\n\r\n"
    )
    body = prefix.encode() + content + f"\r\n--{boundary}--\r\n".encode()
    try:
        entry = _json_request(base + upload_path, body, f"multipart/form-data; boundary={boundary}")["entries"][0]
        file_id = entry["id"]
    except HTTPError as error:
        with error:
            if error.code != 409:
                raise
            conflict = json.loads(error.read(65536))
        if conflict.get("code") != "item_name_in_use":
            raise ValueError("Box returned an unexpected upload conflict")
        entry = conflict["context_info"]["conflicts"]
        if isinstance(entry, list) and len(entry) == 1:
            entry = entry[0]
        file_id = entry["id"]
    if not isinstance(file_id, str) or not re.fullmatch(r"[0-9]+", file_id):
        raise ValueError("Invalid Box file ID")
    item = _json_request(f"{base}/2.0/files/{file_id}?fields=id,name,sha1,parent")
    if (item.get("name") != name or item.get("parent", {}).get("id") != folder
            or item.get("sha1", "").lower() != hashlib.sha1(content).hexdigest()):
        raise ValueError("Box file does not match this export")
    return f"https://app.box.com/file/{file_id}"


def _read_export(path):
    with path.open("rb") as source:
        content = source.read(MAX_REPORT_BYTES + 1)
    if not 0 < len(content) <= MAX_REPORT_BYTES:
        raise ValueError("File size is outside the Box direct upload limit")
    return content


def export_report(base, folder, job, report, artifacts=()):
    if not re.fullmatch(r"[0-9a-f]{32}", job["id"]) or job["status"] != "succeeded":
        raise ValueError("Box export requires a completed run")
    content = _read_export(report)
    content = ANALYSIS_PATH.sub(rb"\g<1>Nextflow run output\g<2>", content)
    summary = {field: job[field] for field in ("id", "workflow", "status", "attempt", "created_at", "updated_at", "facts")}
    if (literature := job.get("literature")) and literature.get("status") == "complete":
        summary["literature"] = {key: literature[key] for key in ("finding", "explanation", "citation")}
    if (review := job.get("review")) and review.get("findings"):
        summary["review"] = {"model": review["model"], "findings": review["findings"]}
    summary_payload = (json.dumps(summary, indent=2, sort_keys=True) + "\n").encode()
    files = [
        ("report", "multiqc.html", "text/html", content),
        ("summary", "summary.json", "application/json", summary_payload),
    ]
    files.extend((key, path.name, media_type, _read_export(path)) for key, path, media_type in artifacts)
    prefix = f"nextflow-{job['id']}"
    base = base.rstrip("/")
    return {
        key: _upload(base, "/upload/files/content", folder, f"{prefix}-{name}", media_type, body)
        for key, name, media_type, body in files
    }
