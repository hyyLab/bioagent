# BioResearch Agent 项目开发指导手册（从零到完整交付）

> 适用对象：拿到空目录、要独立把本项目从零实现到可交付的开发者。
> 使用方式：**严格按步骤顺序执行**，每一步都给出了前置条件、操作内容、验证方法、预期结果与完成标准。未通过完成标准不要进入下一步。
> 环境基线：Windows 11 原生 + Python 3.12+ + Node.js LTS。不需要 Docker / WSL2 / Conda / Linux 虚拟机。
> 本手册中的路径以 `F:\bioagent` 为例，换成自己的根目录即可。所有命令为 PowerShell。

---

## 0. 项目目标与范围

### 0.1 目标

构建一个 **ReAct + LangGraph 多智能体的 RNA-seq 科研工作台**：用户上传表达矩阵与样本元数据，系统自动完成「研究方案制定 → 数据质检 → 差异表达分析 → 通路富集 → 文献检索 → 科学审核 → 生成报告」的完整闭环，全过程可追溯、可复现、关键节点必须人工确认。

### 0.2 范围内（必须交付）

| 能力 | 交付标准 |
| --- | --- |
| 39 个白名单确定性工具 | 参数经 Pydantic 校验；真实调用 PyDESeq2 / g:Profiler / Reactome / PubMed / Galaxy，不返回模拟数据 |
| 5 个 ReAct 专业 Agent | 真实执行「决策 → 工具调用 → Observation → 下一轮决策」，Observation 影响后续分支 |
| LangGraph Supervisor 状态机 | 15 个节点、3 个 `interrupt_before` 人工中断（补充信息 / 计划审批 / 上传授权），SQLite checkpoint 可暂停恢复 |
| 双决策策略 | 有 LLM key 走模型 tool calling；无 key 走确定性策略，并在 Trace / 配置中明确标记 `model_driven=False` |
| 参数 grounding 与护栏 | 事实参数（数据集 ID、artifact 路径、分组、阈值）从真实 State/Observation 注入；重复调用、提前结束、单轮模型失败均有接管机制 |
| 持久化任务队列 | SQLite 队列 + 单 worker，进程重启后可恢复，不依赖 Redis |
| 报告与结果 | Markdown / HTML / PDF 三种报告、统计结果表格、7 类图表、真实 PubMed 引用 |
| 前端工作台 | 7 个页面（总览 / 项目 / 工作台 / Trace / 结果 / 证据 / 报告），事件流可查 |
| 测试与文档 | 全套 pytest（目标 60 项）、README、交付报告、外部 API 验证记录 |

### 0.3 范围外（明确不做，避免误判为缺陷）

- 不使用模拟/伪造的统计结果、PMID、图表或 Galaxy 执行记录冒充真实运行。
- 不实现无授权的原始 FASTQ 外传；Galaxy 未配置时状态为 `CONFIG_REQUIRED`，不假装已运行。
- 不依赖 GPU、分布式计算、消息队列中间件、容器编排。
- 合成测试数据仅用于程序验证，**不得作为生物学结论**。

### 0.4 三条设计红线

1. **事实与决策分离**：统计结果、引用、文件路径一律来自确定性工具；模型只决定调用哪个工具、顺序与终止意图。
2. **可追溯**：每个 Agent 的决策、工具参数、Observation、grounding 修正都必须落 Trace，且密钥必须脱敏。
3. **不冒充**：任何降级/兜底都要有事件标记，报告里如实说明。

---

## 1. 环境搭建与依赖安装

### 步骤 1：准备运行环境

- **前置条件**：Windows 11，具备管理员权限可安装 Python / Node.js；磁盘剩余 ≥ 5 GB。
- **操作**：
  ```powershell
  python --version          # 必须 >= 3.12
  node --version            # LTS 即可
  git --version
  cd F:\bioagent
  python -m venv .venv
  .\.venv\Scripts\python.exe -m pip install -r requirements.txt
  Copy-Item .env.example .env
  cd frontend
  npm install
  npm run build
  ```
