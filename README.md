# BioResearch Agent

A local-first, traceable multi-agent workflow for bulk RNA-seq research. The project is designed for native Windows 11 development and uses Python, FastAPI, LangGraph, SQLite, React, and TypeScript.

> **Implementation status (initial engineering delivery):** The repository began empty. This branch establishes the project structure and implements a usable Count Matrix analysis path with deterministic QC, an approval gate, PyDESeq2 execution, output files/plots, optional GO/Reactome and PubMed retrieval, a deterministic review step, Markdown reporting, persistent task/event records, and a React workspace. The FASTQ path currently stops at configuration/workflow-mapping status; it does not yet submit Galaxy jobs. No test result or live external-service execution is claimed unless explicitly recorded in a task's events.

## 1. Product scope

The system accepts a research question and experiment files, then coordinates:

1. Research planning and experiment metadata review.
2. Data quality checks and experimental-design validation.
3. Human approval before statistical analysis.
4. Local differential expression analysis for confirmed gene-level raw counts.
5. GO and Reactome enrichment through external APIs.
6. PubMed search and abstract retrieval through NCBI E-utilities.
7. Deterministic result/citation auditing.
8. A reproducible Markdown report and downloadable result files.

The core rule is: **the LLM may help interpret and coordinate; deterministic software performs data validation and statistical calculations; conclusions remain bounded by the actual data and retrieved sources.**

## 2. Architecture

### Backend

- FastAPI provides the local HTTP API.
- SQLAlchemy and SQLite store projects, datasets, research tasks, agent events, result manifests, evidence records, reports, and pipeline records.
- Files are stored separately from the database under STORAGE_ROOT, with relative paths recorded in SQLite.
- A single background worker claims persistent tasks from SQLite. The database, not an in-memory queue, is the source of truth.
- LangGraph coordinates Supervisor, Planner, Data/QC, Workflow Execution, Biology/Evidence, and Scientific Reviewer stages.
- LangGraph's SQLite checkpointer persists the state by thread_id = task_id.
- The approval node uses an interrupt. The API resumes the same graph thread after a user decision.
- Agent events record start, handoff, approval, tool call/result, completion, and failure summaries. Raw model chain-of-thought is not stored or exposed.

### Specialized agents

| Agent | Responsibility |
|---|---|
| Supervisor | Route the task, enforce workflow gates, and manage completion |
| Research Planner | Build a structured analysis plan from the user's request and known metadata |
| Data & QC | Validate count matrix, sample IDs, data type, group sizes, and design matrix |
| Workflow Execution | Execute the local PyDESeq2 path; inspect optional Galaxy configuration |
| Biology & Evidence | Submit up/down gene sets to enrichment services and retrieve PubMed abstracts |
| Scientific Reviewer | Audit result structure, p-value ranges, QC limitations, and evidence status |

The agents are logical LangGraph nodes, not separately deployed microservices. When LLM credentials are configured, bounded LangChain create_agent ReAct loops are available to the Data/QC, Workflow Execution, and Biology/Evidence specialists. Their domain tools perform real count-matrix validation, PyDESeq2 execution, enrichment API calls, and PubMed retrieval; each tool returns an observation to the agent. The Supervisor, Planner, and Reviewer also receive bounded context-inspection tools while deterministic validation and graph routing remain authoritative. Without LLM configuration, the same deterministic services run through explicit fallback paths and the event log records that no model tool decision occurred. Tool outputs are application observations, not simulated execution records.

### Frontend

React + TypeScript + Vite provides:

- Project dashboard and project creation.
- Dataset upload and selection.
- Research task submission and analysis configuration.
- Human approval/rejection.
- Persistent Agent Execution Trace.
- QC report and workflow status.
- Differential-expression tables and downloads.
- Stored plot previews.
- PubMed evidence records with source links.
- Markdown report download.

The UI reads status and execution events from the API. It does not generate a mock Agent timeline.

## 3. Supported inputs and data rules

### Count Matrix path

Expected count matrix format (default: genes in rows):

| gene_id | Sample_01 | Sample_02 | Sample_03 | Sample_04 |
|---|---:|---:|---:|---:|
| ENSG000001 | 120 | 110 | 250 | 270 |
| ENSG000002 | 35 | 41 | 90 | 102 |

