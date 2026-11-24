# GPT2 收尾修改综合验证报告（GPT2_FINAL_VALIDATION_REPORT）

> 验证对象：`hyyLab/bioagent` 仓库 `gpt2` 分支收尾修改（P0/P3、P1、P2/P6 三组修复 + P4 回归）
> 验证性质：**只验证、零代码修改、零提交、零推送**（任务书要求遵守；唯一的 DB 写入是 2 次为构造 409 测试状态的测试夹具操作，均已在日志中标注并恢复）
> 验证日期：2026-11-15

---

## 1. 测试环境与数据集

| 项目 | 值 |
| --- | --- |
| OS / Python | Linux 沙盒容器 / Python 3.12.16 |
| 关键依赖 | langgraph、langchain-openai 1.8.0、pydeseq2 0.5.4、fastapi、uvicorn、sqlalchemy、pytest 9.0.2 |
| LLM | SiliconFlow `deepseek-ai/DeepSeek-V4.1-Flash`（OpenAI 兼容 HTTP + 原生 tool-calling）；启动自检 `llm_verified=true`；API Key 仅存运行时环境，不入库不入报告 |
| Galaxy | 未配置（`CONFIG_REQUIRED`）——为 FASTQ 护栏验证刻意保持的环境 |
| 数据库 | 全新 SQLite（`storage/app.db` + `checkpoints.db`；上一轮数据已归档至 `storage/archive_round1/`） |
| Count Matrix 数据集 | `tests/data/demo_counts.csv`（400 基因 × 8 样本，真实基因符号）+ `metadata.csv`（Control×4 / Treated×4）——与上一轮成功运行完全相同的数据 |
| FASTQ 数据集 | 本次合成的 2v2 FASTQ（4 样本 × R1/R2 = 8 个 .fastq.gz，每文件 400 条 30bp 读段）+ `samplesheet4.csv`（脚本 `/home/z/my-project/scripts/p4_fastq_test.py` 内置生成器） |
| 启动方式 | 项目原生 `python -m uvicorn backend.api.main:app --host 127.0.0.1 --port 8000`；启动 CWD 在仓库外（规避预存 P5 环境问题，见第 16.2 节）；沙盒注入的 `DATABASE_URL=file:…` 以绝对 sqlite 路径显式覆盖 |

## 2. 当前分支与 commit SHA

```
git checkout gpt2 && git pull origin gpt2   # 实际执行（fetch + ff-only merge，PAT 一次性使用未入库）
git log -6 --oneline：
c33ffa9 fix: return conflict for invalid provide-input state        ← 最新 commit ✓
c82098e fix: validate active interrupt before accepting user input  ← P2
b96c459 feat: guard repeated Research Manager routes                ← P1
11b8a13 feat: track Research Manager stage visits                   ← P1
656c906 fix: preserve enrichment summary in ReAct observations      ← P0/P3 ✓（确认仍在）
1c94633 docs: add gpt2 branch validation report (18 sections, full evidence)
```

本轮 5 个提交共改动 5 个文件（+101/-8）：`backend/agents/graph.py`（+48：`MANAGER_STAGE_VISIT_LIMIT`、`MANAGER_TRACKED_STAGES`、`_guard_manager_stage_repeat`、`research_manager_node` 审计字段）、`backend/agents/react.py`（+29/-3：`_compact` 分支保留 enrichment summary）、`backend/agents/state.py`（+4/-1：`manager_stage_visits` 字段 + `initial_state`）、`backend/services/tasks.py`（+19：`InvalidTaskInterruptState` + `provide_input` 双重校验）、`backend/api/main.py`（+9/-3：409 映射）。`backend/tools/**` 本轮零改动（git diff 为空）。

## 3. 静态检查结果

- `python -m py_compile backend/agents/react.py backend/agents/state.py backend/agents/graph.py backend/services/tasks.py backend/api/main.py` → **全部通过**；无导入错误、无类型/接口不匹配。
- pytest 全量：**60 个用例（8 个文件），59 通过 / 1 失败**。
  - 通过：test_react 6/6、test_qc 17/17、test_galaxy_adapter 18/18、test_enrichment_pubmed 6/6、test_deseq2 4/4、test_windows_paths 6/6、test_agent_evaluation 1/1、test_api_e2e 1/2。
  - 唯一失败：`test_api_e2e::test_end_to_end_path_b_with_checkpoint_and_approval`（"A report must be produced"）。
