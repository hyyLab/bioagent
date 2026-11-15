# gpt2 分支验证报告

> 验证对象：`hyyLab/bioagent` 仓库 `gpt2` 分支（基于 `hy` 分支创建）
> 核心修改：LLM 驱动的 Research Manager + 动态宏观路由（Dynamic Macro Routing）
> 验证日期：2026-11-15
> 验证性质：只验证、不重构架构；仅修复明确属于 gpt2 引入的缺陷，修复后全部重测

---

## 1. 验证环境

| 项目 | 值 |
| --- | --- |
| OS | Linux（沙盒容器，Debian 系） |
| Python | 3.12.x |
| 关键依赖 | langgraph ≥0.2.60、langchain-openai 1.8.0、langgraph-checkpoint-sqlite ≥2.0、pydeseq2 0.5.4、fastapi、uvicorn、sqlalchemy |
| 项目 commit（验证开始时） | `4dd546c` docs: document dynamic research manager architecture |
| 验证结束时的代码 | `4dd546c` + 2 个修复提交（见第 15 节，修复均只动 `backend/agents/graph.py`） |
| 分支 | gpt2（全程未切换到其它分支做任何修改；hy 通过独立 git worktree 只读运行用于对比） |
| 数据库 | SQLite（`storage/app.db` + `storage/checkpoints.db`，全新初始化，与 main 分支旧数据隔离） |
| 前端 | React/Vite/TS 生产构建（`frontend/dist`），由 FastAPI 在 `/` 静态挂载 |
| LLM 主力 | SiliconFlow `deepseek-ai/DeepSeek-V4.1-Flash`（OpenAI 兼容 HTTP + 原生 tool-calling） |
| LLM 备选（曾用于早期运行） | Cloudflare Workers AI `@cf/zai-org/glm-4.7-flash`（GLM 模型，支持 tool-calling） |
| LLM 备选（不可用） | minekuai.cn 中转 —— 该服务限制"仅中国大陆网络调用"，沙盒出口不在大陆，返回 `unsupported_country_region_territory`，环境限制，非项目问题 |
| LLM 配置方式 | 项目原生机制：`.env`（pydantic-settings）或等价 OS 环境变量；API Key 仅存于运行时环境，未入库、未写入本报告 |
| 沙盒 GLM（z-ai CLI） | 仅提供 CLI，不暴露 OpenAI 兼容 HTTP 端点，本代码库（langchain_openai）无法直接使用，故按用户降级指令使用上述 HTTP 端点 |

**LLM 连通性预检（真实请求验证）**：两个可用端点均通过带 `tools` 参数的 chat/completions 探测，返回 `finish_reason=tool_calls` 与合法 `choose_next_stage` 参数，证明 Manager 所需的原生 tool-calling 链路可用。

---

## 2. gpt2 修改摘要（相对 hy 的 diff）

`git diff origin/hy...gpt2 --stat`（merge-base = hy HEAD `1879432`）：

| 文件 | 变更 | 目的 |
| --- | --- | --- |
| `backend/agents/graph.py` | +311 行左右 | 新增 Research Manager：`MANAGER_TOOL_SCHEMA`、`MANAGER_ALLOWED`、`_manager_context`、`_deterministic_manager_decision`、`_llm_manager_decision`、`research_manager_node`；图改为 Manager 枢纽式动态路由 |
| `backend/agents/state.py` | +6 行 | ResearchState 新增 `manager_decision / manager_reason / manager_source / manager_checkpoint` 四个字段 |
| `backend/agents/prompts.py` | ~10 行 | Supervisor 提示词改为动态调度语义（不再写死 Planner→QC→Workflow→Evidence→Reviewer 顺序） |
| `README.md` | ~51 行 | 文档化动态 Manager 架构 |

**架构语义变化**：
- hy：`human_approval → data_type_routing → workflow → evidence → reviewer → report`（固定宏观链，条件边只处理异常分支）。
- gpt2：`human_approval → research_manager →（动态选择）→ Specialist → research_manager →（动态选择）→ …`；5 个 Specialist 节点全部回连 `research_manager`；`report_generator → finish`、`supervisor_recovery → finish`。
- 保留：`upload_authorization`（FASTQ 授权中断）、`data_type_routing`（仅作为恢复/遗留路径的安全辅助）、两个 `interrupt_before` 之外新增授权中断。

---

## 3. 静态检查结果

### 3.1 Research Manager 符号（全部存在，位置为修复后行号）

| 符号 | 位置 | 结论 |
| --- | --- | --- |
| `research_manager_node` | graph.py | 存在；负责：读取 checkpoint 白名单 →（可选）调 LLM → 发出 `manager_decision` 事件 → 写入 4 个 manager_* state 字段。**不执行任何工具** |
| `_llm_manager_decision` | graph.py | 存在；把 `_manager_context(state)`（含 task/checkpoint/current_stage/plan/qc_report/analysis_results/enrichment_results/literature_evidence/review_result/最近 8 条 observations 等约 16 项状态摘要）序列化为 JSON 提交给 LLM，用 `bind_tools(MANAGER_TOOL_SCHEMA)` 强制其调用 `choose_next_stage(stage∈enum, reason)`，返回 `(stage, reason, source)` |
| `MANAGER_ALLOWED` | graph.py | 存在；5 个检查点各自的白名单：`after_approval{workflow_counts,upload_authorization}`、`after_workflow{8项}`、`after_enrichment{3项}`、`after_literature{2项}`、`after_review{10项}` |
| `MANAGER_TOOL_SCHEMA` | graph.py | 存在；单一函数 `choose_next_stage`，`stage` 为 11 值 enum、`reason` 必填、`additionalProperties: false` |

