# BioResearch Agent

**基于 ReAct 与 Multi-Agent 协作的生物科研工作流智能体**（Bulk RNA-seq 场景）。

用户用自然语言描述研究目的并上传实验数据；系统理解研究问题、检查数据质量与实验设计、选择并执行真实的生物信息学工具、检索外部证据、审核结论，最终生成可追溯的科研报告。

> 本项目不是聊天机器人，也不是脚本串联。核心原则：**LLM 负责理解和决策，专业工具负责实际执行，Agent 根据工具 Observation 决定下一步，统计规则与证据来源负责验证结论。**

---

## 1. 项目背景与业务场景

科研人员处理 RNA-seq 实验时，需要整理 FASTQ / 表达矩阵、检查样本质量与分组、选择统计方法、完成差异表达分析、解释通路、检索文献、判断结果是否获得其他研究支持、整理完整过程并撰写报告。这些工作分散在不同软件、数据库和脚本中，且流程合理性依赖研究者自己判断。

本系统面向高校/企业生物医学科研人员、缺少生信经验的实验人员与 CRO 团队，把上述环节组织成一条可观察、可暂停、可复现的 Agent 工作流。

核心业务链路：

```
Research Question → Research Planning → Data Inspection → Experimental Design
→ Workflow Selection → Bioinformatics Execution → Biological Evidence Retrieval
→ Scientific Review → Research Report
```

演示任务：

> "我想研究某种药物对人类细胞基因表达的影响。我已经准备好了 RNA-seq 数据，请比较处理组和对照组的差异表达基因，分析受到影响的主要生物学通路，并检索相关文献，帮助我判断这些结果是否有生物学意义。"

---

## 2. 技术栈与整体架构

| 层 | 技术 |
| --- | --- |
| 前端 | React 18 + TypeScript + Vite 6，浅色科研 SaaS 工作台 |
| 后端 | FastAPI 0.119 + Pydantic 2 + SQLAlchemy 2 |
| Agent 编排 | LangGraph 1.2（StateGraph + 条件边 + `interrupt_before` + SqliteSaver） |
| 模型工具调用 | langchain-openai 1.x `ChatOpenAI.bind_tools`（OpenAI 兼容端点） |
| 差异表达 | PyDESeq2 0.5.4（Wald test + Benjamini-Hochberg） |
| 科学计算 | numpy / pandas / scipy / scikit-learn / matplotlib / statsmodels |
| 外部服务 | Galaxy REST API（BioBlend 1.9）、g:Profiler、Reactome AnalysisService、NCBI E-utilities |
| 检索 | SQLite FTS5 BM25（本地，无独立向量库） |
| 数据库 | SQLite（业务库 + LangGraph checkpoint 库），可配置迁移 MySQL |
| 任务队列 | SQLite 持久化队列 + 单后台 worker 线程（无需 Redis/RabbitMQ） |
| 报告 | Markdown / HTML（markdown 库）/ PDF（reportlab） |

运行环境：**原生 Python 3.12+ 与 Node.js LTS**。不依赖 WSL2、Docker Desktop、Linux 虚拟机、Conda 独立环境或云服务器后端。

```
frontend (React)  ── /api ──>  FastAPI
                                 │
                                 ├── SQLite task queue ──> Worker thread
                                 │                            │
                                 │                            v
                                 │                   LangGraph Supervisor
                                 │                   (SqliteSaver checkpoint)
                                 │                            │
                                 │        ┌───────────────────┼───────────────────┐
                                 │        v                   v                   v
                                 │  5 ReAct Agents    Whitelisted Tools    Storage root
                                 │                    (39 tools)          (files + SHA-256)
                                 └──> SQLite business DB (agent_events, results, evidence, reports)
```

---

## 3. Multi-Agent 架构

`Supervisor Agent + 5 个专业 Agent + 确定性报告服务`。这些是**逻辑智能体**，通过 LangGraph 节点与工具白名单实现，不是独立微服务。

