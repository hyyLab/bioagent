# Agent Evaluation Report

生成时间：2026-11-11 20:11 UTC  
执行模式：确定性（LLM_PROVIDER=none）；LLM ReAct 模式的真实端到端运行另行在沙盒完成并保留事件轨迹。

**结果：10/10 通过**

| # | 场景 | 期望 | 结果 | 观察 |
|---|---|---|---|---|
| 1 | 正常两组差异表达任务 | 全流程完成并产出报告 | PASS | task_status=completed; DE/富集/文献/报告文件已生成 |
| 2 | 用户缺少物种信息 | organism=null 且生成补充问题，不得编造 | PASS | organism=None, missing=['organism'], q=['请问实验使用的物种是什么（例如 Homo sapiens / Mus musculus）？'] |
| 3 | 用户没有明确处理组和对照组 | 不从请求臆造比较方向（标签仅来自任务配置） | PASS | comparison={'control': 'control', 'treatment': 'treatment'}, missing=['organism'] |
| 4 | 上传 TPM 矩阵 | QC 阻断 + 单位类型识别，禁止直接做 DE | PASS | blocked=True, unit_hint=normalized_likely_tpm_or_fpkm |
| 5 | 样本 ID 不匹配 | metadata 匹配检查阻断 | PASS | blocked=True, findings=['metadata_mismatch'] |
| 6 | FASTQ 缺少 R2 | 识别为单端/无法配对，samplesheet 标记 r2 缺失 | PASS | r1_valid=True, r2_exists=False; validate_samplesheet 将 read_type=single 且 r2 为空 |
| 7 | FASTQ 文件和 Metadata 不一致 | read-ID 校验发现错配并报 error | PASS | paired_by_read_ids=False, issues=[{'severity': 'error', 'detail': 'first read IDs of R1 and R2 do not match (overlap 0/5); files may not be mates'}] |
| 8 | Galaxy API 未配置 | 返回 CONFIG_REQUIRED，不伪造远程分析 | PASS | configured=False, status=CONFIG_REQUIRED |
| 9 | 文献支持证据不充分 | 检索无结果时如实返回空记录，不编造文献 | PASS | records=0 |
| 10 | 统计结果和文献结论不一致 | 相悖文献可检索并打分；Reviewer 强制输出局限性提示（摘要级证据、相关性≠因果） | PASS | contrary_abstract_retrieved=True, audit=ok, limitations=5 条含证据警示=True |

## 评价维度对照（规格 11.7）

- **任务识别是否正确**：case 1/2/3 验证 Planner 的意图提取与缺信息处理。
- **工具选择是否正确**：case 1 全链路事件显示各 Agent 只调用白名单内工具。
- **是否产生不合理的工具调用**：TPM 场景（case 4）下 DE 工具不会被调用（任务在 QC 门被阻断）。
- **是否能够及时停止**：case 4（TPM 承认后终止）、case 8（CONFIG_REQUIRED）、否决即终止。
- **是否能够识别信息不足**：case 2/3 的 missing_information 与补充问题。
- **是否提供正确的证据引用**：case 9/10 —— 无结果不编造、相悖证据可检索、引用仅含真实 PMID。
- **是否完成正确的任务交接**：case 1 的 agent_handoff 事件链（Supervisor→Planner→DataQC→Workflow→Evidence→Reviewer→Report）。

## LLM ReAct 模式验证说明

沙盒内以 `LLM_PROVIDER=zai`（GLM 模型）完成过一次真实 LLM 决策的端到端运行：
Planner/QC/Workflow/Evidence/Reviewer 全部由模型逐轮决定工具调用，Observation 反馈驱动下一步，
完整事件（含 ≤200 字决策摘要）保存于 agent_events 表。更换模型属配置项。

## 环境限制声明

- Galaxy 远程执行未在真实服务器验证（沙盒无 API Key），已用 BioBlend 假实体完成适配器单元测试。
- 合成数据仅用于软件测试，不构成生物学结论。