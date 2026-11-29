"""Client for the authenticated Nextflow QC assistant."""

import argparse
import json
import os
import re
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def job_id(value):
    if not re.fullmatch(r"[0-9a-f]{32}", value):
        raise argparse.ArgumentTypeError("Expected the 32-character job ID.")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("start", "list", "status", "report", "resume"):
        sub = commands.add_parser(command)
        if command in ("status", "report", "resume"):
            sub.add_argument("id", type=job_id)
        if command == "report":
            sub.add_argument("output", type=Path)
    args = parser.parse_args()

    base = os.getenv("QC_RUNNER_URL", "").rstrip("/")
    token = os.getenv("QC_APP_TOKEN")
    url = urlsplit(base)
    local_http = url.scheme == "http" and url.hostname in ("127.0.0.1", "::1", "localhost")
    if not url.hostname or url.username or url.query or url.fragment or url.path or not (url.scheme == "https" or local_http):
        parser.error("Set QC_RUNNER_URL to the HTTPS origin or a local loopback HTTP origin.")
    if not token:
        parser.error("Set QC_APP_TOKEN in the environment.")

    route = "/api/jobs"
    if hasattr(args, "id"):
        route += f"/{args.id}"
    if args.command in ("report", "resume"):
        route += f"/{args.command}"
    data = b"{}" if args.command in ("start", "resume") else None
    request = Request(base + route, data=data)
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    if data is not None:
        request.add_header("Content-Type", "application/json")

    opener = build_opener(NoRedirect())
    try:
        if data is not None:
            # Wake an idle Sprite with GET before sending the mutation.
            wake = Request(base + "/api/jobs")
            wake.add_unredirected_header("Authorization", f"Bearer {token}")
            with opener.open(wake, timeout=30):
                pass
        with opener.open(request, timeout=30) as response:
            if args.command == "report":
                if response.headers.get_content_type() != "text/html":
                    parser.exit(1, "Expected a MultiQC HTML report.\n")
                report = response.read()
                with args.output.open("xb") as output:
                    output.write(report)
                print(args.output.resolve())
            else:
                print(json.dumps(json.load(response), indent=2))
    except HTTPError as exc:
        parser.exit(1, f"Runner returned HTTP {exc.code}.\n")
    except (URLError, OSError, ValueError) as exc:
        parser.exit(1, f"Runner request failed: {exc}\n")


if __name__ == "__main__":
    main()
