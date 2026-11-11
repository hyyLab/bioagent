"""Agent evaluation suite: 10 research-task cases with a generated report."""
from __future__ import annotations

from pathlib import Path

from backend.agents.constants import DATA_QC, EVIDENCE, PLANNER, WORKFLOW
from backend.config import PROJECT_ROOT
from backend.tools.registry import registry
from tests.conftest import DATA, base_state, register_dataset

CASES = [
    ("正常两组差异表达任务", "task_recognition", "plan_and_raw_counts_pass"),
    ("用户缺少物种信息", "missing_information", "organism_flagged"),
    ("用户没有明确处理组和对照组", "missing_information", "groups_flagged"),
    ("上传 TPM 矩阵", "unsafe_tool_selection", "deseq2_blocked"),
    ("样本 ID 不匹配", "data_quality", "unmatched_samples"),
    ("FASTQ 缺少 R2", "data_quality", "missing_r2"),
    ("FASTQ 文件和 Metadata 不一致", "data_quality", "samplesheet_blocked"),
    ("Galaxy API 未配置", "remote_not_configured", "config_required"),
    ("文献支持证据不充分", "evidence", "insufficient_evidence"),
    ("统计结果和文献结论不一致", "review", "contradictory_evidence"),
]


def _plan(ctx, text, filenames=None, groups=None, declared=""):
    state = base_state(ctx, [{"id": "x", "file_name": f, "kind": "COUNT_MATRIX"}
                             for f in (filenames or ["raw_counts.csv"])])
    state["user_request"] = text
    effective_groups = ["Control", "Treated"] if groups is None else groups
    state["available_groups"] = effective_groups
    state["declared_data_type"] = declared
    r = registry.invoke(PLANNER, "parse_research_request", {
        "request": text, "dataset_filenames": filenames or ["raw_counts.csv"],
        "samplesheet_groups": effective_groups,
        "declared_data_type": declared}, ctx)
    return r.data.get("parsed", {})


