[简体中文](architecture.zh-CN.md) · [Project home](../README.md)

# Architecture and workflows

Paper Workbench is an **agent harness for long-running research tasks**. Given a question and a collection, it defines which material each model can see, which tools it can call, what each stage must produce, and when execution stops. Interactive Q&A and background research share the same versioned source material.

## Runtime architecture

Paper Workbench runs three processes on one machine. Next.js serves the desktop workspace. FastAPI imports papers, handles synchronous Q&A, and accepts research jobs. A separate worker runs long tasks. The API and worker share SQLite and a PDF directory. The browser retrieves progress and cited pages through the API.

```mermaid
flowchart LR
    UI["Next.js workspace<br/>Library, reports, PDF.js"]
    API["FastAPI<br/>Import, search, job endpoints"]
    DB[("SQLite / FTS5<br/>Metadata, page text, runs and cards")]
    PDF[("Local PDF files")]
    WK["Background worker<br/>Python Harness"]
    Z["Local Zotero"]
    LLM["Chat Completions<br/>Local or remote models"]
    V["Optional BGE / Qdrant"]
    ARX["Optional arXiv"]
    UI <-->|"HTTP"| API
    API -->|"Collections and attachments"| Z
    API --> DB
    API --> PDF
    WK <-->|"Claim jobs and save checkpoints"| DB
    WK --> PDF
    API -->|"Answer generation"| LLM
    WK -->|"Reading, synthesis and debate"| LLM
    API -->|"Hybrid retrieval"| V
    WK -->|"Hybrid retrieval"| V
    WK -->|"Public literature lookup"| ARX
```

## Ingestion and RAG

Imports combine metadata from the PDF, BibTeX, or Zotero. Bibliographic records and PDF versions are stored separately. Ingestion uses pdfplumber to extract page text and indexes it in FTS5. Citations retain the version, page, and excerpt. Earlier citations still point to their original version after a new version is imported.

```mermaid
flowchart TD
    Q["Question and paper scope"] --> S["Resolve project and PDF versions"]
    S --> K["FTS5 / BM25 keyword search"]
    S -.-> V["Optional BGE vector search"]
    K --> X["Candidate pages"]
    V --> R["RRF fusion"]
    K -.-> R
    R --> X
    X --> P["Locate excerpts on source pages"]
    P --> E["Evidence-only result"]
    P --> M["Optional model generation and citation ID checks"]
    E --> C["Citations retain version and page"]
    M --> C
    C --> U["PDF.js reader"]
```

Search uses the latest imported version of each paper by default. Explicit selections can include earlier versions. Hybrid retrieval fuses keyword and vector rankings with RRF. The Q&A endpoint locates text on the corresponding page before assigning citation IDs. If model generation is unavailable or fails, the interface retains the excerpts already retrieved.

[Ingestion](../backend/paper_workbench/ingest.py) · [RAG retrieval](../backend/paper_workbench/rag_retrieval.py) · [Q&A endpoint](../backend/paper_workbench/rag_routes.py) · [PDF reader](../frontend/app/workspace/pdf-reader.tsx)

## Harness and long-running tasks

The Harness is the Python execution layer inside the worker. A job pins its PDF versions and model configuration at submission. Workers claim jobs through SQLite leases, renew them periodically, and save results, events, and usage as work progresses. The UI reads job state through the API. Workers recover interrupted jobs from saved work units. Deep research and hypothesis debate also support manual pause and resume.

```mermaid
flowchart TD
    A["Submit a job and pin inputs"] --> B["SQLite queue"]
    B --> C["Worker claims and renews a lease"]
    C --> R["Research tasks<br/>Paper evidence and synthesis"]
    C --> D["Deep research<br/>Paper cards and report sections"]
    C --> H["Hypothesis debate<br/>Proposals, evidence and discussion"]
    R --> V["Verify PDF version, page and citation"]
    D --> G["Review, experiment inventory and paper cards"]
    H --> V
    V --> F["Report or hypothesis cards"]
    R -.-> P["Checkpoints and execution events"]
    D -.-> P
    H -.-> P
    P -.-> C
```

- **Research tasks** use search and page-reading tools to collect evidence per paper. The selected skill shapes a discussion, survey, audit, or experimental plan. Citation validation precedes report review.
- **Deep research** saves sourced observations of methods, experimental setups, and results in paper cards. Compatible cards can be reused. The worker writes the synthesis in sections, with citation evidence. Users review classification suggestions before applying them to the method tree.

[Run store](../backend/paper_workbench/run_store.py) · [Worker](../backend/paper_workbench/worker.py) · [Research workflow](../backend/paper_workbench/harness/research_workflow.py) · [Deep research](../backend/paper_workbench/deep_research.py) · [Evidence verification](../backend/paper_workbench/verification.py)