The first column is the gene identifier. Other columns are sample IDs.

Expected sample metadata:

| sample_id | condition | batch |
|---|---|---|
| Sample_01 | Control | Batch_1 |
| Sample_02 | Control | Batch_2 |
| Sample_03 | Treated | Batch_1 |
| Sample_04 | Treated | Batch_2 |

batch is optional. The default condition column is condition; the sample identifier column defaults to sample_id.

The UI lets the user select:
- Data type: raw_counts, TPM, FPKM, Salmon quant.sf, or unknown.
- Matrix orientation: genes by samples or samples by genes.
- Control and treatment labels.
- Optional batch column.
- Minimum biological replicates per group.
- Whether the user can confirm gene-level raw-count provenance.

**The PyDESeq2 route requires gene-level raw counts.** TPM, FPKM, unknown input, Salmon transcript-level quantification, and non-integer values are blocked. Integer-looking values do not prove raw-count provenance; the user must confirm the source/documentation. The application does not silently transform TPM/FPKM or treat quant.sf as gene-level counts.

QC checks include:
- File parsing and non-empty matrix.
- Missing/duplicate identifiers.
- Missing, non-numeric, non-finite, or negative values.
- Matrix/metadata sample-ID equality.
- Explicit control and treatment groups.
- Biological replicate counts.
- Optional batch column presence and design-matrix rank.
- Low-total-count genes; zero-library samples are blocking errors for the current PyDESeq2 path.

Samples are never automatically removed. Two or three samples per group trigger a limited-power warning; fewer than the configured minimum blocks the current workflow. A rank-deficient batch/condition design is blocked.

### FASTQ path — local preflight implemented; remote execution remains incomplete

FASTQ tasks require both one or more FASTQ/FASTQ.GZ datasets and a sample metadata CSV/TSV containing `sample_id` and `condition`. The local preflight streams each file and checks FASTQ record structure, sequence/quality length consistency, valid sequence and quality characters, non-empty files, common R1/R2 filename patterns, lane pairing, R1/R2 read counts, and the ordered primary read-ID sequence. Each file is scanned once and a SHA-256 digest of normalized primary read IDs is compared between mates; raw read IDs are not retained. It checks that filename-derived sample IDs match the metadata exactly and that each condition has at least two samples.

Common paired-end naming patterns include `SampleA_R1_001.fastq.gz` / `SampleA_R2_001.fastq.gz`, `SampleA_1.fastq` / `SampleA_2.fastq`, and Illumina lane names such as `SampleA_S1_L001_R1_001.fastq.gz`. Multiple lanes for the same sample are aggregated into the local sample manifest. An unmarked FASTQ filename is treated as a single-end sample whose sample ID is the filename stem. The derived sample ID must exactly match the metadata `sample_id`.

A successful local preflight writes `fastq_qc_report.json` and `fastq_samplesheet.csv`, then pauses for human approval. After approval, the task ends with `config_required` or `workflow_mapping_required`, depending on Galaxy configuration. This is deliberate: **no raw FASTQ file is uploaded and no remote job is invoked by the current task graph**.

The branch includes a BioBlend/Galaxy adapter for connection checks, workflow listing/inspection, history creation, upload, invocation, status, cancellation, and history cleanup. The adapter's upload function requires an explicit `user_authorized=True` argument, but the dedicated consent UI/API and the input/output mapping from an inspected Galaxy workflow into an actual invocation are not yet connected to the task graph. Therefore this is not yet an end-to-end Galaxy RNA-seq run.

No public Galaxy instance is assumed to contain a specific RNA-seq workflow. The user must configure their own Galaxy URL/API key, select a workflow, and provide a verified mapping for its input and output steps before remote execution can be safely enabled.
## 4. Differential expression

The local analysis uses PyDESeq2, not the R/Bioconductor DESeq2 executable.