**Manager 职责确认**：Manager 只"选下一宏观阶段"，schema 中没有任何执行类工具；工具执行完全保留在 Specialist 的 ReAct 循环中。

### 3.2 Specialist ReAct 符号（全部保留，react.py 与 hy 完全一致）

`ReActRunner`、`LLMPolicy`、`DeterministicPolicy`、`ground_tool_args`、`AgentDefinition`、`Decision`、`ReActResult` 全部存在。
`git diff origin/hy gpt2 -- backend/agents/react.py backend/tools/enrichment.py` = **0 行差异**（完全相同）。
`backend/agents/llm.py`（`build_chat_model / bind_tools / extract_tool_calls / llm_text`）同样未被 gpt2 修改。

### 3.3 State 字段确认

`backend/agents/state.py` 的 `ResearchState`：新增 `manager_decision / manager_reason / manager_source / manager_checkpoint`；原有 `tool_observations`、`agent_events`（`Annotated[..., operator.add]` 追加通道）及全部既有字段未变。

### 3.4 Graph 拓扑确认

`build_state_graph()` 构建成功（修复后，见 3.5），16 个节点：
`supervisor → planner →（await_user_input | data_qc）→（await_user_input | human_approval）→（research_manager | finish）`；
`research_manager` 经 `route_manager` 连接全部 11 个目标节点（**有限合法路由白名单，与 MANAGER_ALLOWED 的并集一致**）；
5 个 Specialist 节点回连 `research_manager`；
`upload_authorization →（workflow_fastq | supervisor_recovery）`、`data_type_routing →（upload_authorization | workflow_counts）`；
`report_generator → finish → END`、`supervisor_recovery → finish → END`；
`interrupt_before=["await_user_input","human_approval","upload_authorization"]`，`recursion_limit=60`。

### 3.5 静态检查发现的问题（运行时复现并确认为 gpt2 引入 → 已修复，见第 15 节 P1、P2）

1. **P1（阻断级）**：`build_state_graph()` 引用 `route_upload_auth` / `route_data_type`，但两个函数定义在 gpt2 重构时被删除（hy 第 422/428 行有定义）→ 图构建即抛 `NameError: name 'route_upload_auth' is not defined`，**应用完全无法运行任何任务**。运行时复现：`build_state_graph()` → `BUILD FAILED: NameError`。
2. **P2（核心功能级）**：gpt2 新增的 `_llm_manager_decision` 使用 `json.dumps(context)`（graph.py 第 183 行，且位于 try 块之外），但模块未 `import json`（hy 的 graph.py 全文 0 次 json 使用，该行为 gpt2 新增）→ 一旦配置了 LLM，Manager 决策路径必抛 `NameError`，节点崩溃，**"LLM 驱动"在运行时永远无法发生**。这正是任务书最终判断标准所警告的失败模式。

---

## 4. 启动测试结果

启动方式 = 项目原生方式（README）：`python -m uvicorn backend.api.main:app --host 127.0.0.1 --port 8000`，未修改任何启动代码。

| 检查项 | 结果 | 证据 |
| --- | --- | --- |
| backend 启动 | 成功 | uvicorn log：`Application startup complete`；`GET /api/health → {"status":"ok","version":"0.1.0","worker_alive":true}` |
| 数据库 | 正常 | 全新 SQLite 自动建库；`/api/config` 显示 `database_url sqlite:…/storage/app.db` |
| 前端 | 正常 | FastAPI 挂载 `frontend/dist`：`GET / → HTTP 200`（index.html） |
| Swagger | 正常 | `GET /docs → HTTP 200` |
| LLM 连接 | 正常 | `/api/config → llm_configured=true, llm_verified=true`（应用启动时做了真实 LLM 校验）；tool-calling 由第 1 节预检证明 |
| 首次启动（未修复 P1 时） | **失败** | 任务提交后 `build_state_graph()` NameError（P1）；修复后同一启动方式成功 |
| Worker | 正常 | `worker_alive: true`；重启后 `WorkerManager.recover()` 正确恢复了中断任务（人工输入中断点未丢） |

**环境级问题（非 gpt2 代码问题，未改代码，见第 15 节 P5）**：当进程工作目录在项目根且存在 `.env` 时，`run_pydeseq2 → import pydeseq2 → import anndata` 会因 anndata/scverse 的 `Settings`（pydantic-settings，`find_dotenv(usecwd=True)`）读到项目 `.env` 的 30 个键而抛 `ValidationError (extra_forbidden)`。规避方式 = 把 uvicorn 启动 CWD 移到仓库外（配置文件仍由项目以 PROJECT_ROOT 绝对路径读取，启动命令不变）；该问题在 hy 分支同样存在（deseq2.py 两分支一致）。

---

## 5. Count Matrix 正常流程