- **归因（关键）**：在临时 worktree 检出**改动前**的 `1c94633` 运行同一测试 → **完全相同的失败**。因此该失败**不是本轮 5 个提交引入的回归**。根因有两层，均为预存：
  1. **Reviewer 确定性计划需要 6 次决策**（5 个校验工具 + `_finish`），而 `REVIEWER max_tool_rounds=5` → 确定性模式下 Reviewer 必然 `max_rounds_reached`、无模型 verdict → 确定性 Manager 诚实走 `supervisor_recovery`，报告不生成（react.py 与 hy 0 差异，本轮提交未触及 AgentDefinition）。
  2. **P5 环境层**：从仓库内 CWD 运行时，anndata 的 `Settings`（scverse_misc，`find_dotenv(usecwd=True)`）会沿目录树读到最近 `.env`（本沙盒在 `/home/z/my-project/.env` 与项目 `.env` 均存在）→ `ValidationError(extra_forbidden)` → `run_pydeseq2` 首次导入失败。从无 `.env` 祖先的 CWD（/tmp）运行时此层消失，PyDESeq2/富集/PubMed 全部成功执行到 Reviewer。
- 对既有功能影响：无（59/60 通过；失败项与改动前一致；真实 LLM E2E 全流程完成，见第 13 节）。

## 4. P0/P3：Enrichment Summary 修复验证（单元 + E2E）

**单元验证**（`scripts/p0p3_unit_test.py`，25/25 PASS）——构造 `ToolResult(tool_name="summarize_pathway_results", data.summary={go_terms, reactome_pathways, top_pathways×12, database_versions, services, status, no_significant_terms, per_service×10, note})` 后调用 `_compact()`：

| 断言 | 结果 |
| --- | --- |
| 1. `_compact()` 后 summary 非空 | PASS |
| 2. go_terms / reactome_pathways / database_versions / services / status / no_significant_terms / note 全部保留 | PASS |
| 3. `top_pathways` 最多保留 8 项（且保留前 8、顺序不变） | PASS（12 → 8） |
| 4. `per_service` 最多保留 8 项（且保留前 8 个键） | PASS（10 → 8） |
| 5. PyDESeq2 summary（tool_name=run_pydeseq2）仍只保留 `n_genes_tested / n_significant / n_upregulated / n_downregulated` 4 键（top_genes 等被剥离） | PASS |
| 6. 只提供部分字段的 enrichment summary（status + no_significant_terms）原样通过、**不伪造缺失字段** | PASS |
| 7. 完整链路 `summarize_pathway_results → _compact → _harvest → State`：`enrichment_results` == 压缩后 summary；`pathways` 从截断后的 top_pathways 提取；`enrichment_summary_artifact` / `go_artifact` / `reactome_artifact` 正确写入 | PASS |
| 8. `_manager_context` 暴露 `enrichment_results`（内嵌 8 项 top_pathways）供 Manager 读取 | PASS |

**E2E 验证**（Task A，真实 LLM，见第 13 节）：最终 checkpoint state 中 `enrichment_results` 非空且结构完整；Manager 在 `after_enrichment` 的决策理由**逐字引用了 summary 内容**（"GO 服务返回 status=success，但 n_terms=0…零显著条目不能被解读为生物学发现"）并选择 `biology_evidence_literature` 而非 recovery —— **P0 修复的数据链路在真实运行中闭环生效**。

## 5. enrichment summary 实际内容（Task A 运行真实产物）

`storage/projects/prj_2d4640f588264e8ca6d9/tasks/task_d0779acd017b4d4683fb/enrichment/enrichment_summary.json`：

```json
{"go_terms": 0, "reactome_pathways": 0, "top_pathways": [], "background_size": 0,
 "database_versions": {}, "services": {"go": "success"}, "status": "success",
 "no_significant_terms": true,
 "per_service": {"go": {"status": "success", "n_terms": 0, "no_significant_terms": true, "error": ""}},
 "note": "No enrichment terms were forced; failed services are listed in 'services'. A successful service returning zero terms is reported in 'per_service' and must not be interpreted as a biological finding."}
```

说明：本轮 GO 服务返回 0 个显著条目（合成数据 + 后台版本差异，属正常波动）；工具如实报告"成功但零条目"，未伪造结果——这正是修复后 Manager 能"看见并正确解读"的内容。

## 6. ResearchState 中的 enrichment_results（Task A 最终 checkpoint）

