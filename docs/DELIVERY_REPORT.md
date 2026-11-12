# BioResearch Agent — 最终交付报告

生成时间：2026-11-12 · 开发目录：`F:\bioagent` · 目标分支：`hyyLab/bioagent@hy`

本报告只描述**实际实现并验证过**的内容。未执行、未配置或未验证的部分在第 10、11 节明确列出。

---

## 1. 项目整体架构

```
React 18 + TypeScript + Vite  ──/api──>  FastAPI 0.119 (Pydantic 2 / SQLAlchemy 2)
                                              │
                          SQLite 持久化任务队列 ──> 单 worker 线程
                                              │
                                              v
                          LangGraph 1.2 Supervisor (StateGraph + SqliteSaver)
                                              │
                ┌─────────────────────────────┼─────────────────────────────┐
                v                             v                             v
        5 个 ReAct 专业 Agent        39 个白名单确定性工具        统一 Storage Root
        (LLM / 确定性双策略)         (Pydantic 参数校验)        (文件 + SHA-256)
                │                             │                             │
                └──────────── EventRecorder ────┴───> SQLite 业务库（脱敏事件/结果/证据/报告）
```

外部服务：Galaxy REST API（BioBlend）、g:Profiler、Reactome AnalysisService、NCBI E-utilities。本地检索用 SQLite FTS5，不引入向量数据库。

运行栈：Python 3.12.3 / Node.js v24.14.0 / npm 11.9.0 / git 2.53.0，原生 Windows，无 WSL2 / Docker / Linux VM / Conda 独立环境。

---

## 2. Multi-Agent 设计

`Supervisor Agent + 5 个专业 Agent + 确定性报告服务`，通过 LangGraph 节点与工具白名单实现逻辑分工，不拆成微服务。

- 15 个图节点，含 3 个 `interrupt_before` 中断点。
- 条件边：信息不足 → 补充信息；QC 阻断 → 停止；审批拒绝 → 结束；数据类型 → FASTQ/Counts 路由；分析失败 → Supervisor 恢复；Reviewer fail → 停止出报告。
- 共享 `ResearchState`（TypedDict），大体积结果只保存文件引用与摘要，追加通道用 `operator.add` reducer。
- Agent 之间通过 `agent_handoff` 事件与 State 交接，结果经 `_harvest()` 从**真实工具 Observation** 折回 State。

---

## 3. ReAct 的实际实现方式

`backend/agents/react.py`：`决策 → 白名单工具调用 → Tool Result → Observation → 下一轮决策`。

- **LLM 策略**（本机已配置）：`ChatOpenAI.bind_tools(openai_schemas)`（已核对 langchain-openai 1.7.4 / langchain-core 1.8.0 / langgraph 1.2.20 的实际 API），模型返回 `tool_calls` 后由注册表真实执行；每轮把上一轮压缩、脱敏后的 Observation 作为新消息喂回模型，由模型决定继续或结束。事实参数由 `ground_tool_args()` 从 State/Observation 注入，`repeat_guard` / `finish_guard` 保证阶段必要工具不被跳过。
- **确定性策略**（未配置密钥时的默认）：仍真实调用工具，并**根据 Observation 分支**。例如 `inspect_count_matrix` 返回 `NOT_RAW_COUNTS` 时立即 `finish`，不会继续调用下游统计工具。该模式在事件与配置中标记 `model_driven=False`，不冒充模型驱动。
- 约束：System Prompt、专属工具白名单、Pydantic Tool Schema、最大轮数（3–6）、最大连续失败重试、终止条件、异常处理、工具级耗时记录。
- 禁止：Shell、任意 Python、任意 SQL、任意文件删除、未登记远程 API；注册表统一拦截并校验参数。

`Agent Execution Trace`：`agent_events` 表 + JSONL，事件类型 `agent_start / task_received / decision / tool_call / tool_result / observation / agent_handoff / human_approval / agent_completed / agent_failed`，含真实 `duration_ms`、脱敏输入/输出摘要。不保存模型内部思维链。

---

## 4. 各 Agent 的实际职责