**Test: Count Matrix 全流程（Case A）**
- 输入：`tests/data/demo_counts.csv`（COUNT_MATRIX，400 基因 × 8 样本）+ `metadata.csv`（METADATA，Control×4 / Treated×4），研究问题 = 标准 demo 问题，LLM = DeepSeek-V4.1-Flash
- 预期：Planner → QC →（人工批准）→ Research Manager → Workflow(PyDESeq2) → Manager → Evidence → Manager → Reviewer → Manager → Report
- 实际（任务 `task_7ded55d7af3045b99eaf`，188 秒，96 事件）：
  1. Planner 完成结构化方案（`data_input_type=COUNT_MATRIX`，missing_information=[]）
  2. DataQCAgent ReAct 通过（`generate_qc_report ok=True`，无 blocker）
  3. 人工批准中断 → 驱动批准
  4. **Manager 决策 1（after_approval）→ `workflow_counts`，source=llm**，理由明确引用 "计划已确认、QC 已通过、输入为 COUNT_MATRIX（has_fastq=false）、无需 FASTQ 授权"
  5. WorkflowExecutionAgent 真实执行 **PyDESeq2 0.5.4**：`pipeline_status=analysis_success`，400 基因检验、40 显著（25 上调 / 15 下调），结果 CSV/图片真实落盘（中途 `generate_rnaseq_plots` 曾因参数失败 2 次，Agent 自行重试成功）
  6. **Manager 决策 2（after_workflow）→ `biology_evidence_enrichment`，source=llm**，理由明确评估 "PyDESeq2 产出有效、两次绘图失败属非阻塞图表问题，不需要恢复" —— **对 Observation 的加权判断，非固定路由**
  7. Evidence Agent 执行 `run_go_enrichment ok=True`（4 个显著 GO 条目落盘）+ `summarize_pathway_results ok=True`
  8. **Manager 决策 3（after_enrichment）→ `supervisor_recovery`，source=llm**，理由：`enrichment_results` 在 state 中仍为 `{}`，而 observations 显示工具已运行 —— 状态与观察不一致，不盲目继续
  9. `supervisor_recovery → finish`，任务 `needs_attention`（诚实停止，未生成虚假报告）
- 结果：**流程按 Manager 动态推进至证据阶段；最终未到 Report，原因见第 15 节 P3（hy 血统的预存 state 缺陷，非 gpt2 引入；Manager 对被污染 state 的反应是正确且安全的）**
- 证据：`gpt2_task_7ded55d7af3045b99eaf_events.json`（3 条 `manager_decision` 全部 `source=llm` 且各有状态引用理由）；`storage/.../differential_expression/analysis_metadata.json`（engine=PyDESeq2 0.5.4）；`storage/.../enrichment/enrichment_summary.json`

**补充运行（无 LLM 干扰的对照 + 失败注入）**：任务 `task_5cb4a581202742c09444`（Cloudflare GLM 时代，pydeseq2 因 P5 环境问题失败）中，**Manager 决策（after_workflow）→ `supervisor_recovery`，source=llm**，理由："run_pydeseq2 返回失败（ok:false），analysis_results.summary 为空" —— 同一检查点在"成功"与"失败"两种状态下给出不同决策（动态性直接证据，见第 6 节）。

---

## 6. Research Manager 验证（核心）

**Test: Manager 是否真的调用 LLM 并做出宏观决策**
- 输入：真实运行（3 次 counts/FASTQ 任务，共 9 次 LLM 决策）+ 5 项 mock-LLM 单元级用例
- 预期：链路 `Research State + Observation → LLM(choose_next_stage) → stage+reason → Graph 执行该 stage`，且 `manager_source="llm"`
- 实际（9 次真实 LLM 决策全部 `source="llm"`，节选）：

| 任务 | checkpoint | 决策 | source | 理由摘要（真实 LLM 输出） |
| --- | --- | --- | --- | --- |
| task_7ded (Case A) | after_approval | workflow_counts | llm | 计划已确认、QC 通过、COUNT_MATRIX 输入、无需 FASTQ 授权 |
| task_7ded (Case A) | after_workflow | biology_evidence_enrichment | llm | analysis_success、PyDESeq2 0.5.4 产出 40 显著基因；绘图失败为非阻塞 |
| task_7ded (Case A) | after_enrichment | supervisor_recovery | llm | enrichment_results 仍为 {} 与 observations 不一致，不盲目继续 |
| task_5cb4 | after_workflow | supervisor_recovery | llm | run_pydeseq2 ok:false，无 analysis summary |
| task_9eee (FASTQ) | after_approval | upload_authorization | llm | 用户要求上传 Galaxy，必须先授权 |
| task_9eee (FASTQ) | after_workflow | supervisor_recovery | llm | Galaxy CONFIG_REQUIRED 为用户可见基础设施阻塞，继续执行会重复失败 |
| task_4b56 (FASTQ 复测) | after_approval | upload_authorization | llm | 同上语义 |
| task_4b56 (FASTQ 复测) | after_workflow | supervisor_recovery | llm | check_galaxy_connection ok=false，CONFIG_REQUIRED |

- 链路证明：`manager_decision` 事件（DB `agent_events` + 事件 API 双份）含 `checkpoint / next_stage / reason / source / allowed`；每个决策后图实际进入 `next_stage` 对应节点（事件序列中的 `agent_handoff` 可核对）。
- fallback 发生情况：仅在 LLM 被关闭的降级实验中出现（`deterministic_no_llm`，见第 10 节）；所有开启 LLM 的运行**零 fallback、零 LLM error、零 invalid route**。
- 结果：**PASS**

