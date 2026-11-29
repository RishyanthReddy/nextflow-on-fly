---
name: nextflow-runner
description: Launch the pinned yeast RNA-seq Nextflow QC workflow on a configured assistant, look up a job by ID, fetch its MultiQC report, or resume an interrupted job when asked.
---

Use `scripts/runner.py` relative to this skill directory. The user configures `QC_RUNNER_URL` and `QC_APP_TOKEN` in the environment. The URL must use HTTPS or a loopback HTTP address for local testing. Keep the token out of responses, URLs, and checked-in files.

- Start the pinned demo with `python3 scripts/runner.py start`. Record its job ID immediately. If a launch response is lost, run `list` before trying again. A second successful launch creates another job.
- Check a run with `python3 scripts/runner.py status JOB_ID`. If the user asks you to wait, keep checking until the job succeeds, fails, or is interrupted. Report the job ID and next action if it needs attention.
- Retrieve the finished report with `python3 scripts/runner.py report JOB_ID OUTPUT.html`. Use the job's QC facts and review usage when summarizing. Keep token counts distinct from billed cost.
- On an explicit resume request, check `can_resume` in the status and run `python3 scripts/runner.py resume JOB_ID` when true. This retains the job ID and lets Nextflow reuse cached tasks.