- **验证与预期结果**：
  ```powershell
  .\.venv\Scripts\python.exe -c "import fastapi, sqlalchemy, pydantic, langgraph, pydeseq2; import pydeseq2; print(pydeseq2.__version__)"
  ```
  预期打印 `0.5.4`（或 ≥ 0.5.0），无 ImportError；`npm run build` 输出 `✓ built in ...`，生成 `frontend/dist/`。
- **完成标准**：`.venv/` 与 `frontend/node_modules/` 存在；`.env` 存在且**已被 `.gitignore` 排除**（`git check-ignore -v .env` 有输出）；前端构建产物存在。

> Python < 3.12 时请升级官方 Python，不要切 Conda/WSL2 —— PyDESeq2 官方要求 ≥ 3.12。

### 步骤 2：配置与最小可运行检查

- **前置条件**：步骤 1 完成。
- **操作**：编辑 `.env`，至少确认：
  ```
  APP_HOST=127.0.0.1
  APP_PORT=8000
  APP_CORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173
  DATABASE_URL=sqlite:///./storage/app.db
  CHECKPOINT_DB=./storage/checkpoints.db
  STORAGE_ROOT=./storage
  LLM_API_KEY=                 # 先留空：用确定性策略跑基线
  ```
  生成测试数据夹具：
  ```powershell
  .\.venv\Scripts\python.exe scripts\make_test_data.py
  ```
- **验证与预期结果**：`tests/data/` 下出现 `raw_counts.csv`、`metadata.csv`、`tpm_matrix.csv` 等 19 个夹具；`.env` 中所有 key 为空或占位符时，`GET /api/config` 应返回 `llm_configured=false`。
- **完成标准**：配置集中在一个 `.env`；任何源码里都没有硬编码密钥；测试数据生成脚本可重复执行且结果稳定（固定随机种子）。

---

## 2. 项目结构与目录说明

### 2.1 目标目录树（与当前仓库一致）

```
F:\bioagent/
├─ .env / .env.example / .gitignore / requirements.txt / pyproject.toml / README.md
├─ backend/
│  ├─ config.py          # pydantic-settings 集中配置
│  ├─ schemas.py         # 共享 Pydantic 契约
│  ├─ storage.py         # 防穿越文件存储 + SHA-256
│  ├─ events.py          # Agent Trace（DB + JSONL + 脱敏）
│  ├─ db/                # models.py（11 表）/ database.py / __init__.py
│  ├─ tools/             # registry.py + 8 个领域模块 = 39 个工具
│  ├─ agents/            # constants / prompts / state / llm / react / graph
│  ├─ services/          # tasks.py（持久队列 + worker）/ report.py
│  └─ api/main.py        # 26 个 REST 端点 + SSE
├─ frontend/
│  ├─ package.json / vite.config.ts / tsconfig.json / index.html
│  └─ src/               # api.ts / App.tsx / styles.css / main.tsx
├─ tests/                # conftest.py + 9 个 test_*.py + data/ 夹具
├─ scripts/              # make_test_data / run_demo / verify_external_apis 等
└─ docs/                 # DELIVERY_REPORT / EXTERNAL_API_VERIFICATION / 本手册
```

**不入库**：`storage/`（SQLite、checkpoint、上传文件、报告）、`.venv/`、`frontend/node_modules/`、`frontend/dist/`、`.build/`、`__pycache__/`。

### 2.2 依赖方向（写代码自底向上）

```
config → db/models + storage + events → schemas → tools/registry → tools/*
→ agents/{state,constants,prompts} → agents/react → agents/graph
→ services/tasks → api/main → frontend
```

**规则**：上层可以 import 下层，下层不得 import 上层。新增模块前先确认它属于哪一层。

---

## 3. 核心功能模块的逐步实现顺序

> 每一步统一格式：**前置条件 → 操作 → 验证与预期结果 → 完成标准**。