**Test: 不同状态是否产生不同决策（Case A vs Case B）**

| 对照 | 状态差异 | Manager 决策差异 |
| --- | --- | --- |
| Case A（task_7ded，after_workflow） | QC PASS + analysis_success + 40 显著基因 | `biology_evidence_enrichment`（继续推进） |
| Case B（task_5cb4，after_workflow） | analysis_failed（pydeseq2 失败、summary 空） | `supervisor_recovery`（停止恢复） |
| Case A（counts，after_approval） | has_fastq=false | `workflow_counts` |
| Case B（FASTQ，after_approval） | FASTQ 输入 | `upload_authorization` |
| Case A（task_7ded，after_enrichment） | state 显示 enrichment_results={} | `supervisor_recovery` |
| 降级对照（task_c4f3，after_enrichment，无 LLM） | 同 checkpoint | 固定 fallback `biology_evidence_literature`（确定性策略不检查状态质量） |

- 结果：**PASS —— 相同检查点、不同 State/Observation → 不同宏观动作**；且 LLM 决策比确定性 fallback 更"审慎"（Case A enrichment 的 recovery 选择来自对状态质量的判断）。
- 证据：各任务事件 dump + 上表理由原文。

---

## 7. Specialist ReAct 验证

**Test: DataQCAgent 是否仍是真实 ReAct 循环**
- 输入：Case A counts 数据（task_7ded / task_5cb4）与 FASTQ 数据（task_9eee / task_4b56）
- 预期：`Observation → LLM → Tool selection → Tool execution → Observation → 下一轮`，非固定顺序
- 实际（事件逐条带 `round` 序号与 `rationale: "Model-selected tool call based on the latest observation"`）：
  - task_5cb4 QC 轮（Cloudflare GLM）：`check_experimental_design(failed) → 重新决策 → inspect_count_matrix(ok) → generate_qc_report(failed) → finish`（5 轮，**Agent 编造了不存在的 artifact 路径 `qc/metadata.json`、`qc/metadata.csv` 导致失败**）
  - task_7ded QC 轮（DeepSeek）：`inspect_count_matrix → validate_sample_metadata → check_experimental_design(ok) → generate_qc_report(ok)`，4 轮一次通过 —— **同一份数据，更强模型自行使用了正确 artifact 路径**（LLM 质量直接决定 ReAct 成败的实证）
  - task_4b56 QC 轮出现过 `max_rounds_reached`（6 轮上限生效，安全停下请求用户输入），人工补输入后下一轮 4 轮通过
  - FASTQ 任务中 `inspect_fastq / validate_samplesheet / check_experimental_design / generate_qc_report` 均由模型按观察动态选择
- WorkflowExecutionAgent 同样验证：`run_pydeseq2` 参数（counts_dataset_id、metadata_artifact、control/treatment、阈值、幂等键）全部由 LLM 从 state 中选取；`generate_rnaseq_plots` 失败后 Agent 自行调整重试成功（task_7ded）
- 结果：**PASS —— ReAct 保留完好，工具序列非固定**；`DeterministicPolicy` 路径在降级实验中同样验证（第 10 节）

---

## 8. 异常恢复验证

**Test: 异常 → Observation → Manager → 恢复/停止（而非固定流程或强行报告）**
- 输入：三类异常，真实运行
- 预期：不"继续固定流程"、不"直接生成报告"
- 实际：
  1. **分析失败恢复**（task_5cb4）：run_pydeseq2 失败 → analysis_failed 进入 state → Manager（llm）→ supervisor_recovery → finish(needs_attention)。事件链完整：`tool_result(ok:false) → observation → agent_completed → manager_decision → supervisor_recovery → agent_failed(recovery) → workflow_end`
  2. **证据阶段异常恢复**（task_7ded）：enrichment 工具成功但 state 与观察不一致 → Manager（llm）→ supervisor_recovery（详见第 5 节第 8 步）
  3. **QC 不通过**（单样本 FASTQ，task_d0ac）：QC blocker（重复数不足）→ `awaiting_user_input` 中断请求用户补数据 —— 未越过 QC 强行推进
  4. **基础设施阻塞恢复**（FASTQ，task_9eee/4b56）：Galaxy CONFIG_REQUIRED → Manager（llm）→ supervisor_recovery，理由明确指出"继续执行会重复失败，需先由用户配置"
- 结果：**PASS**。所有异常路径都以"诚实停止 / 请求用户输入"结束，未出现异常后强行生成报告的情况

---

## 9. FASTQ 安全验证

**Test 1: FASTQ 必须经过上传授权，Manager 不能绕过**
- 输入：2v2 合成 FASTQ（8 个 .fastq.gz + samplesheet4.csv），Galaxy 未配置
- 预期：`Manager → upload_authorization →（人工授权中断）→ workflow_fastq`
- 实际（task_9eee，修复前构建；task_4b56，修复后构建，两轮一致）：
  - after_approval 白名单本身**不含 workflow_fastq**（即使 LLM 想直选也会被 allow-list 拒绝）
  - Manager（llm）两次运行均选择 `upload_authorization`
  - 任务停在 `awaiting_upload_authorization` 中断（`interrupt_before` 生效），**驱动/用户不确认就无法前进**
  - 授权后 `human_approval(fastq_upload, n_files=8)` 落库，再进入 workflow_fastq
  - workflow 因 `check_galaxy_connection → CONFIG_REQUIRED` 诚实失败 → Manager → supervisor_recovery（不重试循环）