| Agent | 职责 | 主要工具 |
| --- | --- | --- |
| `SupervisorAgent` | 接收任务、调度、数据类型路由、失败恢复、状态管理、人工交互 | 无统计工具 |
| `ResearchPlannerAgent` | 提取研究目标/物种/分组/数据入口，生成 Pydantic 结构化方案，缺信息时生成补充问题 | `parse_research_request`, `build_research_plan` |
| `DataQCAgent` | FASTQ / count matrix 校验、样本匹配、实验设计满秩与混杂检查、QC 报告 | 7 个 QC 工具 |
| `WorkflowExecutionAgent` | Galaxy FASTQ 上游 或 本地 PyDESeq2 下游，图表生成 | 15 个工具 |
| `BiologyEvidenceAgent` | GO / Reactome 富集、PubMed 检索、FTS5 RAG、证据总结 | 10 个工具 |
| `ScientificReviewerAgent` | 元数据、统计结果、富集结果、引用校验与审核结论 | 5 个校验工具 |
| `ReportGenerator` | 确定性报告服务（非 Agent），从真实结果文件生成 Markdown/HTML/PDF | — |

### Supervisor / Research Manager 的职责

1. Planner 与 Data&QC 保持确定性的科研安全前置检查；方案批准后，由 `Research Manager` 根据共享 State、真实 Observation 与审核结果动态选择下一宏观阶段。
2. Manager 可以在有限白名单内选择继续分析、返回 QC、重新规划、进入证据阶段、进入 Reviewer、生成报告或进入恢复路径，而不是把 Planner → QC → Workflow → Evidence → Reviewer 全部写死。
3. 按**观察到的数据类型**（不是用户措辞）路由：COUNT_MATRIX → 本地 PyDESeq2；FASTQ → Galaxy（且必须单独授权）。Manager 不能绕过 FASTQ 上传授权，也不能把 COUNT_MATRIX 路由到 FASTQ 工作流。
4. QC 发现阻断问题（TPM/FPKM/Salmon quant、重复不足、批次混杂、设计矩阵降秩、样本不匹配）时**停止统计推断**并向用户请求正确数据。
5. Manager 的 LLM 决策会经过允许路由、数据类型和人机审批护栏；LLM 不可用或输出非法决策时，使用确定性安全回退。
6. 工具失败后依据 Observation 与当前 State 做有界恢复，绝不伪造执行记录；所有 Manager 决策写入事件追踪，便于面试演示和复盘。

---

## 4. ReAct 的实际实现

核心在 `backend/agents/react.py`，流程为真实的 `决策 → 工具调用 → 观察 → 下一轮决策`：

```
User Task → Agent 收到任务 → 选择 Action → 白名单/Pydantic 校验 → 执行确定性工具
          → Tool Result → Observation（压缩、脱敏）→ 反馈给下一轮决策 → Continue / Finish
```

两种可互换的决策策略：

- **LLM 策略**（配置 `LLM_API_KEY` + `LLM_BASE_URL` 后自动启用）：`ChatOpenAI.bind_tools(tool_schemas)` 产生真实 model tool calling，`AIMessage.tool_calls` 的参数交给注册表执行；每一轮把上一轮真实 Observation 作为新消息喂回模型，由模型决定继续或结束。
- **确定性策略**（未配置密钥时的默认）：按 Agent 与阶段执行规则策略，但**同样真实调用工具、真实读取 Observation 并据此分支**。例如 QC 观察到 `NOT_RAW_COUNTS` 后立即 `finish`，不会再调用 `check_experimental_design` 或 `run_pydeseq2`。该模式在事件与配置中明确标记 `model_driven=False`，**不冒充模型驱动**。
- **模型驱动的事实约束**：模型决定调用哪个工具、顺序与终止时机；数据集 ID、artifact 路径、声明的数据类型、真实分组、阈值、解析后的研究方案等**事实参数**由 `ground_tool_args()` 从共享 State 与上一轮真实 Observation 注入，修正记录写入 Agent Trace 的 `grounded_corrections`。这防止小参数模型编造 ID 或重写 Observation。
- **阶段完整性护栏**：模型重复调用已成功的工具，或在阶段未完成时直接返回纯文本最终答案，会由确定性策略接管下一步，并产生 `repeat_guard` / `finish_guard` 事件。统计结果、通路与文献证据始终来自真实工具，不由模型生成。

约束：每个 Agent 有 System Prompt、专属白名单、Pydantic 参数 Schema、最大工具调用轮数（默认 5，特殊阶段 6）、最大连续失败重试次数、终止条件与异常处理。LLM 无法调用 Shell、任意 Python、任意 SQL、文件删除或未登记的远程 API。

### Agent Execution Trace