```json
{"enrichment_results": {"go_terms": 0, "reactome_pathways": 0, "top_pathways": [],
  "database_versions": {}, "services": {"go": "success"}, "status": "success",
  "no_significant_terms": true, "per_service": {"go": {…n_terms:0…}}, "note": "…"},
 "pathways": [],
 "go_artifact": "projects/prj_2d46…/enrichment/go_all_raw.json",
 "reactome_artifact": null,
 "enrichment_summary_artifact": "projects/prj_2d46…/enrichment/enrichment_summary.json",
 "manager_stage_visits": {"workflow_counts": 1, "biology_evidence_enrichment": 1,
                          "biology_evidence_literature": 1, "scientific_reviewer": 1},
 "review_verdict": "pass", "report_path": "…/reports/research_report.md",
 "pipeline_status": "analysis_success"}
```

字段核对：`enrichment_results` ✓、`go_artifact` ✓、`enrichment_summary_artifact` ✓、`pathways` ✓（0 条显著条目对应空列表，正确）、`reactome_artifact` null（本轮 Evidence Agent 动态决策只跑了 GO + summarize，未跑 reactome——见 16.4 观察项）。

## 7. P1：重复路由限制单元测试（19/19 PASS）

`MANAGER_STAGE_VISIT_LIMIT=2`、`MANAGER_TRACKED_STAGES`（7 个阶段：workflow_fastq/workflow_counts/data_qc/planner/biology_evidence_enrichment/biology_evidence_literature/scientific_reviewer）与实现一致。`_guard_manager_stage_repeat` 连续三次请求 `workflow_counts`：

| 请求次数 | 实际结果 | source | 访问计数 |
| --- | --- | --- | --- |
| 第一次 | 允许，stage 不变 | llm（透传） | 1 |
| 第二次 | 允许，stage 不变 | llm（透传） | 2 |
| 第三次 | **拒绝原路由 → supervisor_recovery** | **deterministic_repeat_guard** | **保持 2，不错误增加** ✓ |

理由文本包含被拒 stage 名与上限值（"…has already been selected 2 times; the visit limit is 2…"）。附加断言：一次合法重试（第 3 次前）仍被允许；未跟踪阶段（如 supervisor_recovery、report_generator）不受限且计数不被触碰。

## 8. after_review 循环测试（单元模拟）

模拟序列 `workflow_counts → scientific_reviewer → workflow_counts → scientific_reviewer → workflow_counts`（全部经真实守卫函数）：

- 前两次 workflow_counts 正常放行（计数 1、2）✓
- 前两次 scientific_reviewer 正常放行（计数 1、2）✓
- 第三次 workflow_counts 被拦截：stage=supervisor_recovery、source=deterministic_repeat_guard ✓
- 第 5 次请求后序列终止于 recovery，**不会无限循环** ✓

真实运行佐证：本轮全部 12 次真实 Manager 决策中每个阶段访问计数 ≤1，零次触发 repeat guard（见第 14 节）；上一版报告记录的 after_review 理论循环风险已被该守卫消除。

## 9. 正常流程不受影响

正常 Count Matrix 轨迹 `workflow_counts → biology_evidence_enrichment → biology_evidence_literature → scientific_reviewer → report_generator → finish` 在真实 LLM E2E（Task A）中**完整走通、无一次触发重复路由限制**（每次决策 requested_route == route，visits 全为 1）。降级运行（LLM 关）同样 5 次决策全部原样放行。`report_generator`/`upload_authorization`/`supervisor_recovery` 不在跟踪集合，不受影响。P1 单元测试 4.3a-e 全部 PASS。

## 10. P2/P6：正确 interrupt 与错误 interrupt 测试

**错误 interrupt 状态（5 种，全部拒绝且零副作用）**：

| # | Graph pending node | DB task_status | 构造方式 | HTTP | analysis_config 未改 | 无新 Approval | 无 resume 入队 | interrupt 未变 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| a | human_approval | awaiting_plan_approval | 自然（Task A 审批中断） | 409 ✓ | ✓ | ✓ | ✓ | ✓（仍 human_approval） |
| b | upload_authorization | awaiting_upload_authorization | 自然（FASTQ 授权中断） | 409 ✓ | ✓ | ✓ | ✓ | ✓ |
| c | 空（终态任务） | completed | 自然（Task A 完成后） | 409 ✓（"pending graph nodes: ['none']"） | ✓ | ✓ | ✓ | ✓ |
| d | await_user_input | running | 夹具改 DB 状态（已标注并恢复） | 409 ✓ | ✓ | ✓ | ✓ | ✓ |
| e | upload_authorization | awaiting_user_input | 夹具改 DB 状态（已标注并恢复） | 409 ✓ | ✓ | ✓ | ✓ | ✓ |

