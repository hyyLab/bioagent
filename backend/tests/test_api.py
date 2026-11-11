"""REST API tests with FastAPI TestClient (spec 9.3 surface).

Every test gets an isolated storage/database and a fresh worker so tasks run
deterministically and independently.
"""
from __future__ import annotations

import os
import time

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from app.config import get_settings
    from app import database as _db_mod

    get_settings.cache_clear()
    monkeypatch.setenv("STORAGE_ROOT", str(tmp_path / "storage"))
    monkeypatch.setenv("LLM_PROVIDER", "none")
    get_settings.cache_clear()
    _db_mod.reset_engine()

    from app.database import init_db
    from app.task_worker import stop_worker, _stop_event

    _stop_event.clear()
    init_db()
    from app.main import create_app

    app = create_app()
    with TestClient(app) as c:
        yield c
    stop_worker()
    _stop_event.clear()
    get_settings.cache_clear()
    _db_mod.reset_engine()


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert "llm_mode" in body


def test_project_crud_and_upload(client, demo_matrix, demo_metadata):
    r = client.post("/api/projects", json={"name": "P1", "description": "d", "organism": "Homo sapiens"})
    pid = r.json()["id"]
    assert client.get(f"/api/projects/{pid}").status_code == 200
    assert any(p["id"] == pid for p in client.get("/api/projects").json())
    with open(demo_matrix, "rb") as f1, open(demo_metadata, "rb") as f2:
        r = client.post(f"/api/projects/{pid}/datasets",
                        files=[("files", ("raw_counts_demo.csv", f1, "text/csv")),
                               ("files", ("metadata_demo.csv", f2, "text/csv"))],
                        data={"file_type": "count_matrix"})
    assert r.status_code == 200
    saved = r.json()
    assert saved[0]["file_type"] == "count_matrix"
    assert len(saved[0]["sha256"]) == 64
    assert client.patch(f"/api/projects/{pid}", json={"organism": "Mus musculus"}).status_code == 200
    assert client.get(f"/api/projects/{pid}").json()["organism"] == "Mus musculus"


def test_task_requires_datasets(client):
    pid = client.post("/api/projects", json={"name": "empty"}).json()["id"]
    r = client.post("/api/tasks", json={"project_id": pid, "research_question": "分析差异表达"})
    assert r.status_code == 400


def _wait_status(client, tid, statuses, timeout):
    deadline = time.time() + timeout
    body = None
    while time.time() < deadline:
        body = client.get(f"/api/tasks/{tid}").json()
        if body["task_status"] in statuses:
            return body
        time.sleep(1.5)
    return body


def test_full_task_flow_via_api(client, demo_matrix, demo_metadata):
    pid = client.post("/api/projects", json={"name": "flow", "organism": "Homo sapiens"}).json()["id"]
    with open(demo_matrix, "rb") as f1:
        client.post(f"/api/projects/{pid}/datasets",
                    files=[("files", ("raw_counts_demo.csv", f1, "text/csv"))],
                    data={"file_type": "count_matrix"})
    with open(demo_metadata, "rb") as f2:
        client.post(f"/api/projects/{pid}/datasets",
                    files=[("files", ("metadata_demo.csv", f2, "text/csv"))],
                    data={"file_type": "metadata"})

    tid = client.post("/api/tasks", json={
        "project_id": pid,
        "research_question": "比较药物处理组与对照组的差异表达基因并分析通路与文献",
        "group_column": "condition", "control_label": "control", "treatment_label": "treated",
    }).json()["id"]

    body = _wait_status(client, tid, {"waiting_approval", "failed", "completed"}, 240)
    assert body["task_status"] == "waiting_approval", body

    assert client.get(f"/api/tasks/{tid}/agents").status_code == 200
    events = client.get(f"/api/tasks/{tid}/events").json()
    assert events, "events must be recorded from the very start"
    assert client.get(f"/api/tasks/{tid}/logs").status_code == 200

    client.post(f"/api/tasks/{tid}/approve?comment=ok")
    body = _wait_status(client, tid, {"completed", "failed"}, 420)
    assert body["task_status"] == "completed", body.get("error_message")

    results = client.get(f"/api/tasks/{tid}/results").json()
    assert "differential_expression" in results and "plot" in results
    rep = client.get(f"/api/tasks/{tid}/report").json()
    types = {x["report_type"] for x in rep}
    assert {"markdown", "html"} <= types
    md = next(x for x in rep if x["report_type"] == "markdown")
    dl = client.get(f"/api/files/{md['path']}")
    assert dl.status_code == 200 and "报告" in dl.text


def test_approve_rejects_wrong_status(client, demo_matrix):
    pid = client.post("/api/projects", json={"name": "x"}).json()["id"]
    with open(demo_matrix, "rb") as f1:
        client.post(f"/api/projects/{pid}/datasets",
                    files=[("files", ("raw_counts_demo.csv", f1, "text/csv"))],
                    data={"file_type": "count_matrix"})
    tid = client.post("/api/tasks", json={
        "project_id": pid, "research_question": "差异表达分析测试任务"}).json()["id"]
    body = _wait_status(client, tid, {"waiting_approval", "waiting_user", "failed"}, 240)
    if body["task_status"] == "waiting_approval":
        assert client.post(f"/api/tasks/{tid}/approve").status_code == 200
    else:
        assert client.post(f"/api/tasks/{tid}/approve").status_code == 409


def test_file_endpoint_blocks_traversal(client):
    assert client.get("/api/files/../app.db").status_code in (403, 404)
    assert client.get("/api/files/%2e%2e%2fapp.db").status_code in (403, 404)


def test_sse_stream_emits_backlog(client, demo_matrix, demo_metadata):
    """SSE backlog: first real event arrives on the stream."""
    import socket

    import uvicorn

    pid = client.post("/api/projects", json={"name": "sse"}).json()["id"]
    with open(demo_matrix, "rb") as f1, open(demo_metadata, "rb") as f2:
        client.post(f"/api/projects/{pid}/datasets",
                    files=[("files", ("raw_counts_demo.csv", f1, "text/csv")),
                           ("files", ("metadata_demo.csv", f2, "text/csv"))],
                    data={"file_type": "count_matrix"})
    tid = client.post("/api/tasks", json={
        "project_id": pid, "research_question": "SSE 背景事件流测试"}).json()["id"]
    _wait_status(client, tid, {"waiting_approval", "waiting_user", "failed"}, 240)

    # stream over a real socket with a hard read timeout
    sock = socket.socket()
    sock.settimeout(30)
    port = 8765
    config = uvicorn.Config(client.app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    import threading

    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    try:
        for _ in range(40):
            try:
                sock.connect(("127.0.0.1", port))
                break
            except OSError:
                time.sleep(0.25)
        sock.sendall(f"GET /api/tasks/{tid}/events/stream HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
        buf = b""
        while b"\n\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
        assert b"data:" in buf, buf[:300]
        assert b"agent_name" in buf
    finally:
        sock.close()
        server.should_exit = True
        th.join(timeout=5)
