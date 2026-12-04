[English](architecture.md) · [项目首页](../README.zh-CN.md)

# 技术架构与流程

Paper Workbench 的核心是面向科研长任务的 **Agent Harness**。它接收一个研究问题和一组文献，将模型能访问的材料、能调用的工具、各阶段产物和停止条件落实为代码。同一个项目可以先做交互式全文问答，再用已选文献启动后台研究。二者共享版本化的原文。

## 执行架构

Paper Workbench 在本机运行三个进程。Next.js 提供桌面工作区，FastAPI 负责文献入库、同步问答和提交研究任务，独立 Worker 执行长任务。API 和 Worker 共享 SQLite 与 PDF 文件目录，浏览器通过 API 获取任务进度和引用原页。

```mermaid
flowchart LR
    UI["Next.js 工作区<br/>文献库、报告、PDF.js"]
    API["FastAPI<br/>导入、检索、任务接口"]
    DB[("SQLite / FTS5<br/>书目、页文本、任务与卡片")]
    PDF[("本地 PDF 文件")]
    WK["后台 Worker<br/>Python Harness"]
    Z["本机 Zotero"]
    LLM["Chat Completions<br/>本地或远程模型"]
    V["可选 · BGE / Qdrant"]
    ARX["可选 · arXiv"]
    UI <-->|"HTTP"| API
    API -->|"读取集合与附件"| Z
    API --> DB
    API --> PDF
    WK <-->|"领取任务、写入检查点"| DB
    WK --> PDF
    API -->|"问答生成"| LLM
    WK -->|"研读、综合与研讨"| LLM
    API -->|"混合检索"| V
    WK -->|"混合检索"| V
    WK -->|"公开文献补查"| ARX
```

## 文献入库与 RAG

导入流程合并 PDF、BibTeX 或 Zotero 元数据。书目实体与 PDF 版本分别存储。入库使用 pdfplumber 提取页文本并写入 FTS5，引用保存版本、页码和摘录。升级 PDF 后，旧引用仍指向当时的版本。

```mermaid
flowchart TD
    Q["问题与论文范围"] --> S["确定项目和 PDF 版本"]
    S --> K["FTS5 / BM25 关键词检索"]
    S -.-> V["可选 · BGE 向量召回"]
    K --> X["候选页"]
    V --> R["RRF 融合"]
    K -.-> R
    R --> X
    X --> P["从对应页定位原文摘录"]
    P --> E["仅查原文"]
    P --> M["可选 · 模型生成与引用编号校验"]
    E --> C["引用指向 PDF 版本和页码"]
    M --> C
    C --> U["PDF.js 站内阅读器"]
```

默认检索项目中每篇论文的最新导入版本。选择历史版本后，检索限定在选中范围。混合检索用 RRF 合并两路排名。问答端重新定位页面摘录，再给摘录分配引用编号。模型生成失败或没有可用模型时，界面保留已有原文证据。

[文献入库](../backend/paper_workbench/ingest.py) · [RAG 检索](../backend/paper_workbench/rag_retrieval.py) · [问答接口](../backend/paper_workbench/rag_routes.py) · [阅读器](../frontend/app/workspace/pdf-reader.tsx)

## Harness 与长任务

Harness 是 Worker 内的 Python 执行层。任务提交时锁定论文版本及模型配置。Worker 通过 SQLite 租约领取任务，定期续约，按阶段保存产物、事件及用量。页面读取任务状态。Worker 中断后可从已保存的工作单元恢复，深度研究与假设研讨也支持手动暂停和续跑。

```mermaid
flowchart TD
    A["提交任务并固定输入"] --> B["SQLite 队列"]
    B --> C["Worker 领取并续约"]
    C --> R["科研任务<br/>逐篇取证、跨论文综合"]
    C --> D["深度研究<br/>逐篇建卡、分节撰写"]
    C --> H["研究假设<br/>提案、补证与研讨"]
    R --> V["验证 PDF 版本、页码和引用"]
    D --> G["综述、实验清单与论文卡"]
    H --> V
    V --> F["报告或假设卡"]
    R -.-> P["阶段检查点与事件"]
    D -.-> P
    H -.-> P
    P -.-> C
```

- **科研任务**。用检索与读页工具逐篇取证，依技能生成讨论、综述、证据审计或实验方案。综合结果经引文验证后进入报告审阅。
- **深度研究**。逐篇抽取方法、实验设置与结果，保存带出处的卡片。在来源和模型配置匹配时复用已有卡片，分节生成综述。方法图谱结合分类依据，由用户确认应用。

[任务存储](../backend/paper_workbench/run_store.py) · [后台执行](../backend/paper_workbench/worker.py) · [科研工作流](../backend/paper_workbench/harness/research_workflow.py) · [深度研究](../backend/paper_workbench/deep_research.py) · [证据校验](../backend/paper_workbench/verification.py)