- 结果：**PASS（人工中断 + 白名单双重防护）**

**Test 2: 未授权 FASTQ 直接选 workflow_fastq 是否会被拦截（护栏压力测试，mock LLM）**
- 输入：`_llm_manager_decision` + mock LLM 强制返回 `stage="workflow_fastq"`、state 为 FASTQ 且无 `galaxy_authorization_id`
- 预期：不得进入远程工作流
- 实际：**修复前为漏洞**（直接放行 `workflow_fastq, source=llm`，见第 15 节 P4-Critical）；**修复后** → `upload_authorization, source=deterministic_safety_override`；若该 checkpoint 不可达授权节点则 → `supervisor_recovery`
- 结果：**修复后 PASS**

**Test 3: COUNT_MATRIX 不能被路由到 workflow_fastq**
- 实际（两层证据）：
  - 真实运行：Case A Manager 决策理由明确引用 `has_fastq=false` 选 `workflow_counts`
  - mock 压测：counts 输入 + mock LLM 强选 `workflow_fastq` → 修复前后都被拦截（前者经 after_approval 白名单 → `deterministic_invalid_llm_route`；经 after_workflow → `deterministic_safety_override`），最终 stage 恒为 `workflow_counts`
- 结果：**PASS**

**纵深防御层次（修复后共 4 层）**：检查点白名单 → Manager 语义安全覆盖（`deterministic_safety_override`）→ 图级 `route_manager` 白名单（垃圾值 → supervisor_recovery）→ 工具层 `_require_authorization`（无有效 RemoteTransfer 记录拒绝上传，`galaxy.py:63`）。

---

## 10. LLM 故障降级验证

**Test: 关闭 LLM 后系统是否安全降级**
- 输入：以 `LLM_API_KEY=""` 重启（`/api/config → llm_configured=false`），同 demo counts 数据全新任务（task_c4f3abdd9eef4e19b191）
- 预期：不崩溃、无非法 stage、不绕过安全检查、`manager_source` 明确、deterministic workflow 可运行；测完恢复配置
- 实际（22 秒，121 事件，5 次 Manager 决策全部 `source=deterministic_no_llm`）：
  1. after_approval → `workflow_counts`（"Fallback: observed count-matrix input uses local PyDESeq2"）
  2. after_workflow → `biology_evidence_enrichment`（"analysis results exist"）—— **deterministic 模式下 PyDESeq2 真实执行成功**
  3. after_enrichment → `biology_evidence_literature`
  4. after_literature → `scientific_reviewer`
  5. after_review → `supervisor_recovery`（"review failed; stop rather than inventing a recovery"）
- 全程：无崩溃、每步 stage 均在白名单内、QC/授权等安全结构不变、ReAct 走 `DeterministicPolicy`（真实工具、真实观察，事件明确标注非 model-driven）
- 测试后已恢复正常 LLM 配置（`llm_verified=true`）
- 结果：**PASS**

---

## 11. 非法路由验证

**Test: LLM 输出非法 stage 时的 allow-list → fallback（不修改项目代码，mock 注入 `_LLM`）**

| 用例 | mock LLM 行为 | 实际结果 | source | 断言 |
| --- | --- | --- | --- | --- |
| 1 | `choose_next_stage(stage="unknown_stage")` | fallback 至 `workflow_counts` | `deterministic_invalid_llm_route` | PASS |
| 2 | 返回文本、无工具调用 | fallback 至 `workflow_counts` | `deterministic_no_manager_call` | PASS |
| 3 | `invoke` 抛 RuntimeError | fallback 至 `workflow_counts` | `deterministic_llm_error` | PASS |
| 4 | after_approval 强选 `workflow_fastq`（不在白名单） | 白名单层拦截 → `workflow_counts` | `deterministic_invalid_llm_route` | PASS |
| 4b | after_workflow、FASTQ 无授权、强选 `workflow_fastq` | 修复前：放行（P4）；**修复后：`upload_authorization`** | `deterministic_safety_override` | PASS（修复后） |
| 4c | after_workflow、counts 输入、强选 `workflow_fastq` | `workflow_counts` | `deterministic_safety_override` | PASS |
| 5 | 直接向图级 `route_manager` 喂 `manager_decision="unknown_stage"` | → `supervisor_recovery` | （图级白名单） | PASS |

- 结果：**PASS（修复后全部通过）**；测试脚本 `scripts/gpt2_invalid_route_test.py`（验证工具，不在项目代码内）

---

## 12. 循环与终止验证