### 步骤 3：数据契约层（`schemas.py`）

- **前置**：步骤 2。
- **操作**：定义共享 Pydantic 模型：`ToolResult`（`ok / data / error / artifact / status`）、研究方案、比较组、审核结论、分析元数据等。所有工具、API、前端都以这些字段为准。
- **验证**：`python -c "from backend.schemas import ToolResult; print(ToolResult(ok=True).model_dump())"`；非法值应抛 `ValidationError`。
- **预期结果**：字段命名在工具返回、DB JSON 列、API 响应、前端展示中完全一致。
- **完成标准**：契约文件不含任何业务逻辑；所有后续模块 import 它而非各自定义同名字段。

### 步骤 4：数据底座（`db/`、`storage.py`、`events.py`、`config.py`）

- **前置**：步骤 3。
- **操作**：
  1. `config.py`：用 `pydantic-settings` 的 `BaseSettings` 读取 `.env`，相对路径一律相对**项目根目录**解析（`Path.as_posix()` 生成 SQLite URL）。
  2. `db/models.py`：11 张表（Project、Dataset、ResearchTask、AgentEvent、Approval、TaskQueue、PipelineRun、AnalysisResult、EvidenceRecord、RemoteTransfer、Report），JSON 列存结构化结果。
  3. `db/database.py`：engine、`SessionLocal`、`init_db`、`session_scope`。
  4. `storage.py`：`safe_component()` 防路径穿越、文件落盘 + SHA-256、artifact 相对路径读写。
  5. `events.py`：`EventRecorder`，同时写 DB 与 `logs/agent_events.jsonl`，**写之前对密钥做脱敏**。
- **验证**：调用 `init_db()` 后 `storage/app.db` 生成且表齐全；写入一个含 `sk-xxxx` 的事件，检查 JSONL 里该串被替换为脱敏标记；尝试 `../` 越权路径应被拒绝。
- **预期结果**：DB 里只存相对路径（换盘迁移无需改记录）；Trace 不泄露密钥。
- **完成标准**：能独立建库、存文件、写事件；`tests/test_windows_paths.py` 同类用例通过。

### 步骤 5：测试隔离与夹具（`tests/conftest.py`）

- **前置**：步骤 4。
- **操作**：在 conftest 里用 `tempfile` 为每个测试创建独立的 `STORAGE_ROOT` / `DATABASE_URL` / `CHECKPOINT_DB`，并把 `LLM_API_KEY` 强制置空（保证测试走确定性策略、不打真实外部服务）。补齐 `tests/data/` 的"坏数据"夹具：空文件、损坏文件、重复基因、非整数、TPM/FPKM、缺失分组、批次混杂、重复不足、unmatched metadata。
- **验证**：`.\.venv\Scripts\python.exe -m pytest -q` 运行后，`storage/app.db` 的修改时间**不变**（没碰开发数据）。
- **预期结果**：测试可重复、并行不互相污染。
- **完成标准**：任何测试都不得写入开发库；这一步必须先于业务测试完成。

### 步骤 6：工具注册框架（`tools/registry.py`）

- **前置**：步骤 4、5。
- **操作**：实现 `@registry.register(name, description, ArgsModel, allowed_agents)`：按名注册、Pydantic 校验参数、统一包装成 `ToolResult`、记录耗时与事件、导出 OpenAI function schema（`openai_schemas(agent)`）。同时定义 `ToolContext`（task_id / project_id / db / recorder）。
- **验证**：注册一个 dummy 工具，传错误类型参数应返回 `ok=false` 且不执行函数体；`openai_schemas()` 输出符合 `{"type":"function","function":{...}}`。
- **预期结果**：所有工具只有一个入口，越权工具名无法调用。
- **完成标准**：白名单之外的工具名抛错；每个工具调用都留下 Trace 记录。

### 步骤 7：按数据流实现 39 个工具

