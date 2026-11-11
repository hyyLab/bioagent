# BioResearch Agent

**基于 ReAct 与 Multi-Agent 协作的生物科研工作流智能体**

用户用自然语言描述研究目的并上传实验数据，系统自动完成：研究规划 → 数据质检 → 实验设计审查 → 差异表达分析（PyDESeq2）→ 功能富集（g:Profiler / Reactome）→ PubMed 文献 RAG → 科学审核 → 可追溯的科研报告。全程可通过 **Agent Execution Trace** 看到 Agent 做了什么、调用了什么工具、工具真实返回了什么。

> 核心设计原则：**LLM 负责理解和决策，专业工具负责实际执行，Agent 根据执行结果决定下一步，统计规则和证据来源负责验证结论。** 系统不伪造任何分析结果：Galaxy 未配置时如实返回 `CONFIG_REQUIRED`；数据不合格时阻断并请用户补充；文献只引用真实 PMID/DOI。

---

## 目录

1. [项目背景与业务场景](#1-项目背景与业务场景)
2. [整体技术架构](#2-整体技术架构)
3. [Multi-Agent 架构与 Supervisor 职责](#3-multi-agent-架构与-supervisor-职责)
4. [ReAct 工作机制（真实实现）](#4-react-工作机制真实实现)
5. [LangGraph 状态管理与 Checkpoint](#5-langgraph-状态管理与-checkpoint)
6. [Human-in-the-loop 人工确认](#6-human-in-the-loop-人工确认)
7. [工具集成总表](#7-工具集成总表)
8. [数据工作流：FASTQ 与 Count Matrix](#8-数据工作流fastq-与-count-matrix)
9. [PyDESeq2 分析方法](#9-pydeseq2-分析方法)
10. [PubMed RAG 与证据审核](#10-pubmed-rag-与证据审核)
11. [API 文档](#11-api-文档)
12. [数据库与存储结构](#12-数据库与存储结构)
13. [环境安装与运行](#13-环境安装与运行)
14. [Windows 11 原生迁移](#14-windows-11-原生迁移)
15. [测试方式](#15-测试方式)
16. [面试演示脚本](#16-面试演示脚本)
17. [已知限制与未验证项](#17-已知限制与未验证项)

---

## 1. 项目背景与业务场景

科研人员处理 Bulk RNA-seq 实验时，需要串联数据质检、统计方法选择、差异表达分析、通路解释、文献检索与报告撰写等多个环节，涉及多种软件和数据库。本项目面向高校生命科学院系、缺少生信经验的实验人员、生物医药企业与 CRO 团队，把这些环节交给一个可观察、可追溯、可人工干预的 Agent 系统组织衔接——它不是生物学问答机器人，而是一个真正调用专业工具完成分析的科研工作台。

典型任务（演示任务书原话）：

> “我想研究某种药物对人类细胞基因表达的影响。我已经准备好了 RNA-seq 数据，请比较处理组和对照组的差异表达基因，分析受到影响的主要生物学通路，并检索相关文献，帮助我判断这些结果是否有生物学意义。”

## 2. 整体技术架构

```
┌──────────────────────────────────────────────────────────────────┐
│  前端 React 18 + TypeScript + Vite（科研 SaaS 工作台，浅色主题）     │
│  Dashboard / Projects / Research Workspace / Agent Trace /        │
│  Analysis Results / Evidence Center / Reports                     │
└───────────────▲──────────────────────────────▲───────────────────┘
                │ REST + SSE(/events/stream)   │ 文件下载 /api/files
┌───────────────┴──────────────────────────────┴───────────────────┐
│  后端 FastAPI + Pydantic + SQLAlchemy（SQLite，可迁移 MySQL）      │
│  ┌────────────────────────────────────────────────────────────┐  │
│  │ LangGraph 工作流（SQLite Checkpointer，双中断人工门）        │  │
│  │  Supervisor → Planner → Data&QC → [Approval] → Route →     │  │
│  │  Galaxy 路径 / 本地 PyDESeq2 → Biology&Evidence →           │  │
│  │  Scientific Reviewer → Report Service → END                │  │
│  └────────────────────────────────────────────────────────────┘  │
│  后台 Worker 线程（持久化任务队列 = research_tasks 表）            │
│  工具白名单层（39 个工具，Pydantic 参数校验，事件全量记录）          │
└───────────────▲──────────────▲──────────────▲───────────────────┘
                │              │              │
        PyDESeq2 0.5.4   g:Profiler API   NCBI E-utilities
        matplotlib 图表   Reactome API    Galaxy/BioBlend(可选)
```

技术栈：Python ≥ 3.12（PyDESeq2 硬性要求）、Node.js LTS、React 18 + TS、FastAPI、LangGraph 1.x、SQLite。**不依赖 WSL2 / Docker / Conda / 云服务器**，全部代码原生运行于 Windows 11 与 Linux。

## 3. Multi-Agent 架构与 Supervisor 职责

`Supervisor + 5 专业 Agent + 确定性 Report 服务`（逻辑智能体，同一进程内通过 LangGraph 节点协作，非微服务）：

| Agent | 职责 | 专属工具（白名单） |
|---|---|---|
| **SupervisorAgent** | 主控调度：接收任务、交接给专业 Agent、路由工作流、处理失败恢复、终止任务。不执行统计计算。安全规则（阻断数据不得放行等）硬编码在条件边里，绝不交给 LLM 决定 | —（通过 handoff 事件调度） |
| **ResearchPlannerAgent** | 从自然语言提取结构化研究方案（Pydantic `ResearchPlan` Schema）。缺失信息置 null 并生成补充问题，严禁编造物种/分组/比较方向 | `parse_research_request`, `build_research_plan` |
| **DataQCAgent** | FASTQ / count matrix 质检、样本配对、metadata 匹配、实验设计审查（重复数、批次混杂、设计矩阵秩）。生成 Data Quality Report | `inspect_fastq`, `validate_fastq_pairing`, `validate_samplesheet`, `inspect_count_matrix`, `validate_sample_metadata`, `check_experimental_design`, `generate_qc_report` |
| **WorkflowExecutionAgent** | 路径选择与执行：Galaxy API 上游工作流（13 个工具）或本地 PyDESeq2 + 7 张图 | `check_galaxy_connection`, `get_galaxy_workflows`, `validate_galaxy_workflow`, `create_galaxy_history`, `upload_fastq_files`, `build_fastq_samplesheet`, `invoke_rnaseq_workflow`, `get_galaxy_job_status`, `get_galaxy_workflow_status`, `collect_galaxy_outputs`, `download_galaxy_results`, `cancel_galaxy_workflow`, `cleanup_galaxy_history`, `run_pydeseq2`, `generate_rnaseq_plots` |
| **BiologyEvidenceAgent** | GO/Reactome 富集（上调/下调分别做、带背景集）；PubMed 检索 + FTS5 RAG 证据评估 | `run_go_enrichment`, `run_reactome_enrichment`, `validate_gene_identifiers`, `compare_enrichment_results`, `summarize_pathway_results`, `search_pubmed`, `fetch_pubmed_details`, `retrieve_relevant_abstracts`, `summarize_evidence`, `validate_citation` |
| **ScientificReviewerAgent** | 规则化审核：元数据溯源、统计一致性、富集真实性、引用有效性；`verdict=block` 时任务终止 | `validate_analysis_metadata`, `validate_statistical_results`, `validate_enrichment_results`, `validate_citations`, `audit_report` |
| **Report Generator** | 确定性服务（非 Agent）：从真实输出文件与 DB 记录生成 Markdown/HTML/PDF 报告 | — |

Agent 间协作 = LangGraph 节点 + 共享 State + `agent_handoff` 事件。每个 Agent 最多 5 轮工具调用、异常时停止或降级，杜绝无限循环与重复提交高成本任务（幂等 History/Invocation ID）。

## 4. ReAct 工作机制（真实实现）

`app/agents/base.py` 实现了真实的 ReAct 循环（Reason → Act → Observation → …），不是写在 README 里的概念：

```
Agent 收到任务 brief
   │
   ▼
LLM 决策（输出唯一 JSON：{"thought": "...", "action": {"tool": "...", "args": {...}}}
         或 {"thought": "...", "final_answer": {...}})
   │
   ▼
工具白名单校验 → Pydantic 参数校验 → 确定性业务函数执行
   │
   ▼
真实 Observation 追加进下一轮 Prompt（历史动作与观察）
   │
   ├── 根据 Observation 继续调用下一个工具（LLM 每轮重新决策）
   └── final_answer 结束
```

要点：

- **每轮都把真实 Observation 喂回模型**，绝不预设结果。实测轨迹示例（LLM 模式真实事件）：
  - BiologyEvidenceAgent：“已获得上调基因的GO富集结果，现在需要获取下调基因的GO富集结果” → `run_go_enrichment(down)`；
  - WorkflowExecutionAgent：“PyDESeq2分析已完成，成功识别62个差异表达基因(42上调/20下调)。现在需要生成RNA-seq图表” → `generate_rnaseq_plots`。
- 每个专业 Agent 配置：System Prompt、工具白名单、Pydantic 工具 Schema、`MAX_TOOL_CALLS=5`、重试上限、异常处理。LLM 输出非法 JSON 会收到纠错提示并重试，超限即终止。
- **双 Provider**：`LLM_PROVIDER=zai`（沙盒内置 z-ai CLI / GLM 模型）或 `openai`（任意 OpenAI 兼容端点）。两者都走同一 ReAct 循环。
- **确定性降级模式**：未配置 LLM 时每个 Agent 执行预定义工具计划（同样通过白名单执行、同样记录真实事件），事件中 `mode=deterministic` 明确标注，不冒充 LLM 推理。
- 所有工具经 `app/tools/__init__.py::execute_tool` 执行：白名单外调用直接拒绝；参数校验失败返回明确错误；执行时长、输入/输出摘要写入 `agent_events` 表并经 SSE 推送前端。敏感字段（key/token/password）自动脱敏；不保存模型内部思维链，仅保留 ≤200 字的行动决策摘要。
- LLM 只接收研究元数据、统计摘要与筛选后的证据，**绝不发送原始测序数据或完整 count matrix**。

## 5. LangGraph 状态管理与 Checkpoint

`BioResearchState`（TypedDict）承载全部工作流状态（task_id、research_plan、dataset_manifest、qc_report、analysis_config、pipeline_run、analysis_results、enrichment_results、literature_evidence、review_result、approval_status、needs_user_input、execution_errors…）。大体积结果落盘/入库，State 只保留摘要与文件引用，Agent 上下文不会无限膨胀。

工作流拓扑（条件边全部基于真实状态判断，安全规则硬编码）：

```
START → supervisor → planner ──缺信息──▶ wait_user（END，等待补充）
                        │ 正常
                        ▼
                     data_qc ──数据阻断──▶ wait_user（TPM/FPKM 等问题）
                        │ 通过                ├─用户承认 TPM──▶ 任务诚实终止
                        ▼                    └─确认原始counts──▶ approval_gate
                 approval_gate ◀── interrupt_before（LangGraph 人工门）
                        │ approved                 │ rejected
                        ▼                          ▼
                  route_pipeline ──FASTQ──▶ upload_auth_gate(interrupt) ─┐
                        │ counts                │ authorized    │ denied  │
                        │                       ▼               ▼         │
                        │                 galaxy_setup ──CONFIG_REQUIRED──┤
                        │                       │ → galaxy_run → galaxy_poll ⇄ wait_remote(interrupt)
                        ▼                       └──────────────────────────┘
                    local_de（PyDESeq2 + 7 图）
                        ▼
                bio_evidence（GO/Reactome） → bio_literature（PubMed RAG）
                        ▼
                    reviewer ──verdict=block──▶ finish_failed
                        │ pass
                        ▼
                     report → finish → END
```

- **Checkpoint**：`langgraph-checkpoint-sqlite`，`storage/checkpoints.sqlite`，thread_id=task_id。支持：方案确认前暂停、用户补充信息后恢复、后端重启后从 checkpoint 续跑（启动时 running 任务自动 re-queue）、取消任务、避免重复提交远程任务（每任务锁 + 幂等 ID）。
- 远程 Galaxy 长任务通过动态 `interrupt()` 挂起为 `waiting_remote`，Worker 周期性 `Command(resume=True)` 唤醒轮询，FastAPI 接口永不阻塞等待 Galaxy。
- Checkpointer 状态与业务数据库（research_tasks.task_status / pipeline_runs）在每个节点同步，二者通过 task_id 关联。

## 6. Human-in-the-loop 人工确认

| 门 | 触发 | 行为 |
|---|---|---|
| ① 研究方案确认 | 分析开始前 | 展示研究目的/物种/数据入口/分组/比较方向/分析工具/参数；确认后从 checkpoint 恢复；**否决即终止，不执行任何分析** |
| ② FASTQ 上传授权 | 选择 Galaxy 路径 | 单独展示文件清单、目标服务器、传输与清理说明；未授权不上传一字节；拒绝则任务终止 |
| ③ 数据质量阻断 | QC 发现阻断性问题（TPM/FPKM、重复不足、批次混杂…） | 转等待用户；用户承认 TPM/FPKM → 任务诚实终止；明确确认“原始 counts” → 记录 `unit_override` 后才放行；严重错误不能点击“确认”绕过 |
| ④ 补充信息 | Planner 提取不到物种/数据类型/数据文件 | 生成补充问题，用户回复后恢复 |
| ⑤ 结果审核 | 分析完成后 | 报告 + Reviewer 结论 + 局限性；支持取消任务（远程 Galaxy 任务同步取消并记录清理状态） |

## 7. 工具集成总表

| 类别 | 实现 | 说明 |
|---|---|---|
| 差异表达 | **PyDESeq2 0.5.4**（DESeq2 方法的 Python 重实现，**非 R DESeq2**） | Wald 检验 + BH 校正；版本与参数写入 analysis_metadata.json 与报告 |
| QC 图表 | matplotlib（Agg） | Library size / 分布箱线 / PCA / 相关性热图 / 距离热图 / 火山图 / 差异基因热图，每张图带对应数据 CSV |
| GO 富集 | g:Profiler REST（g:SCS） | 上调/下调分别分析；背景=进入 DE 检验的基因（`domain_scope=custom_annotated`）；同时保留原始 p（超几何重算）与校正 p |
| 通路富集 | Reactome AnalysisService | 真实 token 与 FDR；公共 API 不支持自定义背景——此限制如实写入结果 |
| 文献检索 | NCBI E-utilities（esearch/efetch） | 真实 PMID/DOI/标题/作者/年份/摘要 + PubMed URL + 检索时间；tool/email 合规参数与限速 |
| 文献 RAG | SQLite **FTS5** 本地索引 | 关键词 BM25 检索 + 候选基因/通路提及打分；不要求安装向量数据库 |
| FASTQ 上游 | **BioBlend**（Galaxy REST API） | 13 个工具全实现：连接/工作流列表/校验/History/上传/调用/轮询/收集/下载/取消/清理；未配置时 `CONFIG_REQUIRED`，绝不伪造远程结果 |
| 报告 | markdown + reportlab | 中文 PDF（注册 CJK 字体，Windows 下自动用微软雅黑/黑体） |

## 8. 数据工作流：FASTQ 与 Count Matrix

**Path A：FASTQ（远程 Galaxy）** — 检查格式/完整性 → R1/R2 配对（命名 + 首条 read ID 双重校验，绝不做盲目的字符串替换配对）→ samplesheet → 用户授权上传 → invoke 工作流 → 轮询 → 收集输出。输出必须是 gene-level raw count matrix；Salmon `quant.sf`/TPM 会被识别并拒绝当作 counts。支持单/双端、fastq.gz、人类/小鼠；工作流 ID 由配置或用户提供（可导入工作流 JSON）。

**Path B：Count Matrix（本地）** — 解析（csv/tsv/gz）→ 完整性检查（重复基因/样本 ID、缺失、非数值、负值、非整数、全零基因、样本数异常）→ 单位类型启发判定（整数形态 ≠ 一定是 raw counts，必须结合用户确认）→ metadata 匹配 → 实验设计审查（每组 ≥2 重复否则阻断、3 重复提示统计功效、批次与分组完全混杂阻断、设计矩阵满秩检查）→ PyDESeq2 → 图表 → 富集 → 文献 → 审核 → 报告。

**TPM/FPKM 硬阻断**：疑似归一化数据时 QC 报错 `unit_type_normalized`，任务转等待用户；用户承认 TPM/FPKM → 任务终止（“未执行任何统计”）；明确确认原始 counts → 记录确认后才放行。Salmon 转录本定量文件不支持自动转换，未经验证的 tximport 路径明确拒绝。

## 9. PyDESeq2 分析方法

- 输入：基因 × 样本原始整数计数矩阵 + 样本 metadata（首列=样本 ID）。
- 设计公式：`~condition`，有批次时 `~batch + condition`（批次不得与分组完全混杂）。
- 流程：size factor 估计 → 离散度拟合 → **Wald 检验** → **Benjamini-Hochberg** 校正（PyDESeq2 内置独立过滤）。
- 默认阈值 `padj < 0.05` 且 `|log2FoldChange| ≥ 1`，可通过任务参数调整。
- 输出：`deseq2_results.csv`、`significant_genes.csv`、`upregulated_genes.csv`、`downregulated_genes.csv`、`normalized_counts.csv`（仅用于可视化）、`analysis_metadata.json`（引擎、版本、公式、contrast、阈值、时间戳）。
- **诚实声明**：报告与元数据均写明使用 PyDESeq2（Python 重实现）而非 R DESeq2，两者结果可能存在差异。
- 验证：合成数据植入 45 上/25 下基因，实测召回率 93% / 80%（3v3 样本），方向 100% 正确（见 `tests/test_deseq2_engine.py`）。

## 10. PubMed RAG 与证据审核

```
差异基因/通路 → 检索词规划（基因×表达、通路、研究主题，≤10 基因 + ≤10 通路）
   → PubMed esearch（真实 PMID）→ efetch（摘要+元数据）
   → FTS5 索引 → BM25 检索 + 基因/通路提及打分 → 证据记录（含 evidence_score）
```

每条文献记录含：PMID、DOI、标题、作者、年份、期刊、摘要、PubMed URL、`retrieved_at`、paper_type（original_research / review / systematic_review / experimental_validation）、`content_scope: "abstract only"`（**绝不声称读过全文**）、摘要中提及的候选基因/通路。文献中的物种/癌种/条件差异与“相关性≠因果”的警示写入报告与前端。引用经 `validate_citation` 校验，Reviewer 汇总问题并给出 `pass_with_notes / pass_with_warnings / block` 结论与局限性清单。

## 11. API 文档

启动后访问 `http://127.0.0.1:8000/docs`（Swagger UI，自动生成）。主要端点：

| 分组 | 端点 |
|---|---|
| 系统 | `GET /api/health`、`GET /api/dashboard` |
| 项目 | `POST/GET /api/projects`、`GET/PATCH/DELETE /api/projects/{id}` |
| 数据集 | `POST /api/projects/{id}/datasets`（多文件流式上传，记录 sha256）、`GET /api/datasets/{id}`、`GET /api/datasets/{id}/preview` |
| 任务 | `POST /api/tasks`、`GET /api/tasks`、`GET /api/tasks/{id}`、`POST /api/tasks/{id}/approve|reject|cancel|input|authorize-upload` |
| Agent 观测 | `GET /api/tasks/{id}/agents`、`/events`、`/logs`、`/events/stream`（SSE 实时推送） |
| 结果 | `GET /api/tasks/{id}/results`、`/evidence`、`/report`、`/report/download?format=markdown|html|pdf` |
| 文件 | `GET /api/files/{path}`（防路径穿越；CSV/PNG/PDF 可下载） |

## 12. 数据库与存储结构

SQLite（`storage/app.db`）八张表：`projects`、`datasets`（sha256、相对存储路径）、`research_tasks`（task_status/current_stage/research_plan/analysis_config/needs_user_input/approval/upload_authorization）、`agent_events`（Agent 全量行为事件）、`pipeline_runs`（Galaxy history/invocation/状态）、`analysis_results`（结果文件清单）、`evidence_records`（文献证据）、`reports`。大文件不入库；`DATABASE_URL` 可切换 MySQL。

```
storage/
  app.db                    # 业务数据库
  checkpoints.sqlite        # LangGraph Checkpointer
  projects/{project_id}/
    datasets/               # 上传的原始文件
    tasks/{task_id}/
      input/ samplesheet/ fastq/ qc/ counts/
      differential_expression/   # deseq2_results.csv, significant_genes.csv, ...
      enrichment/                # go_enrichment_*.csv, reactome_enrichment_*.csv, enrichment_summary.json
      literature/                # fts.sqlite, evidence_summary.json
      plots/                     # 7 张 PNG + 对应数据 CSV
      reports/                   # research_report.md / .html / .pdf
      logs/  manifest.json
```

## 13. 环境安装与运行

要求：**Python ≥ 3.12**（PyDESeq2 硬性要求）、Node.js ≥ 18（建议 20/22 LTS）。

```bash
# 1) 后端
cd backend
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# 2) 配置
cp ../.env.example ../.env    # 按需填写 LLM_PROVIDER / GALAXY_* / NCBI_EMAIL

# 3) 启动后端（默认 127.0.0.1:8000）
uvicorn app.main:app --host 127.0.0.1 --port 8000

# 4) 前端（开发模式，另一个终端）
cd ../frontend
npm install
npm run dev          # http://localhost:5173（/api 已代理到 8000）

# 5) 生产式运行（可选）：构建后由 FastAPI 直接托管前端静态文件
npm run build        # 产物 frontend/dist，重启后端即可访问 http://127.0.0.1:8000/
```

LLM 配置三选一：`LLM_PROVIDER=zai`（内置 CLI）；`LLM_PROVIDER=openai + LLM_BASE_URL/LLM_API_KEY/LLM_MODEL`；`LLM_PROVIDER=none`（确定性模式，流程照常、事件照常记录，界面明确标注非 LLM 决策）。

## 14. Windows 11 原生迁移

**不需要 WSL2、Docker Desktop、Linux 虚拟机或 Conda。**

1. 安装 [Python 3.12+](https://www.python.org/downloads/windows/)（勾选 Add to PATH）与 [Node.js LTS](https://nodejs.org/)。
2. PowerShell 中：
   ```powershell
   git clone https://github.com/hyyLab/bioagent.git; cd bioagent\backend
   python -m venv .venv; .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   copy ..\.env.example ..\.env   # 编辑 .env
   python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```
   另开一个 PowerShell：`cd ..\frontend; npm install; npm run dev`。
3. **数据存储目录**：在 `.env` 设 `STORAGE_ROOT=D:\bioagent-data\storage`（绝对路径，代码内部全部使用 pathlib）。
4. **SQLite 迁移**：直接拷贝 `storage\app.db` 与 `storage\checkpoints.sqlite` 即可；改用 MySQL 时设 `DATABASE_URL=mysql+pymysql://...`。
5. **LLM 配置**：`.env` 填 `LLM_PROVIDER=openai`、`LLM_BASE_URL=https://api.openai.com/v1`（或任意兼容端点）、`LLM_API_KEY`、`LLM_MODEL`。
6. **Galaxy 配置**：`GALAXY_URL`（如自己的 Galaxy 实例或 UseGalaxy.eu）、`GALAXY_API_KEY`、`GALAXY_WORKFLOW_ID`；配置后用 `check_galaxy_connection` 工具或 `GET /api/health` 验证。
7. **路径与代码兼容性**：全程 pathlib、`subprocess(shell=False)`、无 Bash 脚本依赖、无硬编码目录；`tests/test_windows_paths.py` 自动验证这些约束。PDF 中文自动回退微软雅黑/黑体。
8. **外部服务自检**：`GET /api/health` 一次性显示 LLM 模式、Galaxy 配置状态；PubMed/g:Profiler/Reactome 在任务执行中自动探活，失败时如实报错。

## 15. 测试方式

```bash
cd backend
python -m pytest tests/ -q          # 58 项测试
```

| 测试文件 | 覆盖 |
|---|---|
| `test_qc_tools.py` | 规格 11.2 全部场景：raw counts / TPM / FPKM / 重复基因 ID / metadata 不匹配 / 缺分组 / 重复不足 / 批次完全混杂 / 非整数 / 负值 / 空文件 / 损坏文件 |
| `test_deseq2_engine.py` | 合成数据真实 PyDESeq2：植入基因方向与召回率、输出文件完整性、批次协变量、归一化数据与统计分离 |
| `test_fastq_tools.py` | FASTQ 格式 / gz / R1-R2 配对（含 read ID 校验与错配检测） |
| `test_galaxy_adapter.py` | 13 个 Galaxy 工具（BioBlend 假实体验证幂等与 ID 记录）+ 未配置时 CONFIG_REQUIRED |
| `test_enrichment_pubmed.py` | **真实 API**：PubMed 搜索/详情/DOI/无结果、GO（含背景集）、Reactome、FTS5 RAG 检索与打分 |
| `test_graph_e2e.py` | LangGraph 全流程：审批门中断→恢复、缺信息暂停→恢复、**重启后 checkpoint 恢复**、否决终止不分析 |
| `test_api.py` | REST 全链路：项目/上传/sha256/任务/SSE/文件防穿越/报告下载 |
| `test_windows_paths.py` | 路径穿越拦截、无硬编码路径、subprocess shell=False、Windows 语义 |

LLM Tool-Calling 集成验证：沙盒内已用 `LLM_PROVIDER=zai`（GLM 模型）完成 **真实 LLM ReAct 端到端运行**（事件库中保留完整 thought→tool→observation 轨迹）。更换其它 OpenAI 兼容模型属配置项，不在本次验证范围。

## 16. 面试演示脚本

1. 打开 `http://localhost:5173`，Dashboard 展示项目/任务统计。
2. 创建项目（物种 Homo sapiens），上传 `test_data/raw_counts_demo.csv` + `metadata_demo.csv`。
3. 粘贴演示任务书的研究问题 → 创建任务。
4. Research Workspace 左侧出现 Research Plan 与方案确认卡（Human-in-the-loop ①）；右侧「方案确认」标签展示结构化 Plan JSON。
5. 确认后 **Agent Trace 标签实时滚动真实事件**：Supervisor 交接 → Planner 调用 parse/build 工具 → Data&QC 的 inspect_count_matrix/metadata/design 观察 → WorkflowExecution 的 run_pydeseq2（真实 62 个显著基因）→ generate_rnaseq_plots → BiologyEvidence 的 GO/Reactome/PubMed 调用与 Observation → Reviewer 逐项审核。
6. 切换标签查看：7 张真实图表（附数据 CSV）、差异表达表格（搜索/排序/分页/CSV 下载）、GO/Reactome 富集表、证据中心（真实 PMID 链接 + 提及基因打分）、报告（MD/HTML/PDF）。
7. 反向演示：上传 `tpm_matrix.csv` → 系统阻断并解释原因；承认 TPM → 任务诚实终止。FASTQ 项目在未配置 Galaxy 时 → `CONFIG_REQUIRED`，绝不伪造远程结果。

## 17. 已知限制与未验证项

- **Galaxy 远程执行未在真实服务器验证**（沙盒无 API Key）：适配器与 13 个工具已实现并通过 BioBlend 假实体单元测试；真实运行需配置 `GALAXY_URL/GALAXY_API_KEY/GALAXY_WORKFLOW_ID` 后按 `docs/` 说明验证。系统在该状态下如实返回 `CONFIG_REQUIRED`。
- 文献证据仅基于摘要（content_scope=abstract only），未做全文阅读；Reactome 公共 API 不支持自定义背景集（g:Profiler 支持并已使用）。
- 合成数据仅用于软件测试，不能作为生物学结论；演示数据的“细胞周期通路富集”来自植入设计。
- 嵌入式语义检索未集成（FTS5 关键词检索已满足轻量 RAG）；如需可后续接入 embedding 服务，不强制安装独立向量库。
- 单 Worker 线程串行执行任务（够用且可依赖 SQLite 语义）；如需并发可扩展为多进程队列。
