# Hacksgiving showcase

## Render the published structures on Fly

The showcase uses the first biological assembly of each RCSB entry. Teal shows FKBP51 in 1KT0 and chain D in 8FFW.

```bash
mkdir -p structures
for entry in 1KT0 8FFW; do
  curl -fLsS "https://files.rcsb.org/download/${entry}-assembly1.cif.gz" |
    gzip -dc > "structures/${entry}.cif"
done
```

With PyMOL, Xvfb, xauth, FFmpeg and GNU time installed on the Sprite, run:

```bash
LIBGL_ALWAYS_SOFTWARE=1 /usr/bin/time -v xvfb-run -a /usr/bin/python3 \
  showcase/render.py structures benchmark --benchmark-only
LIBGL_ALWAYS_SOFTWARE=1 /usr/bin/time -v xvfb-run -a /usr/bin/python3 \
  showcase/render.py structures renders
```

The renderer checks both coordinate digests before loading them. The full render writes two PNGs and a six-second H.264 clip.

## Stage the judges' page

```bash
python3 showcase/prepare.py path/to/reviewed-evidence path/to/full-depth-multiqc.html renders demo-site
```

Set `QC_DEMO_DIR` to the absolute path of the reviewed site. On the Sprite, `bin/start-sprite` can also read the path from the state's `demo-directory` file. The app serves the listed demo files at `/demo` and keeps the runner behind its existing sign-in.

## Run the local gesture view on the Mac

Use the same verified coordinate files as the renderer. From the project root:

```bash
gitroot="$PWD"
gesture="$gitroot/.tools/gesture-local"
mkdir -p "$gesture/site/vendor" "$gesture/site/structures"
npm install --prefix "$gesture" --save-exact molstar@5.13.1 @mediapipe/tasks-vision@0.10.32
cp showcase/gesture.{html,js,css} showcase/hand-gestures.mjs "$gesture/site/"
cp structures/{1KT0,8FFW}.cif "$gesture/site/structures/"
cp "$gesture"/node_modules/molstar/build/viewer/molstar.{js,css} "$gesture/site/vendor/"
cp "$gesture"/node_modules/@mediapipe/tasks-vision/vision_bundle.mjs "$gesture/site/vendor/"
cp -R "$gesture"/node_modules/@mediapipe/tasks-vision/wasm "$gesture/site/vendor/"
curl -fLsS 'https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task' \
  -o "$gesture/site/vendor/hand_landmarker.task"
(
  cd "$gesture/site/vendor"
  printf '%s  %s\n' fbc2a30080c3c557093b5ddfc334698132eb341044ccee322ccf8bcf3607cde1 hand_landmarker.task |
    shasum -a 256 -c -
)
python3 -m http.server 8766 --bind 127.0.0.1 --directory "$gesture/site"
```

Open [the local gesture view](http://127.0.0.1:8766/gesture.html). Select **Enable hand control** and grant temporary camera access.

- Pinch with one hand and move it to rotate. Release to stop.
- Pinch with both hands. Spread them to zoom in, or bring them closer to zoom out.
- Point at a ribbon with thumb and index finger apart and hold until the teal ring fills. This highlights the current selection level, either a residue or a protein chain.
- Pinch while aiming at the ribbon and hold still until the amber ring fills. This zooms in and reveals nearby atoms. The compact strip below the model shows the focused residue. With the mouse, click for a close-up or Option-click to select.

Select **Turn off camera** after testing. Camera frames stay in the browser. Mouse drag, scroll and click remain available.
