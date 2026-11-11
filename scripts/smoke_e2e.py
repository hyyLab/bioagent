"""End-to-end smoke test / demo driver through the REST API.

Usage:
    python scripts/smoke_e2e.py [--with-approval-wait]

Flow: create project -> upload demo data -> create task -> wait for plan+QC
-> approve -> wait for full pipeline -> print results/evidence/report summary.
Works in deterministic mode (LLM_PROVIDER=none) or LLM ReAct mode.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import requests

BASE = "http://127.0.0.1:8000/api"
TEST_DATA = Path(__file__).resolve().parent.parent / "test_data"
TIMEOUT = 30


def wait_status(task_id: str, statuses: set[str], timeout: float, poll: float = 1.0) -> dict:
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        r = requests.get(f"{BASE}/tasks/{task_id}", timeout=TIMEOUT)
        task = r.json()
        if task["task_status"] != last:
            print(f"  status: {task['task_status']} (stage={task['current_stage']})")
            last = task["task_status"]
        if task["task_status"] in statuses:
            return task
        time.sleep(poll)
    raise TimeoutError(f"task did not reach {statuses} within {timeout}s (last={last})")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--timeout", type=float, default=900)
    args = ap.parse_args()

    print("== 1. health ==")
    h = requests.get(f"{BASE}/health", timeout=TIMEOUT).json()
    print(json.dumps(h, indent=1, ensure_ascii=False))

    print("== 2. create project ==")
    proj = requests.post(f"{BASE}/projects", json={
        "name": f"Demo Drug Study {int(time.time())}",
        "description": "药物处理 HepG2 细胞 RNA-seq 差异表达研究（合成数据）",
        "organism": "Homo sapiens",
    }, timeout=TIMEOUT).json()
    pid = proj["id"]
    print("project:", pid)

    print("== 3. upload datasets ==")
    with open(TEST_DATA / "raw_counts_demo.csv", "rb") as f:
        ds1 = requests.post(f"{BASE}/projects/{pid}/datasets",
                            files=[("files", ("raw_counts_demo.csv", f, "text/csv"))],
                            data={"file_type": "count_matrix"}, timeout=120).json()
    with open(TEST_DATA / "metadata_demo.csv", "rb") as f:
        ds2 = requests.post(f"{BASE}/projects/{pid}/datasets",
                            files=[("files", ("metadata_demo.csv", f, "text/csv"))],
                            data={"file_type": "metadata"}, timeout=120).json()
    print("datasets:", ds1, ds2)

    print("== 4. create research task ==")
    task = requests.post(f"{BASE}/tasks", json={
        "project_id": pid,
        "research_question": ("我想研究某种药物对人类细胞基因表达的影响。我已准备好RNA-seq数据，"
                              "请比较处理组(treated)和对照组(control)的差异表达基因，"
                              "分析受到影响的主要生物学通路，并检索相关文献，帮我判断结果是否有生物学意义。"),
        "task_name": "Demo: drug vs control DE",
        "group_column": "condition",
        "control_label": "control",
        "treatment_label": "treated",
        "batch_column": "",
    }, timeout=TIMEOUT).json()
    tid = task["id"]
    print("task:", tid)

    print("== 5. wait for plan + QC ==")
    task = wait_status(tid, {"waiting_approval", "waiting_user", "failed", "completed"}, args.timeout)
    if task["task_status"] == "waiting_user":
        print("  NEEDS USER INPUT:", task.get("needs_user_input"))
        return 2
    print("  plan:", json.dumps(task.get("research_plan", {}), indent=1, ensure_ascii=False)[:800])

    print("== 6. approve plan ==")
    requests.post(f"{BASE}/tasks/{tid}/approve?comment=demo", timeout=TIMEOUT)

    print("== 7. wait for pipeline completion ==")
    task = wait_status(tid, {"completed", "failed", "cancelled"}, args.timeout, poll=2.0)
    print("  final status:", task["task_status"])
    if task["task_status"] != "completed":
        print("  error:", task.get("error_message"))
        return 1

    print("== 8. results ==")
    results = requests.get(f"{BASE}/tasks/{tid}/results", timeout=TIMEOUT).json()
    for k, v in results.items():
        print(f"  {k}: {len(v)} files")
    ev = requests.get(f"{BASE}/tasks/{tid}/evidence", timeout=TIMEOUT).json()
    print(f"  evidence records: {len(ev)}")
    rep = requests.get(f"{BASE}/tasks/{tid}/report", timeout=TIMEOUT).json()
    print(f"  reports: {[r['report_type'] for r in rep]}")
    agents = requests.get(f"{BASE}/tasks/{tid}/agents", timeout=TIMEOUT).json()
    print("  agents:", json.dumps(agents, indent=1, ensure_ascii=False)[:1200])
    print(f"\nFRONTEND VIEW: /workspace?project={pid}&task={tid}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