| Agent | 实际做的事 |
| --- | --- |
| Supervisor | 接收任务、按阶段调度、按观察数据类型路由、QC 阻断时停止、失败恢复、状态同步 DB、取消处理 |
| Research Planner | 确定性意图抽取（目标/物种/实验类型/分组/比较方向/数据入口/分析任务/缺失信息/方法理由），Pydantic `ResearchPlan` 校验并持久化 |
| Data & QC | FASTQ gzip/记录结构检查、R1/R2 真实配对、samplesheet 校验、count matrix 类型判定（含 TPM/FPKM/Salmon 拒绝）、metadata 匹配、重复数/批次混杂/设计矩阵秩检查、三份报告合并 |
| Workflow Execution | 本地 PyDESeq2 + 7 类图表；或 Galaxy 连接/工作流校验/History/授权上传/幂等提交/状态查询/输出收集/取消/清理 |
| Biology & Evidence | g:Profiler GO + Reactome 富集、背景基因集、p 值与数据库版本；PubMed ESearch/EFetch、FTS5 BM25、引用验证、支持/反向证据分离 |
| Scientific Reviewer | 引擎元数据与输入哈希、统计列与阈值一致性、富集服务状态、引用有效性、审核 verdict 与局限性 |
| ReportGenerator | 非 Agent 的确定性服务，从真实结果文件生成 Markdown / HTML / PDF |

---

## 5. 集成的工具和 API（39 个）

| 类别 | 数量 | 说明 |
| --- | --- | --- |
| Planner | 2 | 意图解析、方案构建 |
| Data & QC | 7 | FASTQ / 矩阵 / metadata / 设计 / QC 报告 |
| Workflow | 15 | Galaxy 13 个 REST 适配器（BioBlend 1.9.0）+ `run_pydeseq2` + `generate_rnaseq_plots` |
| Evidence | 10 | g:Profiler、Reactome、NCBI E-utilities、SQLite FTS5 |
| Reviewer | 5 | 4 类校验 + 审核 |

- **PyDESeq2 0.5.4 实测 API**：`DeseqDataSet(counts=samples×genes, metadata, design="~condition", refit_cooks, min_replicates, quiet).deseq2()` → `DeseqStats(dds, contrast=[...], alpha=...).summary()` → `results_df`（`baseMean/log2FoldChange/lfcSE/stat/pvalue/padj`）；归一化数据在 `dds.layers["normed_counts"]`。报告明确写明 **不是 R/Bioconductor DESeq2**。
- **Galaxy**：不硬编码 UseGalaxy.eu；未配置返回 `CONFIG_REQUIRED`，**绝不模拟远程运行**；上传需 `RemoteTransfer` 授权记录，提交带幂等键，记录 history/invocation/dataset ID 与工作流版本。
- **g:Profiler / Reactome / PubMed**：真实 HTTP 调用，超时与重试；失败或零结果如实记录，不强行解释；不编造 PMID/DOI/年份。

---

## 6. 前后端功能

前端 7 个页面：Dashboard、Projects、Research Workspace（左右分栏）、Agent Trace（真实事件时间轴）、Analysis Results（7 个 Tab + 搜索/排序/分页/CSV 下载 + 真实 PNG 与配套 CSV）、Evidence Center（PMID/DOI/链接/摘要/证据立场/局限性）、Reports（Markdown 预览 + HTML/PDF 下载 + 参数 + 日志）。

后端 30 个路由：项目/数据集/任务 CRUD、审批/拒绝/取消/补充信息/上传授权、Agent roster/events/logs/SSE、results/evidence/report/table/file。长时间任务由 SQLite 队列 + worker 执行，接口不阻塞。

`npm run build` 通过（TS 严格模式），产物 `frontend/dist/`。

---

## 7. 数据库和存储结构

SQLite 业务表：`projects`、`datasets`、`research_tasks`、`agent_events`、`pipeline_runs`、`analysis_results`、`evidence_records`、`reports`、`approvals`、`remote_transfers`、`task_queue`。

独立 `checkpoints.db`（`SqliteSaver`，`thread_id = task_id`）。数据库只存相对 STORAGE_ROOT 的路径。

```
storage/projects/{project_id}/{datasets,tasks/{task_id}/{input,samplesheet,fastq,qc,counts,
  differential_expression,enrichment,literature,plots,reports,logs,manifest.json}}
```

上传分块 1 MiB + SHA-256；`resolve_under()` 防路径穿越；文件访问经项目归属校验；类型/大小白名单；事件脱敏。

---

## 8. 新增与修改的文件

```
requirements.txt  pyproject.toml  .env.example  .gitignore  README.md
backend/
  config.py  schemas.py  storage.py  events.py
  db/{__init__,database,models}.py
  agents/{constants,prompts,llm,state,react,graph}.py
  tools/{registry,planning,qc,deseq2,plots,enrichment,pubmed,galaxy,review}.py
  services/{tasks,report}.py
  api/main.py
frontend/
  package.json  vite.config.ts  tsconfig.json  index.html
  src/{main.tsx,App.tsx,api.ts,styles.css}
tests/
  conftest.py  test_qc.py  test_deseq2.py  test_react.py
  test_galaxy_adapter.py  test_enrichment_pubmed.py  test_api_e2e.py
  test_windows_paths.py  test_agent_evaluation.py  data/* (合成数据)
scripts/
  make_test_data.py  verify_external_apis.py  start.ps1  run_tests.ps1
docs/
  AGENT_EVALUATION.md  EXTERNAL_API_VERIFICATION.md  DELIVERY_REPORT.md
```