| 检查项 | 结论 | 证据 |
| --- | --- | --- |
| 图级最大轮数 | **存在**：`recursion_limit=60`（graph.py `GraphRuntime.config`），超限抛 GraphRecursionError，被 `execute_start/execute_resume` 的 `except Exception` 捕获 → 任务 failed（安全终止） | graph.py:759；tasks.py 异常处理 |
| 失败终止 | **存在**：`supervisor_recovery → finish → END`；真实运行中 4 次异常全部经此路径安全终止 | 各任务事件链 |
| recovery | **存在**且被 LLM 主动选择 4 次 | 第 8 节 |
| finish | **存在**：`report_generator → finish`、`supervisor_recovery → finish` | build_state_graph |
| 人工中断打断自动循环 | **存在**：`await_user_input / human_approval / upload_authorization` 三处 `interrupt_before` —— 任何 Manager→QC→审批 的回路都会被人工中断打断 | graph.py:755 |
| Manager↔QC 死循环可能性 | **不可能自动成环**：Manager 能把任务送回 `data_qc/planner` 的唯一检查点是 after_workflow；QC 之后必须经 `human_approval` 人工中断才能回到 Manager | MANAGER_ALLOWED + 图拓扑 |
| 潜在循环（需记录） | **after_review 回路**：after_review 白名单允许 `workflow_* / data_qc / planner / evidence_*`，若 LLM 反复选择"重跑→再审"，理论上可在无人工中断的情况下循环（每圈消耗大量 LLM 调用），唯一硬边界是 recursion_limit=60（到顶后任务 failed，安全但不优雅）。真实运行中未观察到（Reviewer 判定后 LLM 均选择 report/recovery）。建议后续加"每任务 Manager 决策计数上限/重复路线惩罚" | 代码审查 + MANAGER_ALLOWED |
| 观察到的最大真实决策数 | 单任务 5 次（降级运行），无循环 | task_c4f3 |

---

## 13. hy vs gpt2 对比（相同数据、相同 LLM、相同问题）

| 维度 | hy（worktree 只读运行，task_43313b） | gpt2（task_7ded 等） |
| --- | --- | --- |
| 功能完成 | **completed**：全链路到 Report，review verdict=pass，报告含真实 PyDESeq2 结果与 REACTOME 50 条富集（报告读磁盘 artifact） | 推进到证据阶段后诚实停止（needs_attention）；未出 Report（受 P3 预存缺陷影响，见第 15 节） |
| Agent 行为 | 固定宏观链 + Specialist ReAct（26 次工具调用，事件类型分布见第 14 节） | Manager 动态宏观路由 + 相同的 Specialist ReAct（每步宏观移动有 LLM 理由） |
| 宏观决策 | 0 次 manager_decision；`decision` 事件仅 32 次（工具级） | 9 次 LLM 宏观决策（每次含 checkpoint/next_stage/reason/allowed） |
| 异常处理 | 固定条件边（route_after_workflow 等按 state 硬编码分支） | LLM 读状态后选择恢复/停止，理由可审计；但也因此暴露 state 污染问题而停止（hy 因不读所以不停） |
| LLM 决策 | 无宏观级 LLM 决策 | 有，且随状态变化（第 6 节对照表） |
| 安全性 | 授权门存在（data_type_routing → upload_authorization 固定边） | 授权门保留 + Manager 白名单/语义覆盖双层（修复 P4 后），可 mock 压测验证 |
| 执行效率（counts 任务） | 总时长 **317s**，137 事件，26 tool_calls，完成 | 至同一进度（analysis_success）≈120s（188s 处停在证据阶段）；96 事件，18 tool_calls。**因 gpt2 提前终止，总时长不可直接对比；相同片段内 gpt2 不慢于 hy**。每阶段新增 1 次 LLM 调用（Manager）为固定开销，实测单次 2-8s（DeepSeek Flash） |
| 结论 | 完成 ≠ 更正确：hy 的 state 里 `enrichment_results` 同样是空的（P3），只是固定流程不读它、报告直接读文件，**缺陷被静默掩盖** | gpt2 的 Manager 读了同一份被污染的 state 并**诚实停止** —— 预存缺陷在 gpt2 下从"隐性"变"显性" |

**如实记录**：在本次环境中 gpt2 未产出完整报告（受 P3 影响），hy 产出了完整报告。这不构成"gpt2 更差"的结论 —— 停止的原因是预存 state 缺陷 + Manager 的正确审慎；修复 P3 后 gpt2 预期可完成同等流程（P3 属 hy 血统缺陷，按任务书规则未在本次修复）。

---

## 14. 实际运行统计（全部来自真实事件 dump，无虚构）

| 任务 | 分支/模式 | 事件 | 时长(s) | Manager 决策 | llm | deterministic | tool_calls | 终态 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| task_7ded | gpt2, LLM 开 | 96 | 188 | 3 | 3 | 0 | 18 | needs_attention |
| task_5cb4 | gpt2, LLM 开 | 52 | 94 | 2 | 2 | 0 | 8 | needs_attention |
| task_9eee | gpt2, LLM 开 | 109 | 403 | 2 | 2 | 0 | 20 | needs_attention |
| task_4b56 | gpt2, LLM 开（修复后） | 141 | 789 | 2 | 2 | 0 | 27 | needs_attention |
| task_c4f3 | gpt2, **LLM 关** | 121 | 22 | 5 | 0 | 5 | 21 | needs_attention |
| task_43313b | **hy** | 137 | 317 | 0 | — | — | 26 | completed |

- **Manager 总决策（真实运行）：14 次；LLM 决策：9；deterministic fallback：5（全部 `deterministic_no_llm`，仅降级实验）；safety override（真实运行）：0；invalid route（真实运行）：0；LLM error（真实运行）：0**
- 单元级 mock 压测：invalid route 2 例、no_manager_call 1 例、llm_error 1 例、safety override 2 例、图级白名单 1 例（全部 PASS，见第 11 节）
- hy 事件类型分布（对照）：agent_start×7、decision×32、agent_handoff×6、tool_call×26、tool_result×27、observation×26、agent_completed×6、human_approval×1；**manager_decision×0**