- **前置**：步骤 6。
- **操作**：按数据流向逐个文件实现，并在 `tools/__init__.py` 里一次性导入注册：
  1. `planning.py`：解析用户请求、生成研究方案、请求补充信息。
  2. `qc.py`：FASTQ 检查与配对、samplesheet、计数矩阵检查（区分 RAW_COUNTS / TPM / FPKM / salmon）、样本元数据匹配、实验设计检查（重复数、混杂、秩）、QC 报告汇总。
  3. `deseq2.py`：调用**真实 PyDESeq2 0.5.x**，产出 full results、significant genes、analysis_metadata（记录引擎名与版本，声明是 Python 重实现而非 R DESeq2）、幂等。
  4. `plots.py`：7 类图表 + 配套 CSV。
  5. `enrichment.py`：g:Profiler 基因 ID 映射、GO 富集、Reactome、结果比较与汇总。
  6. `pubmed.py`：E-utilities 检索 / 详情、SQLite FTS5 BM25 相关摘要筛选、引用校验、证据汇总、模型摘要（可选，失败时如实标记未使用）。
  7. `review.py`：分析元数据校验、统计结果校验、富集结果校验、引用校验、`audit_report` 汇总 verdict。
  8. `galaxy.py`（**最后做**，依赖外部服务）：连接检查、工作流校验、授权门禁、调用序列；未配置时返回 `CONFIG_REQUIRED`，绝不伪造远程运行。
- **验证**：`pytest -q tests/test_qc.py tests/test_deseq2.py tests/test_enrichment_pubmed.py`。用坏数据夹具验证：TPM/FPKM/非整数/重复基因/缺失分组都应被**阻断**而非继续统计；真实 PyDESeq2 对 400 基因 × 8 样本矩阵应检出约 40 个显著基因（25 上调 / 15 下调为种子数据）。
- **预期结果**：整层工具**不需要任何 LLM** 即可全部跑通；每个工具返回真实结果或明确失败原因。
- **完成标准**：39 个工具全部注册；所有工具单测通过；没有一个工具返回硬编码/模拟的"分析结果"。

### 步骤 8：Agent 静态定义（`agents/constants.py`、`state.py`、`prompts.py`）

- **前置**：步骤 7。
- **操作**：定义 5 个 Agent 标识（Supervisor / Planner / DataQC / Workflow / Evidence / Reviewer 中的专业 Agent）、阶段常量；用 `TypedDict` + `Annotated` reducer 定义 `ResearchState`（`user_request / research_plan / qc_report / analysis_results / literature_evidence / review_result / report_path / approval_status / agent_events / execution_errors …`）；写各 Agent 的 system prompt，明确工具白名单与"不得编造事实参数"的约束。
- **验证**：`initial_state()` 生成的字典包含所有必要键；reducer 追加列表时不覆盖历史。
- **预期结果**：状态结构能穿过 checkpoint 序列化（SQLite）。
- **完成标准**：状态字段在 graph / API / 前端之间无歧义。

### 步骤 9：ReAct 循环（先只做确定性策略）

- **前置**：步骤 8。
- **操作**：在 `agents/react.py` 实现 `ReActRunner`：`decision → 白名单工具 → observation → 下一轮 decision`；轮数上限（Planner 3、QC 6、Workflow 6、Evidence 5、Reviewer 5）、连续失败上限、Observation 压缩与脱敏后再喂回策略。先实现 `DeterministicPolicy`：按阶段和上一轮真实 Observation 分支（例如 QC 观察到 `NOT_RAW_COUNTS` 立即 `finish`，绝不继续 `run_pydeseq2`）。
- **验证**：`pytest -q tests/test_react.py`；手工构造一个 blocked Observation，确认下一轮是 `finish` 而非下游工具。
- **预期结果**：`model_driven=False`，事件与结果中明确标记；完整路径 B 在此阶段就应能产出报告。
- **完成标准**：**在没有 LLM 的情况下端到端跑通**——这是后面所有 LLM 护栏的判断基线，不可跳过。

### 步骤 10：LangGraph Supervisor 状态机（`agents/graph.py`）