每次行为写入 `agent_events` 表 + JSONL 日志：`agent_start`、`task_received`、`decision`、`tool_call`、`tool_result`、`observation`、`agent_handoff`、`human_approval`、`agent_completed`、`agent_failed`。字段含 `task_id / agent_name / event_type / tool_name / input_summary / output_summary / status / duration_ms / timestamp`，全部经 `backend/events.py` 递归脱敏（API Key、token、Bearer 被替换为 `[REDACTED]`）。**不保存、不展示模型内部原始思维链。**前端时间轴完全来自这些真实事件。

---

## 5. LangGraph 状态管理与 Checkpoint

- `backend/agents/state.py` 定义 `ResearchState`（TypedDict），包含 `task_id / project_id / user_request / research_plan / dataset_manifest / qc_report / experimental_design / analysis_config / pipeline_config / pipeline_status / analysis_results / enrichment_results / literature_evidence / review_result / report_path / current_agent / current_stage / approval_status / agent_events / execution_errors` 及运行期 artifact 引用。
- 大体积结果（表达矩阵、结果表、图片）只落文件与数据库记录，State 中仅保存**摘要与引用 ID**，不无限堆积消息历史。
- 追加型字段（`agent_events`、`tool_observations`、`execution_errors`）用 `Annotated[..., operator.add]` 作为 reducer。
- `SqliteSaver` checkpoint 库，`thread_id == task_id`，是 checkpoint 与业务库 `research_tasks` 的清晰关联。
- 支持：方案确认前暂停、用户补充信息后继续、执行中途保存、后端重启后由 `WorkerManager.recover()` 恢复、工具失败后从节点恢复、取消任务、幂等拦截高成本任务。

图结构（增加 Research Manager 动态路由）：

```
START → supervisor → planner ──(信息不足?)──> await_user_input ──┐
                        │                                        │
                        v                                        │
                    data_qc ──(QC 阻断?)──> await_user_input ─────┘
                        │
                        v
                 human_approval (中断：方案确认)
                        │ approved
                        v
                 Research Manager
                        │
          ┌─────────────┼──────────────┐
          ↓             ↓              ↓
      Workflow        Data QC        Planner
          │             │              │
          └─────────────┼──────────────┘
                        ↓
                 Research Manager
                        │
          ┌─────────────┼──────────────┐
          ↓             ↓              ↓
       Evidence      Reviewer       Recovery/Replan
          │             │              │
          └─────────────┼──────────────┘
                        ↓
                 Research Manager
                        │
                 report_generator
                        ↓
                      finish
```

其中 Graph 仍然提供有限、可审计的节点白名单；**具体下一阶段由 Manager 在运行时决定**。

---

## 6. Human-in-the-loop

| 位置 | API | 展示内容 |
| --- | --- | --- |
| 研究方案确认 | `POST /api/tasks/{id}/approve` / `/reject` | 研究目的、物种、数据入口、分组、样本数、工具、比较方向、阈值参数 |
| 补充信息 | `POST /api/tasks/{id}/provide-input` | Agent 生成的补充问题；用户可补充数据声明/分组/阈值 |
| FASTQ 上传授权 | `POST /api/tasks/{id}/authorize-upload` | 文件名、大小、目标 Galaxy 服务器、上传与清理说明，记录授权时间 |
| 结果审核 | Workspace / Evidence / Reports 页面 | 差异基因、通路、文献证据、Reviewer 意见与局限性，可追加问题 |

严重数据质量错误**不能**被用户点击确认绕过：QC blocker 由确定性检查产生，Graph 直接停止统计路径。

---

## 7. 工具集（39 个，全部确定性实现）

工具注册表 `backend/tools/registry.py`：`@registry.register(name, description, args_model, agents)`，统一 `validate_args → invoke → ToolResult`，并导出 OpenAI function schema 供真实模型调用。

- **Planner（2）**：意图抽取、方案构建与持久化。缺失物种/分组/比较方向/数据类型一律不编造。
- **QC（7）**：`inspect_fastq`（gzip 头、4 行结构、seq/qual 等长、read 计数）、`validate_fastq_pairing`（解析 sample/lane/read/segment，验证唯一配对与 R1/R2 read 数一致，**不做简单字符串替换**）、`validate_samplesheet`、`inspect_count_matrix`、`validate_sample_metadata`、`check_experimental_design`、`generate_qc_report`。
- **Workflow（15）**：Galaxy 13 个 REST 适配器 + `run_pydeseq2` + `generate_rnaseq_plots`。
- **Evidence（10）**：`run_go_enrichment`、`run_reactome_enrichment`、`validate_gene_identifiers`、`compare_enrichment_results`、`summarize_pathway_results`、`search_pubmed`、`fetch_pubmed_details`、`retrieve_relevant_abstracts`、`validate_citation`、`summarize_evidence`。
- **Reviewer（5）**：4 类确定性校验 + `audit_report`。

