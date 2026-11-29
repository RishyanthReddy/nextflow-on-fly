"""Stage and verify the public airway workflow inputs."""

import argparse
import csv
import hashlib
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
REFERENCE_URL = "https://ftp.ebi.ac.uk/pub/databases/gencode/Gencode_human/release_27/gencode.v27.transcripts.fa.gz"
REFERENCE_SHA256 = "bc24fc2527e8e5f9b83de12ce4f8c2fc0cba32775afaa838d384643fcc7ac365"


def verify(path, algorithm, expected, size=None):
    if not path.is_file() or (size is not None and path.stat().st_size != size):
        return False
    with path.open("rb") as source:
        return hashlib.file_digest(source, algorithm).hexdigest() == expected


def stage(folder, url, algorithm, digest, size=None, download=False):
    name = Path(urlsplit(url).path).name
    target = folder / name
    if verify(target, algorithm, digest, size):
        return target
    if not download:
        raise ValueError(f"Missing or invalid input: {target}")
    partial = folder / f"{name}.part"
    if not verify(partial, algorithm, digest, size):
        subprocess.run(
            ["curl", "--fail", "--silent", "--show-error", "--location",
             "--retry", "2", "--max-time", "7200", "--continue-at", "-",
             "--output", str(partial), url],
            check=True,
        )
        if not verify(partial, algorithm, digest, size):
            raise ValueError(f"Checksum or size mismatch: {partial}")
    partial.replace(target)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--pilot", action="store_true")
    parser.add_argument("--download", action="store_true")
    args = parser.parse_args()
    folder = args.directory.resolve()
    folder.mkdir(parents=True, exist_ok=True)
    with (ROOT / "manifest.tsv").open(newline="") as manifest:
        rows = list(csv.DictReader(manifest, delimiter="\t"))
    if args.pilot:
        rows = [row for row in rows if row["cell_line"] == "N61311"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        files = list(pool.map(
            lambda row: stage(folder, row["url"], "md5", row["md5"], int(row["bytes"]), args.download),
            rows,
        ))
    stage(folder, REFERENCE_URL, "sha256", REFERENCE_SHA256, download=args.download)

    samples = {}
    for row, path in zip(rows, files):
        sample = samples.setdefault(row["sample"], {
            field: row[field] for field in ("sample", "cell_line", "condition")
        })
        sample[f"read{row['mate']}"] = path
    name = "pilot.csv" if args.pilot else "airway.csv"
    with tempfile.NamedTemporaryFile(mode="w", newline="", dir=folder, delete=False) as sheet:
        partial_sheet = Path(sheet.name)
        try:
            writer = csv.DictWriter(sheet, ["sample", "cell_line", "condition", "read1", "read2"])
            writer.writeheader()
            writer.writerows(samples.values())
            sheet.close()
            partial_sheet.replace(folder / name)
        finally:
            partial_sheet.unlink(missing_ok=True)
    print(f"Verified {len(files)} FASTQs and the GENCODE v27 transcriptome. Manifest: {folder / name}")


if __name__ == "__main__":
    main()