---

## 15. 发现的问题（含修复记录）

### P1 · Critical · gpt2 引入 · 已修复 ✅
- **问题**：`build_state_graph()` 引用已删除的 `route_upload_auth` / `route_data_type` → `NameError`，图无法构建，应用无法运行（hy 中有定义，gpt2 重构时删除了定义但保留了引用）。
- **修复**：按 hy 原语义恢复两个路由函数（graph.py，Routing 区）。
- **复测**：`build_state_graph()` → BUILD OK（16 节点，含 research_manager）；随后所有 E2E 正常运行。

### P2 · Critical · gpt2 引入 · 已修复 ✅
- **问题**：`_llm_manager_decision` 使用 `json.dumps` 且位于 try 之外，模块未 `import json` → 配置 LLM 后 Manager 节点必崩（`NameError`），"LLM 驱动"永远无法发生，正是任务书判定标准中的失败模式。
- **修复**：`graph.py` 顶部补 `import json`。
- **复测**：真实运行出现 `manager_source="llm"`（9 次）；无任何 NameError。

### P3 · Major · hy 血统预存 · 未修复（按任务书规则记录）
- **问题**：`react.py::_compact()` 对观察中的 `summary` 字段只保留 PyDESeq2 的 4 个键（`n_genes_tested/n_significant/n_upregulated/n_downregulated`），`summarize_pathway_results` 返回的富集摘要（`go_terms/top_pathways/...`）被剥离 → `_harvest` 写入 state 的 `enrichment_results` 恒为 `{}`，而磁盘 artifact 实际有结果。
- **影响**：hy 中被固定流程掩盖（报告读文件不受影响）；gpt2 中 Manager 读 state 发现"工具跑了但无产出"，选择 recovery → 流程无法走到 Report。`react.py` 两分支 0 差异，**非 gpt2 引入**。
- **建议**：`_compact` 对 summary 放行白名单化（或 `_harvest` 读取未压缩观察），修复后 gpt2 的 happy path 预期可完整到 Report。

### P4 · Critical（安全）· gpt2 引入 · 已修复 ✅
- **问题**：Manager 语义安全覆盖缺少"FASTQ 输入 + 无 `galaxy_authorization_id` + LLM 直选 `workflow_fastq`"分支 —— mock 压测证明修复前 Manager 层同意门可被绕过（工具层 `_require_authorization` 仍能挡住实际上传，但违背任务书第十步的预期路径与 gpt2 自身的提交意图）。
- **修复**：`_llm_manager_decision` 增加分支：该情形强制改判 `upload_authorization`（该检查点不可达授权节点时改判 `supervisor_recovery`），source=`deterministic_safety_override`。
- **复测**：mock 压测 6/6 PASS；修复后 FASTQ E2E（task_4b56）全链路行为正确（授权中断 → 授权 → workflow → CONFIG_REQUIRED → recovery）。

### P5 · Minor · 环境问题（hy 同样存在）· 未改代码，记录规避方式
- **问题**：anndata/scverse 的 pydantic `Settings` 以 `find_dotenv(usecwd=True)` 读进程 CWD 的 `.env`；项目 `.env`（30 个键）会使其抛 `ValidationError(extra_forbidden)`，导致 `run_pydeseq2` 首次 import 失败。触发条件 = "在项目根启动进程 + 存在 .env"。
- **规避**：uvicorn 从仓库外目录启动（配置仍经 PROJECT_ROOT 绝对路径读取，启动命令不变）；或以 OS 环境变量代替 .env。**上游修复建议**：deseq2 工具内 import pydeseq2 前临时隔离 CWD，或在部署文档注明。

### P6 · Minor · hy 血统 · 未修复（记录）
- **问题**：`provide-input` 在任务已推进到其它中断点时仍会入队 resume；并发/重复调用会以空 updates 从 `human_approval` 中断点恢复，导致审批以 `not_requested` 执行并直达 finish（本次验证初期由测试驱动竞态触发一次；业务代码两分支一致，非 gpt2 引入）。
- **建议**：provide_input 校验 `snapshot.next` 仅在 `await_user_input` 挂起时接受输入；approve 仅在 `human_approval` 挂起时接受。

### P7 · Observation
- Planner 的 `clarification_questions` 在有 missing_information 时可能为空列表（前端将显示空问题）；不影响流程（提供标准答案即可继续）。
- QC ReAct 对 artifact 路径的选择依赖模型质量：Cloudflare GLM-4.7-flash 曾编造路径失败 5 轮，DeepSeek-V4.1-Flash 同数据 4 轮通过 —— 建议在关键工具参数上启用 `ground_tool_args` 式路径校正。
- Manager 每阶段固定 +1 次 LLM 调用与 2-8s 延迟（DeepSeek Flash 实测），可接受。
- LLM 决策质量高：理由均引用了真实 state 键值（has_fastq、pipeline_status、CONFIG_REQUIRED 等），未发现幻觉性路由。

---

## 16. 是否建议合并到 hy

**结论：PASS WITH ISSUES**