远端仓库原内容仅一个空 `README.md`，本次在该基础上新建全部代码，未破坏已有内容。

---

## 9. 真实测试结果

> 完整测试套件（`pytest -q`）：**56 passed，0 failed，0 skipped**（含 2 个真实外部 API 测试、1 个端到端路径 B 慢测试、10 个 Agent Evaluation 案例）。

| 验证项 | 结果 |
| --- | --- |
| 单元测试 + 集成测试（`-m "not slow"`） | 全部通过 |
| 端到端路径 B（`-m slow`） | 通过：checkpoint 在 `human_approval` 暂停 → 审批恢复 → 生成报告/结果/事件 |
| 真实 PyDESeq2 统计 | 400 基因 × 8 样本，25 个已知上调基因中 ≥20 个被正确检出且方向为正；记录 0.5.4 版本 |
| 7 类图表 | PNG 与配套数据 CSV 均真实生成 |
| 12 类数据质量场景 | TPM/FPKM/Salmon/重复 ID/缺失/负值/非整数/空文件/损坏文件/重复不足/批次混杂/样本不匹配 均被正确识别 |
| ReAct | 真实工具调用、Observation 进入下一轮、阻断后停止、白名单与轮数上限 |
| Galaxy 适配器 | 真实连接（Galaxy 26.2）、2 个工作流导入、双端/单端工作流校验、输入清单核验、授权门禁、幂等、history 输出兜底（Mock）；**真实 FASTQ 上传与远程运行未验证** |
| LLM 模型驱动端到端 | ChatAnywhere `gpt-6-luna`：5 个 Agent 全部 `llm_tool_calling`、全程 0 工具失败、Reviewer `pass` 0 issues、28 个结果文件、8 条真实 PubMed 记录；SiliconFlow `zai-org/GLM-5.3-Flash`：完成、2 次工具失败后重试成功、14 条 PubMed 记录 |
| 外部 API 实测 | `docs/EXTERNAL_API_VERIFICATION.md`：g:Profiler 返回 197 个真实 GO term、Reactome 10 条通路、PubMed ESearch 3 个真实 PMID、EFetch 3 条记录 |
| Agent Evaluation | 10 个案例全部通过，见 `docs/AGENT_EVALUATION.md` |
| Windows 兼容性 | 相对路径解析、防穿越、无 Linux 专用依赖、SQLite 原生可用 |
| 前端 | `tsc -b && vite build` 通过 |

**实际端到端演示**（`python scripts/run_demo.py`，经真实 FastAPI 接口 + 持久化 Worker 队列 + `human_approval` 中断/恢复 + 真实外部服务）：

```
Runtime: llm_configured=False, galaxy=CONFIG_REQUIRED, tools=39
Research plan awaiting approval:
  goal=Identify differentially expressed genes and affected biological pathways...
  organism=Homo sapiens data=COUNT_MATRIX  comparison=Control → Treated
Final status: completed
Engine: PyDESeq2 0.5.4 (Python re-implementation of DESeq2; NOT R/Bioconductor DESeq2)
Genes tested: 400, significant: 40
PubMed evidence records: 5
Reports: ['markdown', 'html', 'pdf']
```

从运行中查询到的真实产物：31 个结果 artifact、117 条 Agent 事件（9 种事件类型：agent_start/task_received/decision/tool_call/tool_result/observation/agent_handoff/human_approval/agent_completed）、Reactome 50 条真实通路、5 条真实 PubMed 记录（例：PMID 43011309，DOI `10.3389/fimmu.2026.1954491`，2026）、Reviewer 结论 `pass_with_warnings`、报告含 PMID 与 Limitations 章节。

该次演示中 **g:Profiler 服务返回 success 但 0 条显著 GO term**（合成背景基因集中含无法映射的占位 ID）；系统按服务分别记录 `per_service.no_significant_terms=true`，报告中明确写出，**没有强行解释**。Reactome 与 PubMed 均返回真实记录。

外部 API 验证脚本实际运行输出（本机真实 HTTP 调用）：

```
[OK] g:Profiler GO: 197 real GO terms returned
[OK] Reactome: 10 pathways
[OK] PubMed ESearch: 3 real PMIDs: 42973320, 42928156, 42753428
[OK] PubMed EFetch: 3 records
```