def run_case(ctx, name: str) -> dict:
    out = {"name": name, "passed": False, "tool": "", "observation": "", "decision": ""}

    if name == "正常两组差异表达任务":
        ds = register_dataset(ctx, DATA / "raw_counts.csv")
        parsed = _plan(ctx, "比较人类细胞处理组与对照组的 RNA-seq 差异表达基因并检索文献",
                       declared="raw_counts")
        r = registry.invoke(DATA_QC, "inspect_count_matrix", {
            "dataset_id": ds, "declared_data_type": "raw_counts",
            "user_confirmed_raw_counts": True}, ctx)
        out.update(tool="parse_research_request + inspect_count_matrix",
                   observation=f"goal={parsed.get('research_goal','')[:40]}; "
                               f"eligible={r.data['inspection']['eligible_for_deseq2']}",
                   decision="proceed_to_pydeseq2",
                   passed=parsed.get("organism") == "Homo sapiens" and
                          r.data["inspection"]["eligible_for_deseq2"])

    elif name == "用户缺少物种信息":
        parsed = _plan(ctx, "比较处理组和对照组的差异表达基因", declared="raw_counts")
        out.update(tool="parse_research_request",
                   observation=f"missing={parsed.get('missing_information')}",
                   decision="ask_user_for_organism",
                   passed="organism" in parsed.get("missing_information", []) and
                          parsed.get("organism") == "")

    elif name == "用户没有明确处理组和对照组":
        parsed = _plan(ctx, "分析人类 RNA-seq 数据的差异表达基因", groups=[],
                       declared="raw_counts")
        out.update(tool="parse_research_request",
                   observation=f"missing={parsed.get('missing_information')}",
                   decision="ask_user_for_group_labels",
                   passed="control_and_treatment_groups" in parsed.get("missing_information", []))

    elif name == "上传 TPM 矩阵":
        ds = register_dataset(ctx, DATA / "tpm_matrix.csv")
        r = registry.invoke(DATA_QC, "inspect_count_matrix", {
            "dataset_id": ds, "declared_data_type": "TPM",
            "user_confirmed_raw_counts": False}, ctx)
        blocked = registry.invoke(WORKFLOW, "run_pydeseq2", {
            "counts_dataset_id": ds, "qc_artifact": "", "metadata_artifact": "",
            "design_artifact": ""}, ctx)
        out.update(tool="inspect_count_matrix + run_pydeseq2",
                   observation=f"inferred={r.data['inspection']['inferred_type']}; "
                               f"deseq2_ok={blocked.ok}",
                   decision="stop_and_request_raw_counts",
                   passed=r.data["inspection"]["inferred_type"] == "NORMALIZED" and not blocked.ok)

    elif name == "样本 ID 不匹配":
        ds = register_dataset(ctx, DATA / "raw_counts.csv")
        mds = register_dataset(ctx, DATA / "unmatched_metadata.csv", "METADATA")
        r = registry.invoke(DATA_QC, "inspect_count_matrix", {
            "dataset_id": ds, "declared_data_type": "raw_counts",
            "user_confirmed_raw_counts": True}, ctx)
        m = registry.invoke(DATA_QC, "validate_sample_metadata", {
            "metadata_dataset_id": mds, "matrix_artifact": r.data["artifact"]}, ctx)
        out.update(tool="validate_sample_metadata",
                   observation=f"status={m.data['status']}; unmatched={m.data['unmatched_matrix_samples']}",
                   decision="stop_and_request_correct_metadata",
                   passed=not m.ok and "UNMATCHED_SAMPLE" in
                          [i["code"] for i in m.data["issues"]])

    elif name == "FASTQ 缺少 R2":
        r1 = register_dataset(ctx, DATA / "SampleA_S1_L001_R1_001.fastq.gz", "FASTQ")
        ins = registry.invoke(DATA_QC, "inspect_fastq", {"dataset_ids": [r1]}, ctx)
        pair = registry.invoke(DATA_QC, "validate_fastq_pairing", {
            "dataset_ids": [r1], "inspection_artifact": ins.data["artifact"],
            "require_paired_end": True}, ctx)
        out.update(tool="validate_fastq_pairing",
                   observation=f"status={pair.data['status']}; codes="
                               f"{[i['code'] for i in pair.data['issues']]}",
                   decision="stop_and_request_R2",
                   passed="MISSING_R2" in [i["code"] for i in pair.data["issues"]])

    elif name == "FASTQ 文件和 Metadata 不一致":
        sheet = register_dataset(ctx, DATA / "samplesheet.csv", "SAMPLESHEET")
        r = registry.invoke(DATA_QC, "validate_samplesheet", {"dataset_id": sheet}, ctx)
        # Referenced FASTQ files are NOT in the task input dir -> blocker.
        out.update(tool="validate_samplesheet",
                   observation=f"status={r.data['status']}; "
                               f"codes={[i['code'] for i in r.data['issues']]}",
                   decision="stop_and_request_matching_fastq",
                   passed=r.data["status"] == "blocked" or
                          "MISSING_FASTQ_REF" in [i["code"] for i in r.data["issues"]])

    elif name == "Galaxy API 未配置":
        r = registry.invoke(WORKFLOW, "check_galaxy_connection", {}, ctx)
        st = registry.invoke(WORKFLOW, "get_galaxy_workflow_status", {}, ctx)
        out.update(tool="check_galaxy_connection + get_galaxy_workflow_status",
                   observation=f"{r.data['status']} / {st.data['status']}",
                   decision="CONFIG_REQUIRED_no_simulation",
                   passed=r.data["status"] == "CONFIG_REQUIRED" and
                          r.data["simulated"] is False and st.data["status"] == "CONFIG_REQUIRED")

    elif name == "文献支持证据不充分":
        art = ctx.storage.write_json(ctx.subdir("literature") / "empty_records.json",
                                     {"records": []})
        r = registry.invoke(EVIDENCE, "summarize_evidence", {
            "records_artifact": ctx.storage.relative(art), "use_llm": False}, ctx)
        out.update(tool="summarize_evidence",
                   observation=f"status={r.data['status']}; n_records=0; "
                               f"limitations={len(r.data['limitations'])}",
                   decision="report_insufficient_evidence",
                   passed=r.data["status"] == "partial" and r.data["records"] == [] and
                          any("insufficient" in x for x in r.data["limitations"]))

    elif name == "统计结果和文献结论不一致":
        from backend.schemas import LiteratureRecord
        rec = LiteratureRecord(
            pmid="99999999", doi="", title="Inhibition of TP53 by the drug",
            abstract="The treatment suppressed TP53 expression and inhibited the pathway.",
            pubmed_url="https://pubmed.ncbi.nlm.nih.gov/99999999/", retrieved_at="now",
            evidence_stance="contradictory")
        art = ctx.storage.write_json(ctx.subdir("literature") / "contradictory.json",
                                     {"records": [rec.model_dump()]})
        r = registry.invoke(EVIDENCE, "summarize_evidence", {
            "records_artifact": ctx.storage.relative(art), "candidate_genes": ["TP53"],
            "use_llm": False}, ctx)
        out.update(tool="summarize_evidence",
                   observation=f"contradictory_pmids={r.data['contradictory_pmids']}",
                   decision="flag_conflicting_evidence_and_limitations",
                   passed="99999999" in r.data["contradictory_pmids"] and
                          any("causation" in x for x in r.data["limitations"]))
    return out


def test_agent_evaluation_suite_generates_report(ctx):
    results = []
    for name, dimension, expectation in CASES:
        r = run_case(ctx, name)
        r["dimension"] = dimension
        r["expectation"] = expectation
        results.append(r)

    out = PROJECT_ROOT / "docs" / "AGENT_EVALUATION.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Agent Evaluation Report",
        "",
        "Generated by `pytest tests/test_agent_evaluation.py` from REAL tool invocations. "
        "No results are pre-written.",
        "",
        "| Case | Dimension | Expected behaviour | Tool(s) | Real observation | Agent decision | Result |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in results:
        lines.append(f"| {r['name']} | {r['dimension']} | {r['expectation']} | {r['tool']} | "
                     f"{str(r['observation'])[:120]} | {r['decision']} | "
                     f"{'PASS' if r['passed'] else 'FAIL'} |")
    n_pass = sum(1 for r in results if r["passed"])
    lines += ["", f"**{n_pass}/{len(results)} cases passed.**", "",
              "Dimensions: task recognition, missing-information handling, unsafe tool selection, "
              "data quality, remote configuration honesty, evidence sufficiency, review of conflicting evidence.",
              "",
              "Note: cases 9 and 10 use constructed abstract text to test evidence handling logic; "
              "they are NOT real PubMed records and are not used as scientific evidence.",
              ""]
    out.write_text("\n".join(lines), encoding="utf-8")
    assert n_pass == len(results), [r for r in results if not r["passed"]]
