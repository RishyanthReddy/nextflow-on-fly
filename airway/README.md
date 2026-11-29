# Airway RNA-seq

This workflow asks which genes change after dexamethasone treatment in the public Bioconductor airway dataset. The design includes treated and untreated samples from each of four airway smooth muscle cell lines. Its pinned manifest selects the paired FASTQs whose names end in `_1.fastq.gz` and `_2.fastq.gz`. For runs with an additional unpaired file, the workflow analyzes only the paired reads.

[Bioconductor airway data and sample design](https://bioconductor.org/packages/release/data/experiment/vignettes/airway/inst/doc/airway.html) · [ENA sequencing project](https://www.ebi.ac.uk/ena/browser/view/PRJNA229998)

## Install

Use the existing runtime installer for Nextflow 26.10.4, FastQC 0.12.1 and MultiQC 1.29. With `mamba` or `micromamba` on `PATH`, run `bash bin/install-airway-runtime`. It installs Salmon 1.10.3 separately from DESeq2 1.50.2 and tximport 1.38.2 to accommodate their `libdeflate` requirements on Apple Silicon. Put both environment `bin` directories on `PATH` together with the existing workflow tools. Use Java 21 or later and install fonts for FastQC plots on Linux.

## Stage and run

From the project root, set `project="$PWD"` and choose a persistent directory for the data and each run. Use Python 3.11 or later. `--download` downloads missing inputs and checks the ENA byte counts and MD5 digests. The GENCODE v27 transcriptome is checked by SHA-256.

```sh
project="$PWD"
data="$project/.tools/airway-data"
run="$project/.tools/airway-pilot"
python3 airway/prepare.py "$data" --pilot --download
mkdir -p "$run"
cd "$run"
nextflow -c "$project/airway/nextflow.config" run "$project/airway/main.nf" \
  -with-trace trace.tsv --samplesheet "$data/pilot.csv" \
  --transcripts "$data/gencode.v27.transcripts.fa.gz" --outdir "$run/results"
```

The pilot uses one treated and one untreated sample from the same cell line. It produces FastQC and Salmon results plus MultiQC and a trace. The full run needs 21.7 GB of compressed reads before work files or outputs. To run it, use `prepare.py` without `--pilot`, choose a fresh run directory, pass `airway.csv`, and add `--differential true`. The differential step checks for both conditions in all four cell lines and fits `~ cell_line + condition`. Outputs include the gene-level count matrix, the treated-versus-untreated result table, and a PCA plot. Nextflow can resume from the same run directory after interruption. This transcript-only Salmon workflow may differ quantitatively from the original aligner-based analysis.

[Bioconductor Salmon and differential-expression workflow](https://www.bioconductor.org/help/course-materials/2019/CSAMA/materials/labs/lab-03-rnaseq/rnaseqGene_CSAMA2019.html)

## Web runner

After the full `prepare.py` run verifies all inputs, set `QC_AIRWAY_DATA` to that directory in the service environment. Keep the staged files stable so resumes use the same data. `bin/start-sprite` adds the installed airway environments to the worker's search path. The dashboard adds **Airway RNA-seq** to its workflow selector. An API client launches it with `{"workflow":"airway"}` on `POST /api/jobs` and uses the returned job ID to retrieve the report and differential-expression artifacts. An empty request object still launches yeast read QC.