- Input: confirmed gene-level raw counts, with samples as rows and genes as columns after orientation normalization.
- Default model: ~condition.
- Optional model: ~batch + condition.
- Contrast: treatment relative to control.
- Default candidate threshold: adjusted p-value < 0.05 and absolute log2 fold change >= 1.
- Multiple-testing adjustment and the statistical fit are performed by PyDESeq2.
- The exact PyDESeq2 package version, contrast, design formula, thresholds, and sample/gene counts are recorded in analysis_metadata.json.

Positive log2 fold changes mean higher expression in the treatment group relative to the control group. Normalized counts are exported for descriptive plotting; the statistical model receives the raw-count input.

Files written to the task's differential_expression folder:
- deseq2_results.csv
- significant_genes.csv
- upregulated_genes.csv
- downregulated_genes.csv
- normalized_counts.csv
- filtered_raw_counts.csv
- tested_genes.csv
- analysis_metadata.json
- PNG plots: library size, expression distribution, PCA, sample correlation, sample distance, volcano, and differential-gene heatmap (when enough data exist).

## 5. Functional enrichment and literature retrieval

### g:Profiler

Upregulated and downregulated gene sets are submitted separately for GO Biological Process, Molecular Function, and Cellular Component. The tested genes after the count filter are supplied as the custom background. The response is stored with source, term identifier/name, p-value, term size, query size, and overlap details.

### Reactome

The adapter submits up/down gene lists to the Reactome Analysis Service. The current adapter only submits hsapiens; mouse input is not silently projected to human pathways. Reactome uses its service-side analysis background in this implementation; it is not represented as using the same custom universe as g:Profiler.

### PubMed

NCBI E-utilities is used for PubMed search and abstract retrieval. Records retain PMID, DOI when supplied, title, authors, year, abstract, PubMed URL, and retrieval time. Results are marked unassessed.

The current retrieval layer is a lightweight keyword/abstract retrieval implementation, not a vector database or a fully developed semantic RAG index. It does not claim to have read full text. A paper mentioning a gene/pathway is not automatically considered supporting evidence; organism, model, treatment, and experimental context still require scientific assessment.

### External data handling

- The raw count matrix is not sent to the LLM.
- The optional LLM receives task metadata and summarized findings, not the full expression matrix.
- Enrichment services receive selected gene identifiers and the tested-gene background.
- PubMed receives search terms derived from the research question, candidate genes, and pathways.
- Galaxy transfer is not invoked by the current task graph.
- Disable external services in .env when offline operation or stricter data handling is required.

The app is local-first but does not include multi-user authentication or project-level authorization. Keep it bound to 127.0.0.1; do not expose the API to an untrusted network without adding authentication and access control.

## 6. Repository layout

~~~text
.
├── backend/
│   ├── bioresearch/
│   │   ├── agents/              # Shared state, ReAct wrapper, LangGraph workflow
│   │   ├── services/            # QC, FASTQ preflight, PyDESeq2, plots, enrichment, PubMed, Galaxy, reports
│   │   ├── api.py               # FastAPI routes and application lifespan
│   │   ├── config.py            # Environment configuration
│   │   ├── db.py                # SQLAlchemy engine and SQLite initialization
│   │   ├── main.py              # ASGI entry point
│   │   ├── models.py            # SQLAlchemy entities
│   │   └── schemas.py           # Pydantic request/response schemas
│   └── tests/                   # QC, storage, and report tests
├── web/
│   ├── src/                     # React/TypeScript workspace
│   ├── index.html
│   ├── package.json
│   └── vite.config.ts
├── .env.example
├── .gitignore
├── pyproject.toml
└── README.md
~~~

Runtime storage is created separately:

~~~text
storage/
├── app.db
├── checkpoints.sqlite3
└── projects/
    └── {project_id}/
        ├── datasets/
        └── tasks/
            └── {task_id}/
                ├── differential_expression/
                ├── fastq_preflight/
                ├── enrichment/
                ├── literature/
                └── reports/
~~~

Database paths and file paths are not embedded in business logic. Dataset/result file references are stored relative to STORAGE_ROOT.

## 7. Environment requirements

- Python 3.12 or newer. The current development environment detected Python 3.13.5.
- Node.js LTS. The current development environment detected Node.js 22.16.0 and npm 10.9.2.
- Native Windows 11 is the target runtime.
- SQLite is included with supported Python distributions.
- No Docker Desktop, WSL2, Linux VM, Conda, Redis, RabbitMQ, or cloud-hosted backend is required.

