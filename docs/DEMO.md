# 面试演示指南（Demo Script）

## 演示前准备

```powershell
# 终端 1：后端
cd backend
.\.venv\Scripts\Activate.ps1
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000

# 终端 2：前端
cd frontend
npm run dev
```

准备测试数据（仓库自带）：

- `test_data/raw_counts_demo.csv` — 556 基因 × 6 样本（3 对照 / 3 处理）合成计数矩阵，植入 45 个细胞周期/DNA 损伤相关上调基因与 25 个下调基因（`planted_de_genes.json` 记录答案）。
- `test_data/metadata_demo.csv` — 样本分组与批次。
- `test_data/tpm_matrix.csv` — TPM 归一化矩阵（用于反向演示阻断）。

## 演示流程（约 6 分钟）

### 1. 提出真实科研任务（自然语言）

Dashboard → Projects → 创建项目（物种 Homo sapiens）→ 上传两个 CSV → 在「发起研究任务」粘贴：

> 请帮我分析这批药物处理实验的 RNA-seq 数据，比较处理组与对照组的差异表达基因，找出受影响的主要生物学通路，并检索相关文献。

### 2. Supervisor 接收 + Planner 生成方案

进入 Workspace。左侧 Research Assistant 展示用户任务与生成的结构化方案（LLM 模式下由 ResearchPlannerAgent 真实调用 `parse_research_request` / `build_research_plan` 完成）。右侧「方案确认」标签展示 Plan JSON——**方案确认门**：确认前系统不执行任何统计。

### 3. Data & QC Agent 检查数据

确认方案后，Trace 中依次出现：

```
Tool: inspect_count_matrix   → Observation: 556 genes × 6 samples, all checks ok
Tool: validate_sample_metadata → Observation: 6 samples, groups {control:3, treated:3}
Tool: check_experimental_design → Observation: full rank, no batch confounding
```

### 4. Workflow Execution Agent 执行真实分析

```
Tool: run_pydeseq2           → Observation: 62 significant genes (42 up / 20 down)
Tool: generate_rnaseq_plots  → Observation: 7 plots generated
```

LLM 模式下能看到决策依据，例如：“PyDESeq2分析已完成，成功识别62个差异表达基因(42个上调，20个下调)。现在需要生成RNA-seq分析图表”——**这体现了 Observation 驱动下一步的真实 ReAct 循环**。

### 5. Biology & Evidence Agent

```
Tool: run_go_enrichment(up)   → DNA replication 5.1e-20, mitotic cell cycle ...
Tool: run_go_enrichment(down) → （无显著结果时如实报告）
Tool: run_reactome_enrichment → R-HSA-69278 Cell Cycle, Mitotic ...
Tool: search_pubmed × N → fetch_pubmed_details → summarize_evidence
```

### 6. Scientific Reviewer + 报告

Reviewer 逐项验证元数据/统计/富集/引用，输出 `pass_with_notes` 与局限性清单。报告标签可下载 Markdown/HTML/PDF。

### 7. 结果展示

- 「图表」标签：7 张 PNG（火山图、PCA、热图…），每张带数据文件链接。
- 「差异表达」标签：可搜索/排序/分页/下载 CSV 的真实 DESeq2 结果表。
- 「GO/Reactome 富集」：API 原始返回（含原始 p 与校正 p）。
- 「证据中心」：真实 PMID/DOI/年份/链接 + 摘要提及基因打分 + “abstract only” 标注。

### 8. 反向演示（体现安全设计）

1. 新建项目上传 `tpm_matrix.csv` → 系统阻断：*"matrix appears to be normalized expression… NOT allowed on TPM/FPKM"*，等待用户确认；回答“这份数据确实是TPM” → 任务诚实终止，未执行任何统计。
2. 上传 FASTQ 但未配置 Galaxy → Supervisor 如实返回 `CONFIG_REQUIRED`，不伪造远程执行。
3. 方案确认点选择“否决” → 任务终止且不产生任何分析文件。
4. 取消运行中的任务 → Agent Trace 记录取消与远程清理状态。

## 面试要点速查

| 面试点 | 在哪里展示 |
|---|---|
| 自然语言任务理解 | Planner 的 ResearchPlan JSON + 补充问题 |
| Tool Calling / ReAct 循环 | Agent Trace 的 thought → tool → observation 轨迹 |
| Supervisor 调度与 Handoff | agent_handoff 事件、Agent 状态条 |
| Structured State | 「方案确认」标签的 Plan/审批/参数 |
| Checkpoint | 重启后端后任务自动从断点恢复（演示：审批前重启） |
| Human-in-the-loop | 方案确认 / FASTQ 上传授权 / TPM 阻断三道门 |
| 外部 API 集成 | g:Profiler / Reactome / PubMed 真实调用与 Observation |
| RAG | 证据中心的 FTS5 检索打分与摘要证据 |
| 科研结果审核 | Reviewer 的逐项校验与 verdict |
| 安全 | 工具白名单、Pydantic 校验、路径穿越拦截、密钥脱敏 |