### Count Matrix 数据检查

重复基因/样本 ID、缺失值、非数值、负值、非有限值、非负整数形式、零比例、shape 异常、metadata 匹配、每组重复数、批次与分组完全混杂、设计矩阵满秩。**整数形式不能证明是原始 counts**：必须同时具备 `declared_data_type=raw_counts` 与用户明确确认，否则 `eligible_for_deseq2=False`。TPM/FPKM/RPKM 与 Salmon `quant.sf` 一律拒绝，不做未经验证的转换。

---

## 8. FASTQ 工作流（Galaxy）

`backend/tools/galaxy.py` 使用 BioBlend `GalaxyInstance`，配置项 `GALAXY_URL / GALAXY_API_KEY / GALAXY_WORKFLOW_ID / GALAXY_SINGLE_END_WORKFLOW_ID / GALAXY_WORKFLOW_VERSION`。

实现：`check_galaxy_connection`、`get_galaxy_workflows`、`validate_galaxy_workflow`（检查输入/输出/工具版本）、`build_fastq_samplesheet`、`create_galaxy_history`、`upload_fastq_files`、`invoke_rnaseq_workflow`、`get_galaxy_job_status`、`get_galaxy_workflow_status`、`collect_galaxy_outputs`、`download_galaxy_results`、`cancel_galaxy_workflow`、`cleanup_galaxy_history`。

- 支持 FASTQ / FASTQ.GZ、单端/双端、人类/小鼠、用户提供或工作流内置参考资源；上游流程要求 FastQC、可选 fastp、STAR/HISAT2 或等效定量、gene-level quantification、MultiQC（由所配置的 Galaxy 工作流提供）。
- 不假设任何服务器已安装指定工作流；可列出工作流、按定义匹配输入、按 ID 配置、记录工作流/工具版本。UseGalaxy.eu 仅作为示例地址，**未硬编码**。
- `invoke_rnaseq_workflow` 按真实 samplesheet 的 `layout` 选择单端/双端工作流，并在提交前用 `show_workflow` 的 inputs 定义核验参数。缺少 FASTQ collection、参考基因组或 GTF 时返回 `CONFIG_REQUIRED` 并列出完整清单，**不会提交不完整的远程作业**，也不会编造参考资源。
- 部分公开工作流不声明 `workflow_outputs`；此时 `collect_galaxy_outputs` 从真实 invocation history 内容收集输出。
- 下游统计优先要求 gene-level raw count matrix；若输出 Salmon `quant.sf` / TPM / FPKM，明确识别并拒绝，不自动转换。
- 记录 `remote_history_id / invocation_id / dataset_id / workflow version`；提交使用幂等键，重复调用会查询已有 invocation 而不是再次提交。
- **远程数据授权**：未经 `authorize-upload` 记录明确同意，绝不上传原始 FASTQ；记录授权时间与目标服务器；API Key 不写入日志或数据库；支持取消与 purge 远程 History；敏感数据建议使用自建 Galaxy 实例。
- **未配置 Galaxy 时**：允许 FASTQ 检查与 samplesheet 生成，状态为 `CONFIG_REQUIRED`，**绝不用模拟执行记录冒充真实分析**。

---

## 9. Count Matrix 工作流（本地，路径 B）

`storage/tasks/{task}/` 下完成：读取 → 样本匹配 → QC → 实验设计 → PyDESeq2 → 7 类图表 → 结果文件。

### PyDESeq2 分析方法

- 使用 **PyDESeq2 0.5.4**（Python 对 DESeq2 方法的重新实现），**不是 R/Bioconductor DESeq2**；`analysis_metadata.json` 与报告中明确记录引擎名称、版本与说明。
- 实测 API：`DeseqDataSet(counts=samples×genes, metadata, design="~condition", refit_cooks, min_replicates, quiet)` → `.deseq2()`；`DeseqStats(dds, contrast=["condition", treatment, control], alpha=...)` → `.summary()` → `results_df`（`baseMean/log2FoldChange/lfcSE/stat/pvalue/padj`）。
- 支持可选批次协变量 `~batch + condition`、Wald 检验、Benjamini-Hochberg 校正；默认 `padj < 0.05` 且 `|log2FC| ≥ 1`，阈值可按任务调整。
- 输出：`deseq2_results.csv`、`significant_genes.csv`、`upregulated_genes.csv`、`downregulated_genes.csv`、`normalized_counts.csv`、`analysis_metadata.json`。归一化数据仅用于可视化，统计检验只用合规的原始 counts。
- 记录输入 SHA-256、设计矩阵、分组样本数、Python/平台版本、参数与时间戳，保证可复现。