## 从读页到领域综述

假设任务是“比较这些方法的测量条件”。逐篇取证时，检索工具先定位可能相关的页，读页工具返回带标识的摘录。在精读工作流中，模型调用工具、提交观察项，程序核对当前版本、已读页及原文。多论文讨论由程序按论文收集证据后交给模型。跨论文工作流随后读取这些证据，生成带出处的比较。若引用或输出格式不合要求，可以在预算内修订。缺失项保留在报告中，供研究者回查。

整库深度研究以论文卡为工作单元。系统扫描可提取的全文，从方法和实验等章节选取材料供模型归纳，分别记录扫描页与模型处理页。已完成的论文卡独立保存。报告生成器按主题汇集卡片和实验证据、分节撰写并保存进度，供研究者导出 Markdown。方法树另有审核步骤，用户可以决定是否采纳分类建议。

**记忆有两种不同的使用期限。** 逐篇取证时，上下文超出字符预算会将较早的工具交互替换成调用记录和页码，需要细节时重新读页。深度研究可以复用兼容的版本化论文卡。模型精读、专项取证与假设研讨会读取已确认的项目约定。后续研讨可显式继承选中的假设卡。[工具循环](../backend/paper_workbench/harness/loop.py) · [上下文管理](../backend/paper_workbench/harness/context.py) · [论文卡](../backend/paper_workbench/paper_cards.py) · [综述生成](../backend/paper_workbench/deep_report.py)

## 多智能体研讨

理论和实证角色分别提出候选。Harness 去重并选出候选卡，按卡组织补查、反方质询、作者修订与裁决。每轮携带研究问题、项目约定、候选假设、相关证据和最近两轮研讨摘要。达到轮次或调用预算，或关键异议已有足够证据判定时，流程收束。可选的 arXiv 检索使用用户单独填写的公开主题。

```mermaid
flowchart TD
    A["选定文献、论文卡与问题"] --> T["理论提案"]
    A --> E["实证提案"]
    T --> S["去重与筛选"]
    E --> S
    S --> L["定位相近工作与反证"]
    L --> C["反方质询"]
    C --> R["作者修订"]
    R --> J["裁判与规则校验"]
    J --> D{"有可执行的补证查询且预算允许？"}
    D -->|"继续"| L
    D -->|"收束"| F["简报、假设卡、出处与最小区分实验"]
```

阶段事件供工作台显示进度。提案摘要、检索记录、可核对的质询和裁决依据会随任务保存。裁决体现本次研讨所用材料及其支持程度。

[研讨调度](../backend/paper_workbench/hypothesis_workflow.py) · [执行状态](../backend/paper_workbench/hypothesis_runs.py) · [公开检索](../backend/paper_workbench/hypothesis_public.py)

## 配置与代码入口

| 层 | 实现与入口 |
| --- | --- |
| 桌面工作区 | Next.js、React、TypeScript 和 PDF.js。[界面源码](../frontend/app/workspace/) |
| HTTP API | FastAPI 与 Pydantic 请求约束。[API](../backend/paper_workbench/api.py) |
| 文献与任务持久化 | 论文、版本、页文本、任务事件和卡片保存在 SQLite。PDF 保存在同一数据目录。[数据库迁移](../backend/paper_workbench/migrations/) |
| 模型与工具 | OpenAI Python SDK 连接 Chat Completions 服务。工具用版本范围约束检索与读页。可选 MCP 通过 stdio 提供只读文献工具。[Harness](../backend/paper_workbench/harness/) · [MCP](../backend/paper_workbench/mcp_server.py) |

从 [配置示例](../backend/.env.example) 创建 `backend/.env`。本地模型使用 `WORKBENCH_MODEL` 和 `WORKBENCH_MODEL_BASE_URL`。远程模型使用 `WORKBENCH_API_MODEL`、`WORKBENCH_API_MODEL_BASE_URL` 和 `WORKBENCH_API_MODEL_API_KEY`。研讨读取 `WORKBENCH_API_MODEL_SOL` 或 `WORKBENCH_API_MODEL_ASTRA`，启用的档位需要端点支持对应的确切模型 ID，即 `gpt-6.2-sol` 或 `gpt-6.2-astra`。

默认数据目录为 `.local/data/`，可通过 `WORKBENCH_DATA_DIR` 指定。FastAPI 的 `GET /health` 检查 API 进程，`GET /ready` 检查近期 Worker 心跳。首发以本机单用户为运行边界。

在仓库根目录安装开发依赖后，可复跑测试与生产构建。

```bash
.local/venv/bin/python -m pip install -e './backend[dev,hybrid,mcp]'
.local/venv/bin/python -m pytest backend/tests -q
(cd frontend && npm test && npm run typecheck && npm run build && npm run test:production)
```