pyproject.toml declares compatible version ranges. It is not an exact, resolver-generated lockfile; resolve/install dependencies in the target environment and retain the resulting package lock/constraints when preparing a reproducible deployment.

## 8. Configuration

Copy .env.example to .env and fill only the services you intend to use.

Important settings:

| Variable | Purpose |
|---|---|
| DATABASE_URL | SQLAlchemy database URL; SQLite by default |
| STORAGE_ROOT | Root folder for uploaded datasets and task outputs |
| CHECKPOINT_DB | LangGraph SQLite checkpoint file |
| MAX_UPLOAD_SIZE_MB | Per-file upload limit |
| LLM_BASE_URL | Optional OpenAI-compatible endpoint |
| LLM_API_KEY | Optional model credential; never stored in the database |
| LLM_MODEL | Optional model identifier |
| GALAXY_URL | Optional Galaxy server |
| GALAXY_API_KEY | Optional Galaxy API key |
| GALAXY_WORKFLOW_ID | Optional selected Galaxy workflow ID |
| NCBI_EMAIL | Optional NCBI E-utilities contact email |
| NCBI_API_KEY | Optional NCBI API key |
| ENABLE_GPROFILER | Enable/disable g:Profiler calls |
| ENABLE_REACTOME | Enable/disable Reactome calls |
| ENABLE_PUBMED | Enable/disable PubMed retrieval |

The configuration endpoint exposes only whether a service is configured and non-secret metadata. It does not return API keys.

## 9. Run locally

Run commands from the repository root.

### Windows 11 PowerShell

Create and activate a standard Python virtual environment (this is not Conda):

~~~powershell
py -3.12 -m venv .venv
.\\.venv\\Scripts\\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
~~~

Edit .env, then start the backend:

~~~powershell
uvicorn bioresearch.main:app --app-dir backend --host 127.0.0.1 --port 8000
~~~

In a second PowerShell window, enter the frontend directory and start Vite:

~~~powershell
Set-Location .\web
npm install
npm run dev
~~~

Open:
- Frontend: http://127.0.0.1:5173
- API health: http://127.0.0.1:8000/api/health
- OpenAPI docs: http://127.0.0.1:8000/docs

The Vite development server proxies /api to http://127.0.0.1:8000. For a different backend address, configure VITE_API_BASE_URL or update the Vite proxy.

### Native path migration

Set STORAGE_ROOT and CHECKPOINT_DB to paths appropriate for the target Windows machine. SQLite database files and project storage should be copied while the backend is stopped. Dataset/result paths are relative to STORAGE_ROOT; no Linux mount point is assumed.

Changing DATABASE_URL from SQLite to a supported SQLAlchemy database URL is possible, but the project has not yet added a production-grade migration framework. Back up and migrate existing tables explicitly before switching database engines.

## 10. API overview

| Method | Endpoint | Purpose |
|---|---|---|
| GET | /api/health | Health and worker status |
| GET | /api/config | Non-secret service configuration status |
| POST / GET | /api/projects | Create/list projects |
| GET / PUT / DELETE | /api/projects/{id} | Read/update/delete project |
| GET / POST | /api/projects/{id}/datasets | List/upload project datasets |
| GET | /api/datasets/{id} | Dataset metadata |
| POST / GET | /api/tasks | Create/list research tasks |
| GET | /api/tasks/{id} | Task status and structured state |
| POST | /api/tasks/{id}/approve | Resume after human approval or rejection |
| POST | /api/tasks/{id}/cancel | Cancel or request cancellation |
| POST | /api/tasks/{id}/retry | Create a new Count Matrix task from an interrupted/failed task |
| GET | /api/tasks/{id}/events | Structured event history |
| GET | /api/tasks/{id}/events/stream | Server-Sent Events stream |
| GET | /api/tasks/{id}/agents | Latest event/status per Agent |
| GET | /api/tasks/{id}/results | Result file manifest |
| GET | /api/tasks/{id}/results/table | Searchable/paginated CSV preview |
| GET | /api/tasks/{id}/results/{type}/download | Download a result |
| GET | /api/tasks/{id}/evidence | Retrieved evidence records |
| GET | /api/tasks/{id}/report | Markdown report |
| GET | /api/integrations/galaxy/connection | Galaxy connection check |
| GET | /api/integrations/galaxy/workflows | List Galaxy workflows |
| GET | /api/integrations/galaxy/workflows/{id} | Inspect a Galaxy workflow |

