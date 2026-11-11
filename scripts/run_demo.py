"""End-to-end interview demo (Path B) against a running backend.

Creates a project, uploads real synthetic test data, submits the research
question, waits for the human-approval interrupt, approves, then waits for the
final report. All statistics/results shown in the UI come from real tools.

Usage: python scripts/run_demo.py   (backend must be running on 127.0.0.1:8000)
"""
from __future__ import annotations

import time
from pathlib import Path

import requests

BASE = "http://127.0.0.1:8000/api"
DATA = Path(__file__).resolve().parent.parent / "tests" / "data"
QUESTION = (
    "我想研究某种药物对人类细胞基因表达的影响。我已经准备好了 RNA-seq 数据，"
    "请比较处理组和对照组的差异表达基因，分析受到影响的主要生物学通路，"
    "并检索相关文献，帮助我判断这些结果是否有生物学意义。"
)


def req(method: str, path: str, **kw):
    r = requests.request(method, BASE + path, timeout=30, **kw)
    r.raise_for_status()
    return r.json()


def main() -> None:
    try:
        cfg = req("GET", "/config")
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"Backend not reachable at {BASE}: {exc}")
    print(f"Runtime: llm_configured={cfg['llm_configured']}, "
          f"galaxy={cfg['galaxy_workflow_status']}, tools={cfg['tool_count']}")

    project = req("POST", "/projects", json={
        "name": "Demo · Drug-treated RNA-seq", "description": "Interview demonstration",
        "organism": "Homo sapiens"})
    pid = project["id"]
    print(f"Project: {pid}")

    # demo_counts.csv uses real gene symbols so the enrichment/PubMed APIs
    # can be demonstrated; the counts themselves are still synthetic.
    for filename, kind in (("demo_counts.csv", "COUNT_MATRIX"), ("metadata.csv", "METADATA")):
        p = DATA / filename
        if not p.is_file():
            raise SystemExit("Run `python scripts/make_test_data.py` first")
        with p.open("rb") as fh:
            r = requests.post(f"{BASE}/projects/{pid}/datasets",
                              files={"file": (filename, fh, "text/csv")},
                              data={"kind": kind}, timeout=60)
        r.raise_for_status()
        print(f"Uploaded {filename}: sha256={r.json()['sha256'][:16]}…")

    task = req("POST", "/tasks", json={
        "project_id": pid, "task_name": "Drug treatment differential expression",
        "research_question": QUESTION,
        "analysis_config": {"declared_data_type": "raw_counts",
                            "user_confirmed_raw_counts": True,
                            "padj_threshold": 0.05, "log2fc_threshold": 1.0}})
    tid = task["id"]
    print(f"Task: {tid}")

    def wait_for(target: set[str], timeout: int = 240) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            detail = req("GET", f"/tasks/{tid}")
            if detail["task_status"] in target:
                return detail
            time.sleep(1.5)
        raise SystemExit(f"Timeout waiting for {target}; last status: {detail['task_status']}")

    d = wait_for({"awaiting_plan_approval", "awaiting_user_input", "failed", "needs_attention"})
    if d["task_status"] == "awaiting_user_input":
        print("Agent requested more information:", d["checkpoint"].get("clarification_questions"))
        req("POST", f"/tasks/{tid}/provide-input", json={"answers": {
            "declared_data_type": "raw_counts", "user_confirmed_raw_counts": True}})
        d = wait_for({"awaiting_plan_approval", "failed", "needs_attention"})
    if d["task_status"] != "awaiting_plan_approval":
        raise SystemExit(f"Unexpected state: {d['task_status']} / {d.get('error_message')}")
    plan = d["research_plan"]
    print("Research plan awaiting approval:")
    print(f"  goal={plan.get('research_goal')}")
    print(f"  organism={plan.get('organism')} data={plan.get('data_input_type')}")
    print(f"  comparison={plan.get('comparison')}")
    req("POST", f"/tasks/{tid}/approve", json={"note": "Demo approval"})
    print("Approved. Waiting for real PyDESeq2 / enrichment / PubMed / review / report ...")

    final = wait_for({"completed", "failed", "needs_attention", "cancelled"}, timeout=420)
    print(f"Final status: {final['task_status']}")
    results = req("GET", f"/tasks/{tid}/results")
    meta = results.get("analysis_metadata") or {}
    print(f"Engine: {meta.get('engine')} {meta.get('engine_version')} "
          f"({meta.get('engine_note')})")
    print(f"Genes tested: {meta.get('summary', {}).get('n_genes_tested')}, "
          f"significant: {meta.get('summary', {}).get('n_significant')}")
    ev = req("GET", f"/tasks/{tid}/evidence")
    print(f"PubMed evidence records: {ev['n_records']}")
    rep = req("GET", f"/tasks/{tid}/report")
    print(f"Reports: {[f['report_type'] for f in rep['files']]}")
    print("\nOpen the UI:")
    print(f"  Workspace  http://localhost:5173  (select project/task)")
    print(f"  Trace      GET {BASE}/tasks/{tid}/events")
    print(f"  Results    GET {BASE}/tasks/{tid}/results")


if __name__ == "__main__":
    main()