- **前置**：步骤 9 的确定性全链路通过。
- **操作**：构建 15 个节点的 `StateGraph`：supervisor → planner → data_qc → workflow_counts / workflow_fastq → evidence_enrichment → evidence_literature → reviewer → report → finish；加入条件路由（按数据类型、QC 结论、审批状态分支）；配置 `interrupt_before=["await_user_input","human_approval","upload_authorization"]`；用 `SqliteSaver` 持久化 checkpoint；`resume()` 用 `update_state(..., as_node=对应中断节点)` 避免重算路由跳过节点。
- **验证**：`pytest -q -m slow`（端到端路径 B）；中断后查 checkpoint 的 `next` 节点正确；审批恢复后能从断点继续，不重跑已完成的统计。
- **预期结果**：3 个中断都能暂停/恢复；重启进程后 `recover()` 只恢复 `queued/running` 任务，**不自动 resume 等待人工确认的任务**。
- **完成标准**：checkpoint 可暂停、可恢复、重启不丢状态、不绕过人工门禁。

### 步骤 11：服务层（`services/tasks.py`、`services/report.py`）

- **前置**：步骤 10。
- **操作**：实现 SQLite 持久队列（`TaskQueue` 表）+ 单 worker 线程；`enqueue / start / resume / approve / reject / cancel / provide_input / authorize_upload`，用幂等键防重复入队；启动时的 `recover()`；`report.py` 用真实结果生成 Markdown / HTML / PDF。
- **验证**：提交任务 → 观察 DB 队列状态 `pending → running → done`；人工审批接口调用后状态回到 `running`；杀掉后端再重启，任务能从断点恢复。
- **预期结果**：无 Redis/RabbitMQ，重启安全；审批记录落 `Approval` 表。
- **完成标准**：`scripts/run_demo.py` 能自动完成「建项目 → 上传 → 提交 → 审批 → 等待 → 打印真实结果摘要」。

### 步骤 12：REST API（`api/main.py`）

- **前置**：步骤 11。
- **操作**：实现 26 个端点，至少包含：`/api/health`、`/api/config`、项目/数据集/任务的 CRUD、任务审批与补充信息、`/events`（含 SSE `/events/stream`）、`/results`、`/evidence`、`/report`、文件下载与表格查询。配置 CORS 白名单；启动时 `init_db()` + worker `start()` + `recover()`；生产模式下静态挂载 `frontend/dist`。
- **验证**：
  ```powershell
  .\.venv\Scripts\python.exe -m uvicorn backend.api.main:app --host 127.0.0.1 --port 8000
  ```
  另开终端：`Invoke-RestMethod http://127.0.0.1:8000/api/health` 返回 200；浏览器打开 `http://127.0.0.1:8000/docs` 能看到 Swagger；`pytest -q tests/test_api_e2e.py` 通过。
- **预期结果**：所有端点路径统一以 `/api` 开头（前端只请求 `/api/...`，Vite 代理到 8000）。
- **完成标准**：端到端 demo 通过 API 完成闭环，报告文件真实落盘。

### 步骤 13：LLM 接入（可插拔，最后加）

- **前置**：步骤 12 全绿；已有一个支持 tool calling 的 OpenAI 兼容端点。
- **操作**：
  1. `agents/llm.py`：`build_chat_model()` 无 key 时返回 `None`；`bind_tools()`、`extract_tool_calls()`、可选的 `llm_text()`。
  2. `react.py` 增加 `LLMPolicy`，用真实工具 schema 让模型决定工具与顺序；每轮把压缩后的 Observation 喂回。
  3. **加 `ground_tool_args()`**：数据集 ID、artifact 路径、声明数据类型、分组、阈值、解析后的方案等事实参数一律从共享 State / 真实 Observation 注入，模型编造值（哪怕是看似合理的相对路径）必须被覆盖，修正写入 `grounded_corrections`。
  4. **加护栏**：`repeat_guard`（重复调用成功工具时规则策略接管）、`finish_guard`（阶段未完成时规则策略继续）、轮级降级（单轮模型调用失败时降级，记录 `degraded_rounds`；全部降级则 `model_driven=False`）。
  5. `.env` 填 `LLM_BASE_URL / LLM_API_KEY / LLM_MODEL`（密钥只放 `.env`）。
