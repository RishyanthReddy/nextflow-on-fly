# Nextflow on Fly

I built this so I could start a biology analysis, close my laptop, and go to bed. The agent runs on a Fly Sprite and keeps the plan, progress, and reports together so I can return to the same job later.

[Public demo](https://hacksgiving-nextflow-b6u27.sprites.app/demo#recovery) · [90-second walkthrough on LinkedIn](https://lnkd.in/p/ehTb7TJR)

## How it works

```mermaid
flowchart TD
    Goal["Browser or CLI<br/>Start with a question"] --> Runner

    subgraph Sprite["Fly Sprite"]
        Runner["Runner<br/>Save and check the plan"]
        Check{"Required files present?"}
        Workflow["Nextflow<br/>Run or resume from cache"]
        Report["MultiQC + analysis outputs"]
        Memory["SQLite<br/>Job state and verified fixes"]

        Runner --> Check
        Memory -->|"Prior lesson informs the plan"| Runner
        Check -->|"Yes"| Workflow
        Workflow --> Report
        Report -->|"Save the confirmed outcome"| Memory
    end

    Runner <-->|"Plan and review"| HY4["HY4 Flash via SandBase"]
    Check -->|"Known missing-file case"| Pinecone["Pinecone<br/>Find a similar incident"]
    Pinecone --> Jev["TypeSafe Jev via SandBase<br/>Assess the earlier fix"]
    Jev -->|"If supported, rebuild and check the file"| Check
    Report --> Research["OpenResearch<br/>Find a paper for a QC warning"]
    Report --> Export["Box<br/>Save the run files"]
    Research -->|"Add the cited note"| Export
```

HY4 Flash chooses among the included workflows and reviews QC findings. Nextflow runs the analysis. The runner validates the model's decisions and only rebuilds the known airway sample sheet after Pinecone and Jev support the fix and the staged inputs pass verification. The saved lesson informs a later plan through the runner's SQLite state.

## What I tested

- **Missing-file test.** I left out the sample sheet in an eight-sample airway rehearsal. The agent reused a saved lesson, verified the staged files, rebuilt the sheet, and completed all 19 Nextflow steps on the first attempt. Five files were saved to Box and downloaded successfully for verification.
- **Worker restart.** In a separate rehearsal, I stopped the worker during a run. Fly picked up the same job and Nextflow reused a finished task. The [recorded replay and quality report](https://hacksgiving-nextflow-b6u27.sprites.app/demo#recovery) show what happened.
- **Result and structure.** The [airway workflow](airway/README.md) describes the full-depth analysis. The demo's protein structures come from [published RCSB entries](https://www.rcsb.org/structure/8FFW) rendered on Fly.

## Quick start

Use the small public yeast dataset to check that Nextflow and the report work before configuring model or storage connectors. The two RNA-seq samples come from [GEO GSE110004](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE110004). The download script pins the upstream dataset revision and verifies the four FASTQ checksums.

Use Nextflow 26.10.4, FastQC 0.12.1 and MultiQC 1.29. On Ubuntu, install the system prerequisites and use the pinned installer:

```sh
sudo apt-get update
sudo apt-get install -y ca-certificates curl fontconfig fonts-dejavu-core openjdk-21-jre-headless perl python3-venv unzip
bash bin/install-runtime
export PATH="$PWD/.tools/runtime:$PWD/.tools/runtime/FastQC:$PWD/.tools/runtime/venv/bin:$PATH"
```

The installer verifies the Nextflow and FastQC archives with SHA-256 and installs MultiQC and its dependencies from the hash-locked `requirements.txt`. FastQC uses the system fonts to generate report plots on headless Linux. macOS can use the same installer with Java, Perl and Python on `PATH`.

```sh
bash bin/fetch-demo-data
nextflow run main.nf -with-trace trace.tsv
```

The task succeeds when Nextflow exits zero and `results/multiqc_report.html` and `results/multiqc_data/multiqc_data.json` cover both read pairs. For a matched benchmark, start each system from a fresh directory with inputs and dependencies ready. Check for the four expected file IDs (`SRR6357070_1`, `SRR6357070_2`, `SRR6357072_1`, `SRR6357072_2`) and compare their QC values and warnings.

## Start the local web app

Use Python 3.11+ with SQLite 3.35+ on macOS or Linux. Put the workflow tools on `PATH`, then run:

```sh
export QC_APP_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
python3 app.py
```

Open `http://127.0.0.1:8080` and use any non-empty username and the value of `QC_APP_TOKEN` as the password. The API also accepts `Authorization: Bearer …`. Send an empty JSON object to `POST /api/jobs` to launch the pinned demo. `GET /api/jobs/<id>` returns status and QC facts, and `GET /api/jobs/<id>/report` serves the finished report. `POST /api/jobs/<id>/resume` requeues a failed or interrupted job under the same ID.

With the airway dataset and model endpoint configured, send `{"workflow":"airway","goal":"Compare treated and untreated cells and summarize read quality."}` to let the model choose an airway analysis. The worker validates and saves the selected plan before running Nextflow. An airway request without a goal runs the full paired analysis. The dashboard displays the saved plan, Nextflow task progress and cache reuse, and the outcome of the model's QC review. Airway runs automatically retry transient Fly hold acquisition and resume from Nextflow's cache after a worker restart within the attempt limit.

**Choose from a goal** lets HY4 select between pinned public yeast read QC, airway read QC and mapping, and paired airway differential expression. The authenticated API accepts `{"workflow":"auto","goal":"Compare treated and untreated cells in the public airway dataset."}`. The dashboard shows the saved plan, Nextflow task counts, and a run history that keeps Jev diagnoses and restart events across attempts.

Set `QC_OPENRESEARCH_BIN` to the path of an installed OpenResearch CLI to add a PubMed citation for a supported FastQC flag. The runner submits a fixed literature query, matches the result to the observed flag and retains the report if literature retrieval fails. The Sprite service can read the executable path from the state's `openresearch-bin` file.

Jobs and outputs persist in `.app-state` by default. Set `--state` to choose a different directory. Each job allows up to two manual resumes. Keep the default loopback bind for local use. An exposed deployment needs HTTPS. Setting `QC_MODEL_BASE_URL` enables one model review per completed run and records returned usage. Without it, the dashboard displays the FastQC flags directly.

## Run as a Fly Sprite service

Install the runtime inside the project directory on the Sprite's persistent filesystem. Store the app access token in `.app-state/access-token` with permissions `0600` inside a directory with permissions `0700`, or provide it as `QC_APP_TOKEN` through a secret mechanism. This token authenticates people and the skill to the dashboard. Generate at least 24 characters with a cryptographically secure random generator.

From the project directory, register the web service:

```sh
sprite-env services create nextflow-qc --cmd "$PWD/bin/start-sprite" --http-port 8080
```

The service acquires a five-minute Sprite task hold for each active job, renews it every minute, and releases it when the job ends. A crashed process leaves an expiring hold. Check `sprite-env curl /v1/tasks` during and after a run. Request the dashboard with GET to wake a sleeping Sprite.

Keep Fly's URL authentication enabled for owner-only access. For a phone demo using the app's authentication, the operator can expose the Fly HTTPS URL after setting the app token. Restrict the SandBase Custom Connector to the demo Sprite and the Chat Completions path. Put the connector gateway URL prefix before `/chat/completions` in `.app-state/model-base-url`, or set `QC_MODEL_BASE_URL` in the service environment. Set the cap on the SandBase key in SandBase. The provider credential belongs in the connector and the service needs only the gateway URL.

## Connectors used on Fly

The runner reads the connector URLs from its environment or the files below. Store gateway URLs and deployment values in the Sprite state directory. The Sprite service defaults to `.app-state`. Fly handles credentials for the connectors.

| Service | Role | Environment variable | State file |
| --- | --- | --- | --- |
| SandBase custom API | HY4 Flash planning and report review | `QC_MODEL_BASE_URL` | `model-base-url` |
| SandBase custom API | TypeSafe Jev recovery decisions | `QC_DECISIONS_URL` | `decisions-url` |
| Pinecone | Rank past incidents for a recognized failure | `QC_PINECONE_RERANK_URL` | `pinecone-rerank-url` |
| Box | Export reports and run files | `QC_BOX_GATEWAY_URL`, `QC_BOX_FOLDER_ID` | `box-gateway-url`, `box-folder-id` |

Use the SandBase model base URL ending in `/v1`, the Jev URL ending in `/v1/decisions`, and the Pinecone rerank endpoint. Select **Save to Box** on a completed run to export its artifacts. The [public showcase guide](showcase/README.md) covers the separate read-only demo and gesture viewer. OpenResearch runs as a separate research integration through the installed CLI.

## Use the Codex skill

Open this project in Codex and invoke `$nextflow-runner`. Set `QC_RUNNER_URL` to the runner origin and make the app token available in `QC_APP_TOKEN`. You can also use the skill's CLI directly:

```sh
python3 .agents/skills/nextflow-runner/scripts/runner.py start
python3 .agents/skills/nextflow-runner/scripts/runner.py status JOB_ID
python3 .agents/skills/nextflow-runner/scripts/runner.py report JOB_ID report.html
```

## Run the matched benchmark

Give both systems this prompt:

> Run quality control on the RNA-seq samples in the provided manifest using the Nextflow workflow in this project. Return the MultiQC report and flag any samples that need a closer look, citing the QC checks. Use the workflow as provided.

Record the model and provider, machine size, wall time, manual interventions, report validity, model spend and cloud compute for each trial. Separate documented credits and allowances from estimated usage prices. For the matched comparison, use the same model endpoint on both systems where available and collect model usage under separately labeled credentials or time windows. Test Nextflow resume separately from the fresh runs.

## Review the report with a configurable model

Run `python3 qc_summary.py` to preview the report facts locally. The default model is `tencent/hy4-flash`. For a comparison on the same report, set `QC_MODEL_ID=deepseek/deepseek-v4-flash-0731` or pass `--model`. Neither preview makes a model request.

With an authorized connection, set `QC_MODEL_BASE_URL` to the OpenAI-compatible API base ending in `/v1` and run `python3 qc_summary.py --call`. A Fly connector can inject the credential. For direct SandBase access, set `QC_MODEL_API_KEY` in the environment. The script makes one request, checks findings against FastQC, and prints the provider's usage data.