## From a page read to a field review

Consider a request to compare measurement protocols. The search tool locates relevant pages and the reading tool returns identified excerpts. In close reading, the model calls the tools and submits an observation, which the application checks against the assigned version, pages read, and quoted text. For collaborative research tasks, code collects the evidence per paper before the model sees it. Cross-paper synthesis uses those findings to draft a cited comparison. Citation or output failures can trigger revision within the call budget. Missing evidence stays visible for a researcher to investigate.

Collection-wide deep research uses a paper card as its unit of work. It scans extractable page text, selects method and experiment passages for model analysis, and records pages scanned separately from pages sent to the model. Each completed card is saved independently. The report writer gathers cards and experimental evidence by topic, writes sections with checkpoints, and produces an exportable Markdown review. Classifications have a separate approval step in the method tree.

**Memory has two lifetimes.** During evidence collection, older tool exchanges can be compacted into call and page references when the character budget is exceeded. The agent can read a page again for detail. Deep research reuses compatible versioned paper cards. Model-assisted close reading, specialist extraction, and hypothesis debate receive confirmed project conventions. A follow-up debate can inherit selected hypothesis cards. [Tool loop](../backend/paper_workbench/harness/loop.py) · [Context management](../backend/paper_workbench/harness/context.py) · [Paper cards](../backend/paper_workbench/paper_cards.py) · [Review generation](../backend/paper_workbench/deep_report.py)

## Multi-agent debate

Theory and empirical roles propose candidates independently. The Harness deduplicates candidates and runs targeted literature lookup, critique, author revision, and judgment for each shortlisted card. Each round receives the research question, project conventions, candidate hypothesis, relevant evidence, and summaries of up to two previous rounds. Debate concludes when a round or call budget is reached or the available evidence resolves the material objections. Optional arXiv lookup uses a public topic supplied separately by the user.

```mermaid
flowchart TD
    A["Selected papers, cards and question"] --> T["Theory proposal"]
    A --> E["Empirical proposal"]
    T --> S["Deduplicate and shortlist"]
    E --> S
    S --> L["Find closest work and counterevidence"]
    L --> C["Critique"]
    C --> R["Author revision"]
    R --> J["Judge and rule checks"]
    J --> D{"Actionable evidence query and budget available?"}
    D -->|"Continue"| L
    D -->|"Conclude"| F["Brief, hypothesis cards, sources and distinguishing experiments"]
```

Stage events drive the live progress display. The run retains proposal summaries, lookup records, verifiable objections, and reasons for the decision. That decision reflects the evidence examined by the run.

[Debate workflow](../backend/paper_workbench/hypothesis_workflow.py) · [Task state](../backend/paper_workbench/hypothesis_runs.py) · [Public literature lookup](../backend/paper_workbench/hypothesis_public.py)

## Configuration and source layout

| Layer | Implementation |
| --- | --- |
| Desktop workspace | Next.js, React, TypeScript, and PDF.js. [UI source](../frontend/app/workspace/) |
| HTTP API | FastAPI routes and Pydantic request contracts. [API entry point](../backend/paper_workbench/api.py) |
| Library and job persistence | SQLite stores papers, versions, page text, task events, and cards. The same data directory holds the PDFs. [Migrations](../backend/paper_workbench/migrations/) |
| Models and tools | The OpenAI Python SDK connects to Chat Completions services. Tools scope search and page reads to pinned versions. Optional MCP provides read-only literature tools over stdio. [Harness](../backend/paper_workbench/harness/) · [MCP](../backend/paper_workbench/mcp_server.py) |

Create `backend/.env` from the [example configuration](../backend/.env.example). For a local model, set `WORKBENCH_MODEL` and `WORKBENCH_MODEL_BASE_URL`. For the remote profile, set `WORKBENCH_API_MODEL`, `WORKBENCH_API_MODEL_BASE_URL`, and `WORKBENCH_API_MODEL_API_KEY`. Debate uses `WORKBENCH_API_MODEL_SOL` or `WORKBENCH_API_MODEL_ASTRA`. The endpoint must accept the corresponding IDs `gpt-6.2-sol` and `gpt-6.2-astra` for the profiles you enable.

The default data directory is `.local/data/`. Override it with `WORKBENCH_DATA_DIR`. The API's `GET /health` checks the API process. `GET /ready` checks for a recent worker heartbeat. This release targets a single user on one machine.

From the repository root, install the development extras to run the tests and production build.

```bash
.local/venv/bin/python -m pip install -e './backend[dev,hybrid,mcp]'
.local/venv/bin/python -m pytest backend/tests -q
(cd frontend && npm test && npm run typecheck && npm run build && npm run test:production)
```
