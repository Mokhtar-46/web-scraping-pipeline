# TP4 DataOps – Mauritania Public Indicators

Mini-pipeline reproducing the TP4 requirements:

1. **Budget execution** (Trésor) – HTML parsing.
2. **Football league results** (TNT Sports) – HTML parsing.
3. **INPC table 2** (ANSADE) – PDF parsing with Camelot.

All outputs are written to the shared directory defined by `OUTPUT_DIR` (default `/out`).

## Project Structure

```
app/
├─ sources/        Collectors (budget, football, inpc)
├─ utils/          HTTP helpers, logging, normalization
└─ main.py         Single entry point orchestrating the 3 collectors
```

Outputs written on each run:

- `budget_execution.csv`
- `football_results.csv`
- `inpc_table2.csv`
- `kpi.json` (status/rows/missing per source)
- `run_report.md` (human-friendly summary)

All files land inside `OUTPUT_DIR` (mounted via Docker compose).

## Requirements

- Docker (24+) and Docker Compose plugin
- Host directory that will receive generated files (e.g. `./shared_out`)

## Configuration

Copy `.env.example` to `.env` and adjust if needed:

```bash
cp .env.example .env
```

Important variables:

- `OUTPUT_DIR`: folder inside the container where outputs are written (keep `/out` to match the compose volume).
- `HTTP_TIMEOUT_SECONDS`: HTTP timeout for all collectors.
- `BUDGET_URL`: web page for the Trésor dashboard (only used for fallback parsing).
- `BUDGET_API_URL`: JSON endpoint powering the dashboard (`https://services.tresor.mr/secure/public/budget/level1/` by default). Leave it as is unless the API path changes.
- `USER_AGENT`: identifier used for web requests (customize if needed).

## Running with Docker Compose

1. Create the shared output folder on the host:

   ```bash
   mkdir -p shared_out
   ```

2. Build and run the pipeline:

   ```bash
   docker compose up --build
   ```

   Logs from all collectors appear in the console. Each source executes independently; failures are captured in `kpi.json` without stopping the others.

3. Inspect outputs on the host:

   ```
   shared_out/
   ├─ budget_execution.csv
   ├─ football_results.csv
   ├─ inpc_table2.csv
   ├─ kpi.json
   └─ run_report.md
   ```

## Idempotence Strategy

Every run overwrites the target files in `OUTPUT_DIR`. Since each collector writes a full snapshot, re-running the pipeline simply refreshes the datasets without accumulating duplicates.

## Troubleshooting

- If Camelot fails to parse the PDF, ensure the container has `ghostscript` (already installed in the Dockerfile). Rebuild if dependencies change.
- Network issues/timeouts are reported in `kpi.json` and `run_report.md`. You can rerun once connectivity is restored.