- **验证**：Planner 冒烟（2 轮内产出 Control→Treated 方案）；完整 demo；检查每个 Agent 的 `agent_start.policy=llm_tool_calling`、`agent_completed.model_driven=true`、无 `degraded_rounds` 异常膨胀；断开网络重跑，确认降级被如实记录而非静默伪装。
- **预期结果**：`completed` + Reviewer `pass` + 真实 PubMed 记录 + 3 种报告；失败时不污染结果产物。
- **完成标准**：能明确区分「模型驱动」「规则接管」「完全降级」三种状态，且 Trace 可举证。

### 步骤 14：前端工作台

- **前置**：步骤 12 的 API 可用。
- **操作**：Vite + React 18 + TS 脚手架；`api.ts` 统一 `BASE='/api'` 的 `get/post/upload/del/downloadCsv/fileUrl`；`App.tsx` 实现 7 个页面与顶部项目/任务 Picker（自定义下拉 + 自动选中最新任务）；`styles.css` 全中文界面，工具名/状态值/基因符号等真实数据保持英文。
- **验证**：`npm run build` 通过；`npm run dev` 后打开 `http://localhost:5173`，手工走一遍：创建项目 → 上传 → 提交 → 审批 → 查看 Trace / Results / Evidence / Reports；**所有请求路径都只有一层 `/api`**（浏览器 Network 面板确认无 404）。
- **预期结果**：顶栏下拉可选中，页面自动定位到最新项目/任务，报告能下载。
- **完成标准**：无双前缀 404、无不可交互控件；刷新后仍能自动选中。

### 步骤 15：加固、文档与交付

- **前置**：步骤 14。
- **操作**：补全 `tests/`（目标 60 项）、`docs/DELIVERY_REPORT.md`、`docs/EXTERNAL_API_VERIFICATION.md`、本手册、`README.md`；运行 `scripts/verify_external_apis.py` 核验外部服务；核对 `.gitignore` 覆盖 `.env / storage / .venv / node_modules / dist`。
- **验证**：`pytest -q` 全绿；`git status` 中无密钥文件；`GET /api/config` 如实反映 LLM/Galaxy 配置。
- **预期结果**：60 项测试通过（含端到端路径 B）；文档记录真实已验证内容与未验证项。
- **完成标准**：**已知限制表**里如实列出尚未验证的功能（如真实 FASTQ 远程运行），不夸大交付范围。

---

## 4. 测试与调试流程

### 4.1 测试分层与命令

```powershell
cd F:\bioagent
.\.venv\Scripts\python.exe -m pytest -q                    # 全部（目标 60 passed）
.\.venv\Scripts\python.exe -m pytest -q -m "not slow"     # 单元/集成（约 59 项）
.\.venv\Scripts\python.exe -m pytest -q -m slow           # 端到端路径 B
.\.venv\Scripts\python.exe -m pytest -q -m network        # 真实外部 API（不可用时 skip）
.\.venv\Scripts\python.exe scripts\verify_external_apis.py
```

| 层次 | 覆盖 | 关键断言 |
| --- | --- | --- |
| 工具单测 | QC / PyDESeq2 / 富集 / PubMed / Galaxy 适配器 | 坏数据被阻断；真实引擎版本被记录；幂等 |
| Agent 单测 | ReAct、Observation 分支、白名单、轮数上限、grounding | 失败 Observation 改变下一轮决策 |
| 端到端 | 路径 B 完整闭环 | checkpoint 暂停/恢复、审批、报告/结果/事件真实产生 |
| 外部 API | 标记 `network` | 服务不可用时 skip，**不伪造结果** |