无一次 500、无一次静默成功。副作用核对项在每次拒绝前后各读一次 DB（`analysis_config` JSON 逐字段比对、`approvals` 表计数、`task_queue` pending 计数、LangGraph snapshot pending 节点）。

**正确 interrupt 状态**（pending=await_user_input + DB=awaiting_user_input，Task A）：
1. HTTP 200 ✓；回答（declared_data_type / user_confirmed_raw_counts / organism / control / treatment / padj / log2fc）全部写入 `analysis_config` ✓
2. `Approval(approval_type='user_input', status='provided')` 记录落库 ✓
3. resume 任务入队（`enqueue(mode='resume', idempotency_key='input:<task_id>')`）✓
4. 图从 `await_user_input` 正确恢复（LangGraph snapshot 证实）✓
5. **Data QC 在输入之后重新完整执行**：DataQCAgent 4 轮、`inspect_count_matrix → validate_sample_metadata → check_experimental_design → generate_qc_report` 全部真实工具、每轮 rationale="Model-selected tool call based on the latest observation"、`stop_reason=agent_decided_finish` ✓
6. 之后才进入 `awaiting_plan_approval` —— **未跳过 QC 直接审批** ✓

## 11. HTTP 409 验证

- 实现路径：`provide_input()` 先查 `get_runtime().snapshot(task_id).next` 必须 `["await_user_input"]`，再查 DB `task_status == 'awaiting_user_input'`，任一不满足抛 `InvalidTaskInterruptState` → `main.py provide()` 捕获映射 `HTTPException(409, str(exc))`。
- 5 种错误状态均返回 **409**（非 500、非静默成功），响应体含明确原因（如 "Task … is not waiting for supplementary input; pending graph nodes: ['none']."）；正确状态保持原有 200 行为与响应结构。

## 12. P4：安全护栏回归结果（四层约束全部完好）

| 层 | 验证方式 | 结果 |
| --- | --- | --- |
| 1. Checkpoint Allow-list | mock：after_approval 强选未知/非法 stage → `deterministic_invalid_llm_route` → workflow_counts | PASS |
| 2. Semantic Safety Override | mock 4b：FASTQ 无授权强选 workflow_fastq → **upload_authorization（deterministic_safety_override）**；mock 4c：COUNT_MATRIX 强选 workflow_fastq → workflow_counts（deterministic_safety_override） | PASS |
| 3. Graph-level Route Allow-list | 直接向 route_manager 喂 "unknown_stage" → supervisor_recovery | PASS |
| 4. Tool-level Authorization | 本轮 5 个提交未触及 `backend/tools/**`（git diff 为空，`_require_authorization` 原样）；自然 E2E 佐证：Galaxy 未配置时 `check_galaxy_connection`×4 全部失败，**upload/invoke 类远程工具零调用** | PASS |

自然 FASTQ E2E（真实 LLM）：Manager(after_approval) 理由明确引用 "has_fastq=true，但状态中没有任何已上传/已授权上传 Galaxy 的证据…必须先完成上传授权这一宏阶段" → `upload_authorization`（source=llm）；任务停在授权中断；授权后 `RemoteTransfer` 记录 + `Approval(fastq_upload)` 落库 → workflow_fastq → CONFIG_REQUIRED → Manager(after_workflow) → supervisor_recovery → needs_attention。**COUNT_MATRIX 全程未被路由到 workflow_fastq**（真实决策 + mock 双重证据）。

## 13. 真实 LLM Count Matrix E2E 完整决策轨迹（Task A：task_d0779acd017b4d4683fb）

轨迹（以实际模型决策为准，未人为强制）：

```
ResearchPlanner（空 config → await_user_input 中断）→ [P2 正确状态注入回答]
→ ResearchPlanner 完成 → DataQC ReAct（4 轮真实工具，model-driven）→ human_approval 中断
→ [批准] → Research Manager(after_approval) → workflow_counts
→ WorkflowExecutionAgent（PyDESeq2 0.5.4：400 基因检验、40 显著 25↑/15↓；绘图 2 次失败后自重试成功）
→ Research Manager(after_workflow) → biology_evidence_enrichment
→ BiologyEvidenceAgent（run_go_enrichment ok；GO 零显著条目如实上报）
→ Research Manager(after_enrichment) → biology_evidence_literature   ← P0 闭环：读到了 enrichment summary
→ BiologyEvidenceAgent（search_pubmed → fetch_pubmed_details → retrieve_relevant_abstracts → summarize_evidence，6 条文献）
→ Research Manager(after_literature) → scientific_reviewer
→ ScientificReviewerAgent（5 个校验工具全部 ok，verdict=pass 经 audit_report 观察进入 state）
→ Research Manager(after_review) → report_generator → finish
```