The local API currently has no login/authentication layer and is intended for a single trusted local user.

The local backend log is written to `STORAGE_ROOT/logs/bioresearch.log` and rotates at 5 MB (three backups). Tracebacks are redacted before writing; the task database and Agent events retain only the exception type and safe summary.

## 11. Task lifecycle

For Count Matrix tasks:

~~~text
queued
  → planning
  → data_qc
  → blocked                         (if deterministic QC fails)
  → awaiting_approval               (if QC passes)
  → resume_pending
  → differential_expression
  → biology_and_evidence
  → scientific_review
  → completed
~~~

The final task status is succeeded when the deterministic result audit passes, or completed_with_review_issues when it does not.

The worker persists queued tasks in SQLite and claims one task at a time. On backend restart, tasks found in running state are marked interrupted rather than blindly replayed. This is intentional: automatic replay could duplicate external side effects. Tasks paused at the approval checkpoint remain awaiting_approval and can be resumed.

Cancellation is cooperative at workflow-stage boundaries. A running PyDESeq2 computation is not forcibly terminated mid-fit. The task is marked cancelled when the worker reaches the next cancellation check.

## 12. Tests

Tests are stored under backend/tests.

~~~powershell
python -m pytest backend/tests -q
~~~

Current test coverage includes:
- Count Matrix schema/value validation, raw-count provenance, exact-integer checks, zero-library/overflow blocking, sample ID matching, and both matrix orientations.
- Duplicate gene IDs, leading-zero IDs, normalized metadata headers, batch/condition rank checks, and QC scoped to the selected contrast.
- FASTQ record parsing, gzip files, common R1/R2 names, lane grouping, R1/R2 count and first-header matching, and sample metadata matching.
- Storage path traversal and upload filename handling.
- API task creation, FASTQ metadata roles, explicit retry constraints, LangGraph interrupt/resume, and workflow graph compilation.
- Synthetic PyDESeq2 directionality integration test and report evidence caveats.


The repository includes a synthetic PyDESeq2 integration test, API/worker/graph tests, and a Windows CI workflow for Python compilation, backend tests, and the frontend production build. Treat a test as verified only when the corresponding current-commit CI run completes successfully. No live Galaxy, configured external LLM, NCBI, g:Profiler, or Reactome service execution has been performed by this implementation session.

## 13. Known limitations and next engineering steps

1. Extend FASTQ validation with optional reference-resource preflight, more filename conventions, and additional FASTQ naming conventions and reference-resource preflight. The current implementation validates the complete ordered primary read-ID sequence using a streaming digest, without retaining raw read IDs.
2. Implement a separate human authorization screen for FASTQ transfer, persist consent target/time, then connect BioBlend upload, user-specified workflow input mapping, invocation, job polling, cancellation, result download, and remote-history cleanup to LangGraph.
3. Add supported workflow JSON import/version tracking and a strict input/output mapper. Do not infer workflow input IDs from step order.
4. Build a validated Salmon quant.sf import path only after tximport-equivalent compatibility is tested; current code blocks this input.
5. Add stronger citation relevance evaluation with PMID/DOI validation and evidence classification based on source metadata, not mere gene mention.
6. Add optional embedding-based retrieval only if a local or explicitly configured embedding service is available.
7. Add HTML/PDF report export, richer statistical QC (e.g. independent filtering/Cook's outlier summaries), and saved plot parameters.
8. Add Alembic/database schema migrations, authenticated project access, upload malware scanning policy, retention controls, and structured audit logging before multi-user or network deployment.
9. Add end-to-end integration tests using a deterministic synthetic count matrix and a real configured LLM tool-calling test. External service tests must remain clearly separated from mocked adapter tests.

Do not interpret a skipped, disabled, or failed integration as a successful analysis stage.
