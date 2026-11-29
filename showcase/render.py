"""Render the two published FKBP51 structures with PyMOL's CPU ray tracer."""

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from time import monotonic

import pymol


STRUCTURES = {
    "1KT0": "f726d7907c1614c49a1c350b4f63fe9c1ddc602f169e68cad30615e021b75185",
    "8FFW": "95f2f23dad67d146ded2077646ab3685a3451a27fbd54d1b21b90e29e42eae1f",
}
SIZE = (960, 540)
FRAMES_PER_STRUCTURE = 36


def configure_scene(cmd, entry, source):
    if hashlib.sha256(source.read_bytes()).hexdigest() != STRUCTURES[entry]:
        raise ValueError(f"Coordinate digest differs for {entry}")
    cmd.delete("all")
    cmd.load(str(source), "assembly")
    protein = "assembly and polymer.protein"
    if cmd.count_atoms(protein) == 0:
        raise ValueError(f"No protein atoms loaded for {entry}")
    cmd.hide("everything", "all")
    cmd.show("cartoon", protein)
    cmd.color("context_blue", protein)
    if entry == "8FFW":
        chains = set(cmd.get_chains(protein))
        if len(chains) < 4 or "D" not in chains or cmd.count_atoms(f"({protein}) and chain D and name CA") < 300:
            raise ValueError("The 8FFW biological assembly is missing the expected FKBP51 chain")
        cmd.color("context_slate", f"({protein}) and chain B")
        cmd.color("context_lilac", f"({protein}) and chain C")
        cmd.color("fkbp_teal", f"({protein}) and chain D")
    else:
        cmd.color("fkbp_teal", protein)
    cmd.orient(protein)
    cmd.zoom(protein, buffer=7, complete=1)
    cmd.turn("x", -10)
    cmd.turn("y", -22)
    return sorted(cmd.get_chains(protein))


def render(args):
    pymol.pymol_argv = ["pymol", "-cq"]
    pymol.finish_launching()
    from pymol import cmd

    cmd.set_color("midnight", [0.045, 0.069, 0.105])
    cmd.set_color("fkbp_teal", [0.29, 0.89, 0.77])
    cmd.set_color("context_blue", [0.32, 0.48, 0.67])
    cmd.set_color("context_slate", [0.36, 0.56, 0.64])
    cmd.set_color("context_lilac", [0.48, 0.48, 0.67])
    cmd.bg_color("midnight")
    cmd.set("ray_opaque_background", 1)
    cmd.set("orthoscopic", 1)
    cmd.set("antialias", 1)
    cmd.set("ray_shadow", 0)
    cmd.set("max_threads", 4)
    width, height = SIZE
    timings = {}
    args.output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="structure-frames-") as directory:
        frames = Path(directory)
        for index, entry in enumerate(STRUCTURES):
            chains = configure_scene(cmd, entry, args.structures / f"{entry}.cif")
            start = monotonic()
            still = args.output / f"{entry.lower()}.png"
            cmd.png(str(still), width=width, height=height, ray=1)
            if still.read_bytes()[:8] != b"\x89PNG\r\n\x1a\n":
                raise ValueError(f"PyMOL did not write a PNG for {entry}")
            timings[entry] = {"chains": chains, "frame_seconds": round(monotonic() - start, 3)}
            if args.benchmark_only:
                continue
            for frame in range(FRAMES_PER_STRUCTURE):
                number = index * FRAMES_PER_STRUCTURE + frame
                cmd.png(str(frames / f"{number:04d}.png"), width=width, height=height, ray=1)
                cmd.turn("y", 1.35)
            timings[entry]["shot_seconds"] = round(monotonic() - start, 3)
        if not args.benchmark_only:
            video = args.output / "structures.mp4"
            labels = (
                "drawtext=text='X-ray | PDB 1KT0':x=28:y=h-th-24:fontsize=24:fontcolor=white:"
                "enable='lt(t,3)',drawtext=text='Cryo-EM | PDB 8FFW':x=28:y=h-th-24:"
                "fontsize=24:fontcolor=white:enable='gte(t,3)'"
            )
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-framerate", "12",
                "-i", str(frames / "%04d.png"), "-vf", labels, "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-crf", "19", "-movflags", "+faststart", str(video),
            ], check=True)
    name = "benchmark.json" if args.benchmark_only else "render.json"
    (args.output / name).write_text(json.dumps(timings, indent=2) + "\n")
    print(json.dumps(timings), flush=True)
    cmd.quit()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("structures", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--benchmark-only", action="store_true")
    render(parser.parse_args())
    sys.exit()
