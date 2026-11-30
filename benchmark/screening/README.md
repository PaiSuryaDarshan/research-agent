# Screening benchmark

Create a sample from saved screening runs.

```sh
research-agent screening-sample --n 100 --seed 1 --out benchmark/screening/labels_v1.csv
```

Hide the final `_model_decision` column before reading any rows. For each paper, fill the `label` column with `include` if the paper would plausibly be cited in a review of the given topic. Use `exclude` if it would not. When unsure, label `include` and add a note. Leave the other columns as supplied. Keep the CSV local because it contains third-party abstracts.

Once labels are ready, run the evaluation with a loaded LM Studio model.

```sh
research-agent eval-screening benchmark/screening/labels_v1.csv --label v1
```

Use `--model ID` to compare models on the same labels. New samples include full abstracts and the saved screening context for the production prompt. Older CSVs can recover that context if their `source_run` points to the saved discovery folder. Otherwise the evaluator warns and uses the available fields. Both `include` and `unsure` count as positive. Minutes and tokens measure the current evaluation, and cache hits use zero new tokens.

Each evaluation appends metrics and false-exclude IDs to `results.jsonl` and refreshes `RESULTS.md`. False-exclude reasons are printed locally.