### QC 与图表（每张 PNG 都配套真实数据 CSV）

Library Size、Expression Distribution、PCA、Sample Correlation Heatmap、Sample Distance Heatmap、Volcano Plot、Differential Gene Heatmap，另有 `plot_parameters.json`。

### GO / Reactome 富集

- g:Profiler `gost/profile/`（GO:BP/MF/CC）与 Reactome `AnalysisService/identifiers/`。
- 背景基因默认使用**进入差异表达检验的基因**，不是全基因组；上调/下调可分别分析。
- 保留原始 p 值（Reactome）、校正 p 值（g:Profiler g:SCS / Reactome FDR）、富集基因、Gene Set 与数据库版本/分析 token。
- API 失败或零显著结果如实记录，`enrichment_summary.json` 标注服务状态，**不强行解释**。

### PubMed RAG

`NCBI E-utilities`：`esearch.fcgi` → `efetch.fcgi (XML)` → 解析 PMID/DOI/Title/Authors/Year/Abstract/PublicationType → 写入本地 SQLite **FTS5** 虚拟表 → BM25 排序检索 → 证据总结。

- 最多取 10 个代表性候选基因 + 10 条重要通路构造查询；记录 `PMID / DOI / Title / Authors / Year / Abstract / PubMed URL / Retrieved At / Evidence Summary`。
- 识别原始研究、综述、相关性研究、实验验证研究（基于 PublicationType 的启发式，并保留原始类型）。
- 支持性证据与不一致/反向证据分开记录； stance 为关键词启发式，明确标注不是专家判定。
- 只获取摘要，**不声称阅读全文**；不编造 PMID/DOI/年份/结论；区分癌种、物种、细胞类型与实验条件；不把相关性解释为因果。
- `validate_citation` 通过 ESearch 校验 PMID 真实存在并核对 DOI。

### 科学审核与报告

Reviewer 用 5 个确定性工具核对引擎/版本/输入哈希、统计列与阈值一致性、富集服务状态、引用有效性，输出 `pass / pass_with_warnings / fail` 与局限性。`fail` 时 Supervisor 停止而不生成结论性报告。

报告服务读取真实结果文件生成 Markdown / HTML / PDF，包含：执行摘要、研究方案、QC、方法与可复现性参数、差异基因真实统计表、富集、文献证据（PMID/DOI/链接）、Reviewer 意见、**局限性与未验证项**、Agent Trace 摘要。

---

## 10. 前端工作台

React + TypeScript，浅色主题、左右分栏、响应式，无装饰性动画。

| 页面 | 内容 |
| --- | --- |
| Dashboard | 项目/任务/运行中/已完成统计、最近任务、Agent 状态、运行时配置（LLM/Galaxy 是否配置） |
| Projects | 创建项目、编辑物种、分块上传数据（按 kind 分类、SHA-256）、数据集列表、历史任务 |
| Research Workspace | 左侧对话区（任务输入、补充问题、方案审核、结果审核、追加问题）；右侧项目/文件/QC/方案/工作流状态 |
| Agent Trace | 真实事件时间轴：Agent、工具、状态、耗时、Decision、Observation、Handoff、审批 |
| Analysis Results | Tabs：QC Overview / PCA / Volcano / Heatmap / Differential Genes / GO / Reactome；表格支持搜索、排序、分页、CSV 下载 |
| Evidence Center | 候选基因、通路、文献记录（PMID/DOI/年份/摘要/证据立场/来源链接）、支持与反向证据、局限性 |
| Reports | Markdown 预览、HTML/PDF 下载、分析参数、任务日志 |

状态推送使用轮询 + SSE（`/api/tasks/{id}/events/stream`）。长时间任务由后台 worker 执行，普通接口不等待。

---

## 11. 数据库与存储