### 4.2 调试入口（按排查顺序）

1. `GET /api/health` → 服务存活；`GET /api/config` → LLM/Galaxy 是否配置。
2. `GET /api/tasks/{id}` → 看 `task_status / checkpoint.pipeline_status / execution_errors / review_result.verdict`。
3. `GET /api/tasks/{id}/events?limit=500` → 逐条看 `decision / tool_call / tool_result / observation / agent_completed`；关注 `output_summary.action` 的 `finish_guard / repeat_guard / llm_error_fallback` 与 `grounded_corrections / degraded_rounds`。
4. `storage/projects/<prj>/tasks/<task>/logs/agent_events.jsonl` → 本地原始 Trace。
5. 后端 `.build/backend*.err` 或服务终端日志 → `logger.warning("Model round ... degrading to rule policy")` 等。
6. PyCharm 断点建议：`ReActRunner.run`、`ground_tool_args`、`data_qc_node`、`route_after_qc`、`execute_resume`。

### 4.3 一次性端到端回归

```powershell
.\.venv\Scripts\python.exe scripts\run_demo.py
```

预期输出：`Final status: completed`、`Engine: PyDESeq2 0.5.4`、显著基因数 > 0、PubMed 记录数 > 0、`Reports: ['markdown','html','pdf']`。脚本会自动完成人工审批。

---

## 5. 构建与部署步骤

### 5.1 本地开发模式

```powershell
# 终端 1
cd F:\bioagent
.\.venv\Scripts\python.exe -m uvicorn backend.api.main:app --host 127.0.0.1 --port 8000
# 终端 2
cd F:\bioagent\frontend
npm run dev
```

访问 `http://localhost:5173`；`vite.config.ts` 已把 `/api` 代理到 `http://127.0.0.1:8000`。

### 5.2 生产构建

```powershell
cd F:\bioagent\frontend
npm run build                 # 产出 frontend/dist
cd F:\bioagent
.\.venv\Scripts\python.exe -m uvicorn backend.api.main:app --host 0.0.0.0 --port 8000
```

FastAPI 会静态挂载 `dist/`，单端口同时提供页面与 API。生产环境建议：用反向代理终结 TLS、限制 `APP_CORS_ORIGINS`、把 `APP_HOST` 绑定到内网地址。

### 5.3 部署前检查清单

- [ ] `.env` 存在且不在版本库；所有密钥为生产值；`git check-ignore -v .env` 有输出。
- [ ] `LLM_BASE_URL/LLM_MODEL` 指向已验证可用的端点（未配置则确定性策略，界面会如实显示）。
- [ ] `GALAXY_*` 未配置时功能显示 `CONFIG_REQUIRED`，不显示"已运行"。
- [ ] `NCBI_EMAIL` 按 NCBI 政策填真实邮箱。
- [ ] `STORAGE_ROOT` 指向有写权限、可持久化的磁盘；`storage/app.db` 与 `storage/checkpoints.db` 纳入备份。
- [ ] `pytest -q` 全绿；`npm run build` 成功；`/api/health` 200。
- [ ] 若迁移机器：整体复制目录后确认 `STORAGE_ROOT` 相对路径仍相对项目根解析；SQLite 处于 WAL 时先停服务并 `PRAGMA wal_checkpoint(TRUNCATE)`。

### 5.4 版本同步

```powershell
git add -A
git commit -m "..."
git push origin hy
```

推送失败（网络受限）时可为单次命令指定代理：`git -c http.proxy=http://127.0.0.1:7897 push origin hy`。**不要把 token 写进 `.git/config`**。

---

## 6. 常见问题排查建议

