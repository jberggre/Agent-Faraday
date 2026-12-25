# Model check

A repeatable score for a local model, or for an update to Faraday: 24 made-up jobs (small pages,
scripts, edits, reading, commands with and without the network, carrying on after an error, several
steps in one request), run through Faraday's own run loop. Each job has an automatic check.

    npm run model-check -- --model gemma4:12b          # 24 jobs, three times each
    npm run model-check -- --model NAME --reps 1
    npm run model-check -- selftest                    # no model: proves the jobs and checks

It needs Ollama and the safe sandbox. `--swap-model NAME` uses the faster llama-swap engine.
Results are in `~/.cache/faraday-model-check/NAME/`: `summary.txt`, one line per run in `runs.jsonl`,
and in `raw/` everything the model was sent and said. Delete the folder to start again; otherwise a
second run carries on where the first stopped.

Each job gets an empty data folder, so nothing of yours is read or changed. Only a local model is
used. Helpers, sign-in files and anything outside the job's folder are refused.

## Keeping it honest

Never train a model on these jobs, on the subjects in `HELD_OUT`, or on the job shapes marked "only
here" in `scripts/model-check/jobs.mjs`. When you add a job, run the self test: every check must fail
before the work is done and pass after it.

Compare two models only on scores from the same Faraday version on the same computer. 72 runs can't
tell apart models that are a few jobs apart.