SQLite 业务表：`projects`、`datasets`、`research_tasks`、`agent_events`、`pipeline_runs`、`analysis_results`、`evidence_records`、`reports`，另有 `approvals`（人工审批）、`remote_transfers`（数据授权审计）、`task_queue`（持久化队列）。

独立的 `checkpoints.db` 由 LangGraph `SqliteSaver` 使用，`thread_id = task_id`。

```
storage/
  app.db  checkpoints.db
  projects/{project_id}/
    datasets/
    tasks/{task_id}/
      input/ samplesheet/ fastq/ qc/ counts/ differential_expression/
      enrichment/ literature/ plots/ reports/ logs/ manifest.json
```

- 数据库中只存**相对 STORAGE_ROOT 的路径**，迁移目录不需要改记录。
- 不把大文件存入数据库；FASTQ 分块（1 MiB）流式上传并计算 SHA-256。
- `resolve_under()` 防路径穿越，所有文件访问经项目归属校验；文件类型/大小白名单；禁止执行上传文件内容。

---

## 12. API 文档

启动后访问 `http://127.0.0.1:8000/docs`（Swagger UI）。主要端点：

| 类别 | 端点 |
| --- | --- |
| 系统 | `GET /api/health`, `GET /api/config`, `GET /api/dashboard` |
| 项目 | `POST/GET /api/projects`, `GET/DELETE /api/projects/{id}` |
| 数据集 | `POST /api/projects/{id}/datasets`（multipart: `file`, `kind`）, `GET /api/datasets/{id}` |
| 任务 | `POST /api/tasks`, `GET /api/tasks`, `GET /api/tasks/{id}`, `POST .../approve`, `.../reject`, `.../cancel`, `.../provide-input`, `.../authorize-upload` |
| Agent | `GET .../agents`, `GET .../events`, `GET .../logs`, `GET .../events/stream` (SSE) |
| 分析 | `GET .../results`, `GET .../evidence`, `GET .../report`, `GET .../table?result_type=...`, `GET .../files/{path}` |
| 下载 | `GET /api/tasks/{id}/files/{file_path}`（校验任务/项目归属与路径穿越） |

---

## 13. 安全与异常处理

LLM 不执行 Shell/任意代码/任意 SQL/文件删除；工具白名单 + Pydantic 参数校验；文件上传类型/大小限制；路径穿越防护；API Key 仅存环境变量、日志与 DB 脱敏；不未经许可上传 FASTQ；不向模型发送完整原始 count matrix（Observation 经压缩）；统计数字必须来自真实工具文件；外部 API 有超时与重试；远程任务记录 ID/状态；幂等控制高成本任务；用户可取消（并明确提示远程 History 需单独清理）；外部文献与文件内容均视为不可信数据，不作为系统指令。

---

## 14. 环境安装（当前开发沙盒）

已验证环境：Python 3.12.3、Node.js v24.14.0 / npm 11.9.0、git 2.53.0、Windows 原生。PyDESeq2 官方要求 Python ≥ 3.12，当前满足；**若 Python < 3.12，请升级 Python，不要切换到 Conda/WSL2**。

```powershell
cd F:\bioagent
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env      # 按需填写
.\.venv\Scripts\python.exe scripts\make_test_data.py
cd frontend
npm install
npm run build
```

前端 API 统一通过 Vite 代理 `/api → http://127.0.0.1:8000`，前后端配置一致。

---

## 15. 启动命令（PowerShell）

```powershell
# 终端 1：后端
cd F:\bioagent
.\.venv\Scripts\python.exe -m uvicorn backend.api.main:app --host 127.0.0.1 --port 8000

# 终端 2：前端开发服务器
cd F:\bioagent\frontend
npm run dev
```

打开 `http://localhost:5173`。生产模式可用 `npm run build`，构建产物由 FastAPI 在 `/` 静态挂载。

一键启动（两个独立窗口）：

```powershell
cd F:\bioagent
Start-Process powershell -ArgumentList '-NoExit','-Command','cd F:\bioagent; .\.venv\Scripts\python.exe -m uvicorn backend.api.main:app --host 127.0.0.1 --port 8000'
Start-Process powershell -ArgumentList '-NoExit','-Command','cd F:\bioagent\frontend; npm run dev'
```

演示顺序：Projects 创建项目 → 上传 `tests/data/raw_counts.csv`（COUNT_MATRIX）与 `tests/data/metadata.csv`（METADATA）→ Workspace 提交任务 → 等待 `awaiting_plan_approval` → 确认 → 查看 Trace / Results / Evidence / Reports。

