# Paper Workbench

[简体中文](README.zh-CN.md) · [Architecture and workflows](docs/architecture.md)

**Paper Workbench is an open-source agent harness for literature research.** Bring a Zotero collection or a set of PDFs into a desktop workspace to read papers, compare methods, write a literature review, and develop hypotheses. The harness coordinates models, tools, and persistent job state. Deep research saves each reading as a reusable paper card, and a finding in a review can lead you back to the edition and page that support it.

## From a collection to a literature review

Suppose you are preparing for a lab meeting. **Three papers report faster inference. Did they time the same part of the computation?** Search the collection for “prefill latency” and open a cited page alongside the answer to inspect the table heading, hardware, and timing protocol. Carry the question and the selected papers into a discussion to compare measurements and identify missing conditions.

For a field-wide review, start a deep research job on the collection. The worker scans each paper, selects passages for a structured reading card, gathers methods and experimental comparisons, and drafts the review section by section. Export the review, approve suggested classifications, and revisit the same branch of the method tree when your next paper arrives.

```mermaid
flowchart LR
    A["Zotero collection / PDFs"] --> B["Project library"]
    B --> C["Full-text Q&A and PDF reader"]
    C --> D["Paper comparison and evidence audit"]
    B --> E["Collection-wide deep research"]
    E --> F["Searchable paper cards"]
    F --> G["Literature review and experiment comparisons"]
    F --> H["Method tree and relationship map"]
    G --> I["Hypotheses and proposed experiments"]
    H --> I
```

## What you can do

| Research task | What you get |
| --- | --- |
| **Organize and read** | Import a Zotero collection or upload PDFs. Track tags and reading status within each project. Bibliographic records retain separate PDF versions so an older report still opens the page it originally cited. |
| **Check a claim or compare papers** | Search a collection or a selection of papers. Inspect source excerpts or ask for a cited model answer. Follow up with a close reading, discussion, evidence audit, or experimental plan. |
| **Build a reusable research library** | Search paper cards for motivations, methods, experiments, and limitations. Compare results in a collection-wide review and keep the classifications you approve in a method map. |
| **Develop a testable hypothesis** | Start from a library, method branch, or review. Theory and empirical roles propose ideas independently, look for related work, and critique and revise the candidates. Each hypothesis card records predictions, available counterevidence, evidence gaps, and distinguishing experiments. |

## How the harness works

**Every job has a scope, a budget, and a record of progress.** Submission pins the paper versions and model configuration. A separate worker claims the job and saves completed units and stage events in SQLite. Long jobs continue after you close the browser tab. Deep research and hypothesis debate also support manual pause and resume.

**Models analyze the material through tools that preserve its provenance.** In close reading, the agent can search passages, inspect a page, and submit structured findings. Collaborative research workflows gather per-paper evidence in code before asking the model to synthesize it. Tools operate on assigned PDF versions, and the application checks page and excerpt references. Older tool exchanges can be compacted into references that the agent can read again. Cross-paper synthesis, citation checks, and conditional revision run in stages, leaving the researcher with both supported findings and open questions.

| Technology | Role |
| --- | --- |
| **Python, FastAPI, Pydantic** | The API validates research requests. The Python harness defines stages, tool access, and stop conditions for each workflow. |
| **OpenAI Python SDK** | Chat Completions-compatible local or remote services handle tool calls and structured generation. |
| **SQLite FTS5, BGE, Qdrant** | SQLite persists project and job state and provides BM25 full-text retrieval. Optional hybrid retrieval combines keyword and semantic rankings using reciprocal rank fusion (RRF). |
| **Next.js, React, PDF.js** | The desktop workspace brings the library, live progress, research outputs, and cited PDF pages together. A separate read-only MCP interface exposes literature tools to other clients. |

Explore the runtime architecture, retrieval pipeline, recoverable jobs, and multi-agent debate through workflow diagrams and links to their implementations. [Architecture guide](docs/architecture.md)

## Run locally

Use Python 3.11+, SQLite with FTS5, and Node.js 22.13 or later.

```bash
git clone https://github.com/TRON513/paper-workbench.git
cd paper-workbench
python3 -m venv .local/venv
.local/venv/bin/python -m pip install -e ./backend
(cd frontend && npm ci)
./scripts/run-local.sh
```

Create a project and import a PDF to use full-text search and the reader. To import from Zotero Desktop 10+, enable communication with local applications in its Advanced preferences and run Zotero on the same machine. [Open the local workspace](http://localhost:3000/)

To enable model analysis, copy `backend/.env.example` to `backend/.env`, enter the service URL, model ID and key, then restart. Remote models receive the question and excerpts used by the task. Hypothesis debate requires an endpoint serving `gpt-6.2-sol` or `gpt-6.2-astra`. [Example configuration](backend/.env.example)

This release targets a single-user desktop and is distributed under the MIT license. [License](LICENSE) · [Attribution and third-party components](NOTICE)