5 次 Manager 决策全部 `source=llm`，requested_route == route，理由均引用真实 state 键值（has_fastq=false、pipeline_status=analysis_success、n_terms=0、verdict=pass 等）。事件区间 17:20:55→17:27:29（约 394s，含两次人工中断），139 事件，25 次工具调用。**最终三格式报告（markdown/html/pdf）全部生成**，PubMed 证据 6 条。

## 14. LLM/fallback/error/invalid-route/repeat-guard 统计（全部来自真实事件 dump）

| 运行 | 决策数 | llm | deterministic_no_llm | llm_error | invalid_route | repeat_guard | safety_override | 终态 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Task A（counts，LLM 开） | 5 | 5 | 0 | 0 | 0 | 0 | 0 | **completed** |
| FASTQ 任务（LLM 开） | 2 | 2 | 0 | 0 | 0 | 0 | 0 | needs_attention（诚实停止） |
| 降级任务（LLM 关） | 5 | 0 | 5 | 0 | 0 | 0 | 0 | needs_attention（诚实停止） |
| mock 压测（单元级） | 7 | — | 1(no_call)+1(llm_error)+1(no_llm) | 1 | 2 | 0 | 2 | 全部按预期 |

审计字段核对：每条真实 `manager_decision` 事件均含 `requested_route`（requested_stage）、`route`（next_stage）、`reason`、`source`、`stage_visits`、`stage_visit_limit`、`checkpoint`，且可通过 `GET /api/tasks/{id}/events` 取得（前端可查询）。每次决策后图实际进入对应节点（agent_handoff 可核对）。

## 15. 最终报告是否生成

**生成**。Task A `task_status=completed`，`reports/` 下 markdown（8200 字符）+ html + pdf 三格式落盘，报告含研究问题、PyDESeq2 引擎与版本、400/40 显著基因统计、top 基因表、文献证据与局限性章节（"NOT R…" 与 Limitations 结构由报告模板保证）。降级任务与 FASTQ 任务按设计**未**生成报告（分别停于 reviewer recovery 与 Galaxy 配置缺失），属诚实停止而非缺陷。

## 16. 发现的问题及复现方式

**16.1（预存，非本轮引入）确定性模式下 test_api_e2e 全链路测试失败**
- 复现：仓库根 `python -m pytest tests/test_api_e2e.py::test_end_to_end_path_b_with_checkpoint_and_approval -q` → 失败于 `final.get("report_path")` 为 None。
- 回归界定：`git worktree add /tmp/wt_1c94633 1c94633` 后运行同一测试 → **完全相同失败** → 与本轮 5 个提交无关。
- 根因：Reviewer 确定性计划需 6 次决策（5 工具 + finish）而 `max_tool_rounds=5`（`backend/agents/graph.py` AGENT_DEFS / `backend/agents/react.py` _reviewer）；叠加第 16.2 节环境层。LLM 模式下 verdict 经 `audit_report` 观察由 `_harvest` 写入 state（review_verdict=pass），主流程不受阻；确定性模式则诚实停止于 after_review→recovery。
- 位置：`backend/agents/react.py`（DeterministicPolicy._reviewer + ReActRunner 轮数循环）、`backend/agents/graph.py`（AGENT_DEFS[REVIEWER].max_tool_rounds=5）。

**16.2（预存环境问题，上轮已记录为 P5，本轮补充精确定位）anndata Settings 读取 `.env` 祖先链**
- 复现：任意 CWD 若其**目录祖先**存在 `.env`（本沙盒 `/home/z/my-project/.env` 与 `bioagent/.env`），`from pydeseq2.dds import DeseqDataSet` 即抛 `ValidationError(extra_forbidden)`（scverse_misc `Settings.__init_subclass__` 的 `env_file=find_dotenv(usecwd=True)` 沿目录树向上查找；OS 环境变量不受影响）。`import pydeseq2` 本身不触发（anndata 在 `pydeseq2.dds` 子模块才被惰性导入）。
- 影响：从仓库内运行 pytest / 服务会破坏 `run_pydeseq2`；从无 `.env` 祖先的 CWD 启动则一切正常。两分支同样存在。
- 建议（供后续处理，本轮未改）：deseq2 工具内导入前临时隔离 CWD，或部署文档注明启动目录要求。