一键演示（后端已启动时，自动完成建项目、上传、提交、人工确认、等待并打印真实结果摘要）：

```powershell
.\.venv\Scripts\python.exe scripts\run_demo.py
```

---

## 16. Windows 11 原生迁移步骤

1. **Python**：安装 Python 3.12+（官方安装包），`python -m venv .venv`，`pip install -r requirements.txt`。不需要 Conda。
2. **Node.js**：安装当前 LTS，`npm install` 与 `npm run build`。
3. **前后端启动**：按第 15 节执行；不需要 WSL2 / Docker / Linux VM。
4. **数据存储目录**：复制整个项目目录到目标盘（例如 `D:\bioagent`），在 `.env` 设置 `STORAGE_ROOT=./storage` 或绝对路径（如 `D:\bioagent\storage`）。相对路径始终相对项目根目录解析，与 shell cwd 无关。
5. **SQLite 迁移**：复制 `storage/app.db` 与 `storage/checkpoints.db`（若 WAL 模式，先停服务并复制 `-wal`/`-shm` 或执行 `PRAGMA wal_checkpoint(TRUNCATE)`）。数据库中只存相对路径，换盘后无需改记录。若迁移到 MySQL，修改 `DATABASE_URL` 并保证 JSON 列类型兼容。
6. **LLM 配置**：`.env` 设置 `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL`（OpenAI 兼容 chat-completions + tool calling）。已实跑验证：SCNet 免费 `SCNet-Max`（当前配置，完成）、ChatAnywhere `gpt-6-luna`（完成，全程 0 工具失败）与 SiliconFlow `zai-org/GLM-5.3-Flash`（完成）。留空则使用确定性 ReAct 策略并明确标记。
7. **Galaxy 配置**：设置 `GALAXY_URL` / `GALAXY_API_KEY` / `GALAXY_WORKFLOW_ID` / `GALAXY_WORKFLOW_VERSION`；先用 `get_galaxy_workflows` 与 `validate_galaxy_workflow` 核对。敏感数据用自建实例。
8. **Windows 原生路径**：所有代码用 `pathlib`、`Path.as_posix()` 生成 SQLAlchemy URL、`safe_component()` 处理文件名；外部程序调用使用 `subprocess` 参数数组 + `shell=False`（本项目核心逻辑不依赖外部程序，Galaxy 走 HTTP API，PDF 用纯 Python 库）。
9. **外部服务检查**：`GET /api/config` 查看 LLM/Galaxy 配置状态；`GET /api/health` 检查服务；PyDESeq2 用 `python -c "import pydeseq2; print(pydeseq2.__version__)"`；PubMed 用 `python scripts/verify_external_apis.py`；Galaxy 连接由 `check_galaxy_connection` 工具验证。

---

## 17. 运行配置

见 `.env.example`。关键项：

```
APP_HOST=127.0.0.1  APP_PORT=8000  APP_CORS_ORIGINS=http://localhost:5173
DATABASE_URL=sqlite:///./storage/app.db
CHECKPOINT_DB=./storage/checkpoints.db
STORAGE_ROOT=./storage
MAX_UPLOAD_SIZE_MB=2048
LLM_PROVIDER / LLM_BASE_URL / LLM_API_KEY / LLM_MODEL
GALAXY_URL / GALAXY_API_KEY / GALAXY_WORKFLOW_ID / GALAXY_SINGLE_END_WORKFLOW_ID / GALAXY_WORKFLOW_VERSION
NCBI_EMAIL / NCBI_API_KEY
PADJ_THRESHOLD=0.05  LOG2FC_THRESHOLD=1.0  MIN_SAMPLES_PER_GROUP=2
```

`.env` 已被 `.gitignore` 忽略，永不提交凭据。

---

## 18. 测试

```powershell
cd F:\bioagent
.\.venv\Scripts\python.exe -m pytest -q                    # 全部（含端到端）
.\.venv\Scripts\python.exe -m pytest -q -m "not slow"     # 单元/集成
.\.venv\Scripts\python.exe -m pytest -q -m slow           # 端到端路径 B
.\.venv\Scripts\python.exe -m pytest -q -m network        # 真实外部 API（服务不可用时 skip）
.\.venv\Scripts\python.exe scripts\verify_external_apis.py
```

覆盖：