路径 A（FASTQ → Galaxy → counts → PyDESeq2 → …）在代码与 Mock 适配器层面完成，但**未做真实远程执行**（见第 10 节）。

### Galaxy 配置与实测记录（2026-11-12）

| 项 | 值 / 真实结果 |
| --- | --- |
| 服务 | `https://usegalaxy.org`，Galaxy **26.2**，账号 `hyy_dc`（`usegalaxy.eu` 用同一 key 返回 401） |
| 连接 | `check_galaxy_connection` → `success`；BioBlend `get_config` / `whoami` 均成功 |
| 工作流 | 从公开工作流导入 2 个到账号：`3927b0da8b936567`（Paired-End v1.8，主）、`800e4b46ce62a9ad`（Single-End v1.8） |
| 上游工具 | fastp 1.4.0+galaxy0、RNA STAR 2.7.11b+galaxy1、featureCounts 2.1.1+galaxy1、MultiQC 1.35+galaxy5，共 30 步 |
| 校验 | `validate_galaxy_workflow` 双端/单端均 `success`；记录 workflow version=1、inputs 与 tool_versions。工作流未声明 `workflow_outputs`，已实现从 invocation history 内容兜底收集 |
| 输入核验 | `invoke_rnaseq_workflow` 在无 inputs 时返回 `CONFIG_REQUIRED`，列出 10 个真实缺失输入（FASTQ collection、adapter、参考基因组、GTF、strandedness 等），**未提交任何远程作业** |
| 配置存放 | 本地 `.env`（git 忽略），仓库不含凭据 |
| 未执行 | 原始 FASTQ 上传、invocation 提交、状态轮询、结果下载、取消与清理；需要真实数据、参考资源以及用户在界面上的单独授权 |

### LLM 配置与实测记录（2026-11-12）

| 项 | 真实结果 |
| --- | --- |
| 端点 / 模型 | 当前：ChatAnywhere `https://api.chatanywhere.tech/v1` + `gpt-6-luna`（OpenAI 兼容）。此前测过 SiliconFlow `https://api.siliconflow.cn/v1` + `zai-org/GLM-5.3-Flash` 与 `XingChenAGI/Xing4.0-29B`。密钥写入本地 `.env`，不入库 |
| 能力验证 | `ChatOpenAI.bind_tools` 返回真实 `tool_calls`；Planner ReAct 2 轮完成、参数全部合法、模型主动 finish |
| 换模型对比 | `gpt-6-luna`（ChatAnywhere）：完整路径 B 一次通过、全程 0 工具失败、Reviewer 0 issues，表现最好。`SCNet-Max`（SCNet 免费档）：完成、8 条真实 PubMed、`llm_summaries_used=true`；同平台另 31 个模型需付费（402）。`zai-org/GLM-5.3-Flash`（SiliconFlow）：完成，2 次工具失败后模型自行重试成功。`XingChenAGI/Xing4.0-29B`：端点不稳定且统计失败后乱选工具，停在 `needs_attention`。NVIDIA 免费端点：`mistral-large-4` 失败、`deepseek-v4.1-flash` TLS 随机断连、`kimi-k2.6` 404 |
| 发现的问题 | 模型会编造事实参数（dataset ID 当 artifact 路径、把 `user_confirmed_raw_counts` 翻成 false、丢掉真实分组、虚构 `deg_up` 文件）、重复调用已成功工具、在 Evidence 阶段第一轮直接返回纯文本而不调任何工具 |
| 修复 | `ground_tool_args()` 从真实 State/Observation 注入事实参数，结果文件类参数无条件以真实产物为准（模型编造的看似合理的相对路径也会被替换）；`repeat_guard` / `finish_guard` 让确定性策略接管；单轮模型调用失败降级为规则决策并记录 `degraded_rounds`（全部降级时不再标记 model-driven）；`recover()` 不再自动 resume 人工确认中断点；QC blocked 只看最终结论；`audit_report` 清除模型编造的报告路径；SDK 层 `max_retries=2` |
| 完整路径 B | `completed`：130 个事件、32 个结果文件、400 基因 / 40 显著、14 条真实 PubMed 记录、3 种报告、Reviewer `pass`、无执行错误 |
| 事件标记 | 5 个 Agent 的 `agent_start.policy=llm_tool_calling`、`agent_completed.model_driven=true`；`grounded_corrections` 逐 Agent 记录，可在 Trace 中查看 |
| 文献摘要 | `llm_summaries_used=true`：摘要由模型基于真实 PubMed 摘要生成（≤2 句，不声称全文或因果） |
| 语义边界 | 模型决定工具选择、顺序与终止时机；事实参数、阶段必要工具、统计结果与引用由确定性代码保证。不是「模型全自动」 |