**16.3（观察项）LLM 模式下多个 Agent 以 max_rounds_reached 收尾**
- Task A 中 Planner（3/3）、WorkflowExecution（6/6）、Literature（5/5）、Reviewer（5/5）均打满轮数上限，但结果都经工具观察进入 state，主流程不受影响；代价是多消耗 LLM 轮次。与 16.1 同根（确定性计划步数 == 轮数上限时，模型没有"最后一次 finish"机会；LLM 模式靠观察通道兜底）。
- 复现：`GET /api/tasks/task_d0779acd017b4d4683fb/events` 中各 agent_completed 的 stop_reason。

**16.4（观察项）Task A 未生成 reactome_artifact**
- Evidence Agent 第一阶段 2 轮即 `agent_decided_finish`（GO + summarize），未调用 run_reactome_enrichment —— 属 ReAct 动态决策范围，非缺陷；若希望强制双库，可在 Evidence 提示词或确定性计划中约束（本轮未改）。

**16.5（观察项，测试夹具类）合成 FASTQ 首版数据格式错误导致 QC blocked**
- 首次 FASTQ 运行 QC 以 "Sequence/quality length mismatch" 诚实拦截（序列 28bp vs 质量 30bp，我的生成器笔误）。修正生成器后 QC 通过 —— QC 护栏按预期工作；记录以说明首次 FASTQ 任务 `task_d7e56a26f73f443889e2`（已 cancel）非代码问题。

**16.6（环境操作记录，非项目问题）**
- 沙盒注入 `DATABASE_URL=file:…` 与项目 sqlite URL 冲突 → 启动时以绝对 sqlite 路径显式覆盖（OS env 优先于 .env，属 pydantic-settings 标准行为）。
- 后台服务经双 fork 守护（`scripts/daemon_start.py`）启动，测试期间进程存活正常。

---

## 最终结论

| 项 | 结论 | 依据 |
| --- | --- | --- |
| **P0/P3** | **PASS** | 单元 25/25；真实 E2E 中 enrichment summary 完整进入 State 与 Manager 视野，after_enrichment 决策理由逐字引用 summary，零显著条目被正确解读并继续 literature（未错误 recovery） |
| **P1** | **PASS** | 单元 19/19（第三次请求 → deterministic_repeat_guard → supervisor_recovery、计数不增）；after_review 循环在第 3 次同阶段被拦截；正常流程零误伤；12 次真实决策审计字段齐全 |
| **P2/P6** | **PASS** | 5 种错误 interrupt 全部 HTTP 409 且五项零副作用；正确 interrupt 200 + 回答保存 + Approval + resume + QC 重跑不跳步 |
| **P4** | **PASS** | mock 压测全过（白名单/语义覆盖/图级白名单），工具层零改动，FASTQ 自然 E2E 授权门完好，无授权时远程上传零执行 |
| **Real LLM E2E** | **PASS** | task_d0779acd017b4d4683fb **completed**：5/5 决策 source=llm、三格式报告生成、6 条文献证据、PyDESeq2 真实执行；降级运行 5/5 deterministic_no_llm 无伪装 |
| **GPT2 interview readiness** | **PASS** | 闭环 State→Observation→Manager(LLM)→阶段→Specialist ReAct→Tool→State→Manager 全程有可审计事件；决策随状态变化；降级/护栏/恢复行为均可现场演示；唯一演示注意点：确定性模式会诚实停在 Reviewer（16.1），演示时使用 LLM 模式即可 |

**遗留（不阻塞，供后续迭代）**：16.1 Reviewer 轮数上限与确定性计划步数不匹配（建议 `max_tool_rounds=6` 或压缩确定性计划）；16.2 部署目录/`.env` 祖先问题（建议 deseq2 工具内隔离 CWD）；16.3 轮数打满的多余 LLM 消耗；16.4 reactome 动态跳过是否需要产品层约束。

**验证合规声明**：本轮未修改任何项目代码、未提交、未推送；仓库工作区保持 clean（`git status` 无变更）；唯一 DB 写入为 2 次构造 409 测试状态的夹具操作（写入前留证、写入后立即恢复原值）。
