"""Serve only explicitly staged public demo files."""

import re


ASSETS = {
    "/demo": ("index.html", "text/html; charset=utf-8"),
    "/demo/": ("index.html", "text/html; charset=utf-8"),
    "/demo/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/demo/replay.js": ("replay.js", "text/javascript; charset=utf-8"),
    "/demo/replay.json": ("replay.json", "application/json"),
    "/demo/multiqc.html": ("multiqc.html", "text/html; charset=utf-8"),
    "/demo/pca.png": ("pca.png", "image/png"),
    "/demo/1kt0.png": ("1kt0.png", "image/png"),
    "/demo/8ffw.png": ("8ffw.png", "image/png"),
    "/demo/structures.mp4": ("structures.mp4", "video/mp4"),
}
PAGE_CSP = "default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
REPORT_CSP = (
    "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data: blob:; font-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
BYTE_RANGE = re.compile(r"bytes=(\d{0,9})-(\d{0,9})", flags=re.ASCII)


def send_asset(handler, directory, route):
    name, media_type = ASSETS[route]
    try:
        source = directory / name
        if source.is_symlink():
            raise FileNotFoundError(name)
        data = source.read_bytes()
    except FileNotFoundError:
        handler.json(404, {"error": "Demo asset unavailable"})
        return
    headers = {
        "Content_Security_Policy": REPORT_CSP if name == "multiqc.html" else PAGE_CSP,
        "Permissions_Policy": "camera=(), microphone=(), geolocation=()",
        "Referrer_Policy": "no-referrer",
    }
    if media_type != "video/mp4":
        handler.send(200, data, media_type, **headers)
        return
    headers["Accept_Ranges"] = "bytes"
    requested_range = handler.headers.get("Range")
    if not requested_range:
        handler.send(200, data, media_type, **headers)
        return
    bounds = BYTE_RANGE.fullmatch(requested_range)
    size = len(data)
    if bounds and any(bounds.groups()):
        start, end = bounds.groups()
        lower = int(start) if start else max(0, size - int(end))
        upper = min(int(end), size - 1) if start and end else size - 1
        if lower <= upper:
            handler.send(206, data[lower:upper + 1], media_type,
                         Content_Range=f"bytes {lower}-{upper}/{size}", **headers)
            return
    handler.send(416, b"", media_type, Content_Range=f"bytes */{size}", **headers)