| 现象 | 可能原因 | 处理 |
| --- | --- | --- |
| 前端 404 `{"detail":"Not Found"}` | 请求路径出现双 `/api/api/...` 前缀 | `api.ts` 统一 `BASE='/api'`，页面只调用相对路径；用浏览器 Network 面板核对 |
| 顶部项目/任务下拉点不开 | 原生 `select` 事件/样式问题 | 换成自定义 `Picker` 组件并自动选中最新项 |
| `ImportError: pydeseq2` 或安装失败 | Python < 3.12 | 升级官方 Python 3.12+，不要用 Conda/WSL2 绕过 |
| 测试跑完开发库被改 | 没有隔离 | 检查 `tests/conftest.py` 是否为每个测试替换 `DATABASE_URL/STORAGE_ROOT/CHECKPOINT_DB` |
| 号称"模型驱动"但结果是规则跑的 | 未配置 key 或全部轮次降级 | 看 `/api/config` 与 `agent_start.policy`、`agent_completed.degraded_rounds`；如实标记 `model_driven` |
| 模型编造 ID / 路径，`FileNotFoundError` | 参数幻觉 | 查事件里的 `grounded_corrections`；事实参数必须由 `ground_tool_args` 从 State 注入，编造值无条件覆盖 |
| QC 明明通过却弹出"需要补充信息" | 把中间曾 blocked 的历史 Observation 当成最终结论 | blocked 判断只看最终 QC 报告 / 最后一条 Observation |
| 用户提供输入后任务被判 rejected | resume 时 `update_state` 未指定 `as_node`，重算路由跳过了中断节点 | `update_state(..., as_node="await_user_input")`，让数据重新质检后再进入审批 |
| 后端重启后新任务一直 `queued` | 队列残留 `pending/running` 项或旧任务被重复恢复 | 清理残留队列项并标记旧任务为 `cancelled`；确认 `recover()` 只恢复 `queued/running` |
| `OpenAIConnectionError` / `Request timed out` | 端点不稳定或 `LLM_TIMEOUT_SECONDS` 太小 | SDK `max_retries=2`；必要时把超时调到 120；单轮失败会降级并记录 `degraded_rounds` |
| 外部 API（PubMed / Reactome / Galaxy）SSL / 超时 | 外部服务抖动或未配置 | `network` 标记测试会 skip；工具返回明确失败，**不得伪造结果**；用 `verify_external_apis.py` 复核 |
| 报告没生成 | Reviewer verdict = fail / `report_path` 为空 | 看 `events` 里 `audit_report` 的 issues；常见是证据缺失或阶段未完成 |
| 端口 8000 / 5173 被占用 | 旧进程未退出 | `Get-NetTCPConnection -LocalPort 8000 -State Listen` 找 PID 后停止，再启动 |
| 换盘后文件找不到 | DB 里存了绝对路径 | DB 一律存相对路径，`storage.py` 基于 `STORAGE_ROOT` 解析 |
| git push 失败 | 代理未生效 | 单次命令加 `git -c http.proxy=...`；不要把凭据写入仓库配置 |
| 中文乱码 | 终端/文件编码 | 统一 UTF-8；`Get-Content -Encoding UTF8`；Windows 路径用 `pathlib` |

---

## 7. 交付验收清单（逐项打勾）

- [ ] 步骤 1–15 全部达到「完成标准」
- [ ] `pytest -q` 60 项通过（含端到端路径 B）
- [ ] `npm run build` 成功，页面 7 个页签可用、下拉可选、无 404
- [ ] `run_demo.py` 输出 `completed`、真实 PyDESeq2 版本、显著基因、PubMed 记录、3 种报告
- [ ] Trace 可查到决策 / 工具 / Observation / grounding / 降级标记，且密钥已脱敏
- [ ] 3 个人工中断可暂停并恢复，重启不绕过审批
- [ ] 未配置 LLM 时明确标记确定性策略，不冒充模型驱动
- [ ] `.env` 与 `storage/` 均不入库；文档中如实列出未验证项
- [ ] README、交付报告、外部 API 验证记录、本手册齐全

> 记住三条红线：**事实来自工具、决策可追溯、失败不冒充**。任何时候不确定结果是否真实，宁可在交付报告里写「未验证」，也不要生成看似合理的数据。
