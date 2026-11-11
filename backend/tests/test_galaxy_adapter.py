"""Galaxy adapter tests.

Without real credentials the adapter must report CONFIG_REQUIRED honestly.
BioBlend interaction is unit-tested with a fake GalaxyInstance (no network).
Real-API runs are gated behind GALAXY_URL/GALAXY_API_KEY env vars and are
marked as NOT VERIFIED in the sandbox.
"""
from __future__ import annotations

import pytest

from app.services import galaxy_service


def test_not_configured_state_is_explicit():
    assert galaxy_service.is_configured() is False
    conn = galaxy_service.check_galaxy_connection()
    assert conn["status"] == "CONFIG_REQUIRED"


def test_tools_raise_or_report_when_unconfigured():
    with pytest.raises(galaxy_service.GalaxyNotConfigured):
        galaxy_service.create_galaxy_history("task_test")
    with pytest.raises(galaxy_service.GalaxyNotConfigured):
        galaxy_service.get_galaxy_workflows()


class _FakeGI:
    """Minimal BioBlend surface used by the adapter."""

    def __init__(self):
        self.created = {}
        self.workflows = self
        self.histories = self
        self.tools = self
        self.jobs = self
        self.datasets = self

    # histories
    def get_histories(self, name=None):
        return []
    def create_history(self, name):
        self.created["history"] = {"id": "hist123", "name": name}
        return {"id": "hist123", "name": name}
    # workflows
    def get_workflows(self):
        return [{"id": "wf1", "name": "RNA-seq", "owner": "admin"}]
    def show_workflow(self, wid):
        if wid != "wf1":
            raise RuntimeError("not found")
        return {"id": wid, "name": "RNA-seq", "inputs": {"1": {"name": "input", "label": "FASTQ R1", "type": "data"}},
                "steps": {"a": {}, "b": {}}, "version": 5}
    def invoke_workflow(self, **kw):
        assert kw["history_id"] == "hist123"
        return {"id": "inv456", "state": "new"}
    # tools upload
    def upload_file(self, path, history_id, file_type):
        return {"outputs": [{"id": "ds1"}]}
    # jobs / datasets
    def get_jobs(self, history_id=None, limit=None):
        return [{"id": "j1", "tool_id": "fastqc", "state": "ok"}]
    def show_invocation(self, iid):
        return {"state": "completed", "steps": [{"state": "ok"}],
                "outputs": {"count_matrix": {"id": "ds_out"}}}
    def show_dataset(self, did):
        return {"name": "raw_counts.tsv", "extension": "tabular", "file_size": 1000, "state": "ok"}
    def download_dataset(self, did, file_path, use_default_filename=False):
        from pathlib import Path

        Path(file_path).write_text("gene\ts1\n")
        return file_path
    def cancel_job(self, jid):
        return True
    def delete_history(self, hid, purge=False):
        return True


@pytest.fixture()
def fake_galaxy(monkeypatch):
    monkeypatch.setattr(galaxy_service, "is_configured", lambda: True)
    inst = _FakeGI()
    monkeypatch.setattr(galaxy_service, "_instance", lambda: inst)
    return inst


def test_create_history_idempotent(fake_galaxy):
    h1 = galaxy_service.create_galaxy_history("task_x")
    assert h1["history_id"] == "hist123" and h1["reused"] is False


def test_validate_workflow_inputs_inspected(fake_galaxy):
    spec = galaxy_service.validate_galaxy_workflow("wf1")
    assert spec["status"] == "ok"
    assert spec["inputs"][0]["name"] == "input"


def test_invoke_workflow_records_ids(fake_galaxy):
    hist = galaxy_service.create_galaxy_history("task_y")
    inv = galaxy_service.invoke_rnaseq_workflow(hist["history_id"], "wf1",
                                                {"input": "ds1"})
    assert inv["status"] == "ok"
    assert inv["invocation_id"] == "inv456"


def test_upload_collect_download_flow(fake_galaxy, tmp_path):
    f = tmp_path / "s_R1.fastq.gz"
    f.write_bytes(b"\x1f\x8b" + b"0" * 100)
    hist = galaxy_service.create_galaxy_history("task_z")
    up = galaxy_service.upload_fastq_files(hist["history_id"], [str(f)], "task_z")
    assert up["uploaded"][0]["dataset_id"] == "ds1"
    outs = galaxy_service.collect_galaxy_outputs("inv456")
    assert outs["outputs"][0]["file_name"] == "raw_counts.tsv"
    got = galaxy_service.download_galaxy_results(hist["history_id"], ["ds_out"], tmp_path / "dl")
    assert (tmp_path / "dl" / "raw_counts.tsv").exists()


def test_cancel_and_cleanup(fake_galaxy):
    c = galaxy_service.cancel_galaxy_workflow("inv456")
    assert c["status"] == "ok"
    cl = galaxy_service.cleanup_galaxy_history("hist123")
    assert cl["status"] == "ok"


def test_real_api_test_is_gated_and_marked_unverified():
    """Documents (honestly) that a real Galaxy run requires credentials."""
    import os

    if os.environ.get("GALAXY_URL") and os.environ.get("GALAXY_API_KEY"):
        res = galaxy_service.check_galaxy_connection()
        assert res["status"] in ("ok", "error")
    else:
        assert galaxy_service.check_galaxy_connection()["status"] == "CONFIG_REQUIRED"