- **Agent**：Supervisor 调度、Planner 抽取、QC 阻断、路径选择、ReAct 真实 Tool Call、Observation 进入下一轮、失败停止、Handoff 记录、Checkpoint 暂停/恢复、审批后继续、白名单与轮数上限。
- **数据质量**：正确 raw counts、TPM、FPKM、Salmon quant、重复基因 ID、不匹配 metadata、缺失分组、重复不足、批次混杂、非整数 count、空文件、损坏文件。
- **统计**：400 基因 × 8 样本合成矩阵（25 个已知上调 / 15 个已知下调），真实 PyDESeq2 检出并检查方向与版本记录；幂等；7 类图表与配套数据文件。
- **Galaxy**：未配置 CONFIG_REQUIRED、授权门禁、samplesheet、Mock 适配器调用序列（明确标注，**不冒充真实远程运行**）。
- **PubMed / 富集**：真实 API 检索、PMID/DOI/摘要、FTS5 BM25、引用校验、失败与空结果处理。
- **端到端**：路径 B 完整闭环，验证 checkpoint 暂停、审批恢复、报告/结果/事件真实产生。
- **Windows 兼容性**：相对路径解析、防穿越、无 Linux 专用依赖、SQLite 原生可用。
- **Agent Evaluation**：10 个科研任务案例，输出 `docs/AGENT_EVALUATION.md`。

合成测试数据由 `scripts/make_test_data.py` 固定随机种子生成，**只能用于程序验证，不能作为生物学结论**。

---

## 19. 已知限制与未验证项

| 项目 | 状态 |
| --- | --- |
| 本地 Count Matrix → PyDESeq2 → 图表 → 富集 → PubMed → Reviewer → 报告 | 已实现并实际运行验证 |
| LLM 真实 model tool calling | 已实跑验证三个模型：ChatAnywhere `gpt-6-luna`（完整路径 B 一次通过、全程 0 工具失败）与 SCNet 免费 `SCNet-Max`（完成、8 条真实 PubMed、`llm_summaries_used=true`）与 SiliconFlow `zai-org/GLM-5.3-Flash`（完成、2 次工具失败后重试成功）。模型驱动必须保留参数 grounding、轮级降级与阶段护栏；换用其他模型需重新验证 |
| Galaxy 真实 FASTQ 上游运行 | 仓库不含凭据，clone 后默认 `CONFIG_REQUIRED`。本机已配置 `https://usegalaxy.org` 并验证连接（Galaxy 26.2）、导入双端/单端 v1.8 工作流、校验输入与工具版本；**真实 FASTQ 上传与远程执行仍未进行**，需用户上传数据、提供参考基因组/GTF 并单独授权。未用模拟记录冒充 |
| Salmon → tximport 等价转换 | **明确不支持**，未经验证不自动转换 |
| g:Profiler / Reactome / PubMed | 真实 API 调用已实现；网络不可用时如实降级，测试标记 `network` |
| SQLite FTS5 | 词法 BM25 检索，非语义向量检索；不要求 Chroma/Qdrant |
| 文献证据 stance | 关键词启发式，不是专家判定；只读取摘要 |
| 单细胞 RNA-seq / 其它组学 | 未实现 |
| 用户认证 / 多租户权限 | 当前为本地单用户工作台；项目级文件归属校验已实现 |
| 并发 | 单 worker 线程串行执行；无分布式调度 |

---

## 20. 面试演示要点

1. Workspace 提交自然语言任务 → Supervisor 接收。
2. Planner 生成结构化 Research Plan（Agent Trace 中可见 `parse_research_request` / `build_research_plan` 的真实 Observation）。
3. Data&QC 检查矩阵与实验设计（真实报告写入 `qc/`）。
4. `human_approval` 中断；确认后 `data_type_routing` 依据**观察结果**选择本地路径。
5. Workflow Agent 调用 `run_pydeseq2` → 真实 `deseq2_results.csv` / `analysis_metadata.json`（含 PyDESeq2 版本）；随后 `generate_rnaseq_plots`。
6. Evidence Agent 调用 GO/Reactome 与 PubMed，FTS5 排序，写入 `evidence_records`。
7. Reviewer 校验并给出 verdict 与局限性。
8. Report Generator 输出 Markdown/HTML/PDF，Results 页展示真实 PNG + 配套 CSV，Evidence 页展示 PMID 链接。
9. Trace 页完整展示 tool_call / observation / handoff / approval / 耗时。

**不展示预写 Prompt 或伪造执行记录；所有数字与事件均来自真实工具结果。**