---

## 10. 尚未配置或尚未验证的功能

| 项 | 状态 |
| --- | --- |
| LLM 真实 model tool calling | **已在 SiliconFlow `zai-org/GLM-5.3-Flash` 实跑验证**：真实 `bind_tools` + 完整路径 B 闭环。换用其他模型需重新验证，且必须保留参数 grounding 与阶段护栏；默认确定性策略在未配置密钥时明确标记 `model_driven=False` |
| Galaxy 真实 FASTQ 上游 | 连接、工作流列表、工作流定义校验已在真实 `usegalaxy.org` 验证；**真实上传 / invocation 提交 / 状态轮询 / 结果下载 / 取消 / 清理仍未执行**（无真实 FASTQ 数据、无上传授权、缺参考基因组/GTF）。这些步骤不会用 Mock 结果冒充 |
| Salmon → tximport 等价转换 | 明确不支持并拒绝自动转换 |
| 文献证据 stance | 关键词启发式，非专家判定；只读取摘要，不声称全文 |
| Reactome 数据库版本 | 本次真实响应中 `reactomeVersion` 字段为空，工具会如实记录空值；其它元数据（analysis token、pathway pValue/fdr）正常 |
| 单细胞 / 其它组学、用户认证、多租户、分布式并发 | 未实现 |
| PDF 报告 | reportlab 生成已实现；PDF 版面为简化纯文本排版 |

**没有把任何未执行的功能描述为已完成**；所有失败/未配置在报告与前端均显示为 `CONFIG_REQUIRED`、`failed` 或 `partial`。

---

## 11. 当前环境限制

- 开发沙盒为 Windows 原生 Python 3.12.3（Anaconda 附带的解释器，但项目只用标准 `venv`，未创建 Conda 环境）。
- 网络对 PyPI / npm / GitHub API / PubMed / g:Profiler / Reactome 均可达（HTTP 200）。
- LLM、Galaxy key 均已写入本地 `.env`（git 忽略、不入库），NCBI_EMAIL 仍未设置（测试中使用占位邮箱；生产请按 NCBI 政策填写真实邮箱）。
- 单个 worker 线程串行执行任务；SQLite WAL 模式。
- 合成测试数据固定随机种子，**只能用于程序验证，不能作为生物学结论**。

---

## 12. Windows 11 原生迁移步骤

1. 安装 Python 3.12+ 与 Node.js LTS；`python -m venv .venv` + `pip install -r requirements.txt` + `npm install`。
2. 复制整个项目目录到目标盘；配置 `.env`（`STORAGE_ROOT`、`DATABASE_URL`、`CHECKPOINT_DB` 可以是绝对路径，相对路径按项目根解析）。
3. 复制 `storage/app.db` 与 `storage/checkpoints.db`（先停服务/WAL checkpoint）；库内只存相对路径，换盘无需改记录。
4. 配置 `LLM_BASE_URL / LLM_API_KEY / LLM_MODEL`（可选）；`GALAXY_URL / GALAXY_API_KEY / GALAXY_WORKFLOW_ID / GALAXY_SINGLE_END_WORKFLOW_ID`（可选，工作流需先导入账号）；`NCBI_EMAIL / NCBI_API_KEY`（建议）。
5. 检查：`GET /api/config`、`GET /api/health`、`python -c "import pydeseq2;print(pydeseq2.__version__)"`、`python scripts/verify_external_apis.py`、Galaxy `check_galaxy_connection` 工具。
6. 全部核心逻辑使用 `pathlib`、相对存储路径、`shell=False` 的外部程序调用约定；不需要 WSL2 / Docker Desktop / Linux VM / Conda。

详细说明见 `README.md` 第 16 节。

---

## 13. 完整启动命令

```powershell
cd F:\bioagent
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe scripts\make_test_data.py
cd frontend; npm install; npm run build; cd ..

# 启动（或运行 .\scripts\start.ps1 一键启动）
.\.venv\Scripts\python.exe -m uvicorn backend.api.main:app --host 127.0.0.1 --port 8000
# 另一个终端
cd F:\bioagent\frontend; npm run dev

# 测试
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts\verify_external_apis.py
```

浏览器打开 `http://localhost:5173`。演示：创建项目 → 上传 `tests/data/raw_counts.csv`（COUNT_MATRIX）与 `tests/data/metadata.csv`（METADATA）→ Workspace 提交任务 → 在 `awaiting_plan_approval` 时确认 → 查看 Trace / Results / Evidence / Reports。