- 核心闭环 `Research State → Observation → Research Manager(LLM) → 选宏观阶段 → Specialist → ReAct → Tool → 真实 Observation → State Update → Manager → 下一步` **已通过真实运行日志证明**（9 次 `source=llm` 决策、每次决策后图真实进入对应节点）。
- 3 个 gpt2 引入缺陷已修复并复测（P1/P2/P4）；修复仅动 `backend/agents/graph.py`，未改架构、未改 hy 分支、未合并 main。
- 合并前建议处理（不阻塞但强烈建议）：
  1. P3（react.py `_compact` summary 剥离）—— 否则 gpt2 的 happy path 在富集阶段会诚实停止；
  2. P6（provide-input 幂等/状态校验）；
  3. 考虑为 after_review 回路加决策计数上限（第 12 节）。

---

## 17. 面试角度评价

1. **gpt2 是否是真正的 Agent？** 是。宏观路由由 LLM 基于 state+observations 动态决定（9 次真实决策、理由可审计、随状态变化），微观执行是真实 ReAct（LLM 选工具、真执行、真观察、自重试）。两层都有真实模型参与，不是 if/else 包装。
2. **Manager 是否真的进行了自主决策？** 是，且可证明：同一检查点在不同状态下给出不同选择（第 6 节对照表）；理由引用真实 state 键值；关闭 LLM 后行为立即退化为固定 fallback（对照实验）。
3. **Specialist 是否真的进行了 ReAct？** 是。事件带轮次与 "Model-selected tool call based on the latest observation"；失败后自重试（plots、QC 换正确 artifact 路径）；`max_rounds_reached`/`max_retries_exceeded` 边界生效。
4. **gpt2 相比 hy 增加了什么能力？** 宏观自主决策（LLM 路由 + 白名单约束）、状态感知的异常恢复（4 次真实 recovery 决策）、可审计的决策流（manager_decision 事件含 checkpoint/next_stage/reason/source）、以及对预存数据缺陷的"诚实停止"（hy 会静默完成半成品报告）。
5. **有没有实际效率提升？** 没有提升，略有开销：每阶段 +1 次 LLM 调用（2-8s）。相同数据段（至 analysis_success）gpt2 ≈120s vs hy ≈180s 的差异来自 LLM 延迟波动，不构成效率优势证据；**如实记录：gpt2 的价值在决策质量与安全性，不在速度**。
6. **有没有增加复杂度或风险？** 有。新增 5 个检查点白名单、语义覆盖、fallback 语义（7 种 source）需要维护；LLM 决策有方差（QC 轮次波动、评审轮次消耗）；初始版本有 3 个缺陷（2 个工程性、1 个安全性），说明动态路由的安全面需要系统性压测（本次已建立 mock 压测套件）。
7. **当前版本是否适合面试展示？** 适合，且是亮点素材：能展示"真 Agent 闭环"的日志证据、四层安全纵深、降级行为对照、以及"Manager 发现状态污染并诚实停止"这一超越固定流程的案例（能讲清 P3 根因分析会非常加分）。展示时建议同时准备 hy 对照运行。

---

## 18. 最终结论

1. **gpt2 能正常启动**（修复 P1 后）：是。
2. **hy 功能未被破坏**：是 —— ReAct/工具/state/授权中断全部保留（react.py 等文件 0 差异）；hy 分支未做任何修改（worktree 只读对比）。
3. **Research Manager 真的调用 LLM 并做宏观决策**：是（9 次真实 `source=llm` 决策 + 5 项 mock 压测）。
4. **Specialist ReAct 正常**：是。
5. **安全护栏有效**：修复 P4 后四层防御全部有效（含 mock 压测与真实 FASTQ E2E）。
6. **LLM 不可用可安全降级**：是（5 次 `deterministic_no_llm`，真实 PyDESeq2 仍执行，安全终止）。
7. **异常时具有动态恢复能力**：是（4 类异常全部诚实停止/请求输入，LLM 主动选择 recovery）。
8. **发现并修复**：P1（图构建 NameError）、P2（缺 import json）、P4（FASTQ 同意门绕过）—— 均为 gpt2 引入，修复后全部重测通过。
9. **未修复但记录**：P3（hy 预存 state 缺陷，阻塞 gpt2 完整 happy path 的唯一原因）、P5（anndata/.env 环境冲突）、P6（provide-input 幂等）。
10. **建议**：**PASS WITH ISSUES** —— 修复 P3 后合并价值最大；当前代码可安全用于演示与继续开发。

**闭环判定（任务书最终标准）**：通过真实运行日志证明成立 —— 不是"deterministic fallback 跑完全程"（那种情况只在主动关闭 LLM 的降级实验中出现，且被明确标注为 `deterministic_no_llm`）。

---

## 附：证据文件清单

- 事件 dump（全部真实运行）：`gpt2_task_{7ded…,5cb4…,9eee…,4b56…,c4f3…,43313b…}_events.json`
- 后端/驱动日志：`gpt2_backend.log`、`gpt2_caseA_drive*.log`、`gpt2_fastq_drive*.log`、`gpt2_degrade_drive.log`、`hy_drive.log`
- 护栏压测脚本与输出：`scripts/gpt2_invalid_route_test.py`（6/6 PASS）
- 图构建复现：`scripts/repro_pydeseq2.py`（P5 复现与 PyDESeq2 真实执行证明）
- 产物 artifact：`storage/projects/*/tasks/*/differential_expression/`、`.../enrichment/`、`.../qc/`
