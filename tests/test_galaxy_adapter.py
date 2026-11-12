"""Galaxy adapter tests.

Real remote execution is NOT claimed here: when no Galaxy service is configured
the adapter must return CONFIG_REQUIRED. Mock-adapter tests verify the REST
call sequence of the adapter itself and are explicitly labelled as mocks.
"""
from __future__ import annotations

import pytest

from backend.agents.constants import DATA_QC, WORKFLOW
from backend.db.models import RemoteTransfer
from backend.services.tasks import authorize_upload
from backend.tools import galaxy
from backend.tools.registry import registry
from tests.conftest import DATA, register_dataset

GALAXY_TOOLS = [
    ("check_galaxy_connection", {}),
    ("get_galaxy_workflows", {}),
    ("validate_galaxy_workflow", {}),
    ("create_galaxy_history", {}),
    ("get_galaxy_job_status", {}),
    ("get_galaxy_workflow_status", {}),
    ("collect_galaxy_outputs", {}),
    ("invoke_rnaseq_workflow", {}),
    ("cancel_galaxy_workflow", {}),
    ("cleanup_galaxy_history", {}),
    ("download_galaxy_results", {"dataset_id": "abc"}),
]


@pytest.mark.parametrize("name,args", GALAXY_TOOLS)
def test_unconfigured_tools_report_config_required(ctx, name, args):
    r = registry.invoke(WORKFLOW, name, args, ctx)
    assert r.data.get("status") == "CONFIG_REQUIRED", (name, r.data)
    assert r.data.get("simulated") is False, "Never simulate a remote workflow"


def test_upload_requires_recorded_authorization(ctx, monkeypatch):
    monkeypatch.setattr(ctx.settings, "galaxy_url", "https://galaxy.example.org")
    monkeypatch.setattr(ctx.settings, "galaxy_api_key", "fake-key")
    ds = register_dataset(ctx, DATA / "SampleA_S1_L001_R1_001.fastq.gz", "FASTQ")
    r = registry.invoke(WORKFLOW, "upload_fastq_files", {
        "authorization_id": "non-existent-approval", "history_id": "h1",
        "dataset_ids": [ds]}, ctx)
    assert r.data["status"] == "AUTHORIZATION_REQUIRED"
    assert "authorization" in r.error.lower()
    assert r.data["uploaded"] == []


def test_build_fastq_samplesheet_from_verified_pairs(ctx):
    r1 = register_dataset(ctx, DATA / "SampleA_S1_L001_R1_001.fastq.gz", "FASTQ")
    r2 = register_dataset(ctx, DATA / "SampleA_S1_L001_R2_001.fastq.gz", "FASTQ")
    ins = registry.invoke(DATA_QC, "inspect_fastq", {"dataset_ids": [r1, r2]}, ctx)
    pair = registry.invoke(DATA_QC, "validate_fastq_pairing", {
        "dataset_ids": [r1, r2], "inspection_artifact": ins.data["artifact"],
        "require_paired_end": True}, ctx)
    sheet = registry.invoke(WORKFLOW, "build_fastq_samplesheet", {
        "pairing_artifact": pair.data["artifact"], "output_name": "samplesheet.csv"}, ctx)
    assert sheet.ok and sheet.data["n_samples"] == 1
    assert sheet.data["rows"][0]["sample"] == "SampleA"
    assert sheet.data["rows"][0]["fastq_1"].endswith("R1_001.fastq.gz")
    assert sheet.data["rows"][0]["fastq_2"].endswith("R2_001.fastq.gz")
    assert ctx.storage.absolute(sheet.data["samplesheet"]).is_file()


def test_authorization_is_recorded_with_target_server(ctx, monkeypatch):
    monkeypatch.setattr(ctx.settings, "galaxy_url", "https://galaxy.example.org")
    result = authorize_upload(ctx.task_id, True, "test consent")
    assert result["authorized"] is True
    rec = ctx.db.get(RemoteTransfer, result["authorization_id"])
    assert rec is not None and rec.authorized_at is not None
    assert rec.target_server == "https://galaxy.example.org"
    assert rec.cleanup_status == "not_requested"


class FakeGalaxy:
    """Minimal BioBlend-shaped double. NOT a real Galaxy server."""

    def __init__(self):
        self.cancelled = []
        self.deleted = []
        self.config = type("Cfg", (), {"get_config": lambda self: {"version_major": "24.2"}})()
        self.workflows = type("Wf", (), {
            "get_workflows": lambda self, published=False: [{"id": "wf1", "name": "RNA-seq", "tags": []}],
            "show_workflow": lambda self, wid: {
                "id": wid, "name": "RNA-seq", "inputs": {"0": {"label": "FASTQ", "uuid": "u1"}},
                "steps": {"1": {"workflow_outputs": [{"label": "counts"}], "tool_version": "2.7"}}},
            "invoke_workflow": lambda self, wid, inputs=None, params=None, history_id=None:
                {"id": "inv1", "history_id": "hist1"},
        })()
        self.histories = type("Hist", (), {
            "create_history": lambda self, name: {"id": "hist1", "name": name},
            "delete_history": lambda self, hid, purge=True: None,
        })()
        self.invocations = type("Inv", (), {
            "show_invocation": lambda self, iid: {
                "id": iid, "state": "ok", "steps": [{"order_index": 1, "jobs": [{"id": "j1", "state": "ok"}]}],
                "outputs": {"counts": {"id": "ds1", "name": "gene_counts.csv"}},
                "state_details": {"ok": 1}},
            "cancel_invocation": lambda self, iid: None,
        })()
        self.datasets = type("Ds", (), {
            "download_dataset": lambda self, did, file_path=None, use_default_filename=False: None,
        })()


def test_mock_adapter_call_sequence(ctx, monkeypatch):
    """Adapter wiring test with a mock Galaxy instance. Real remote run: NOT verified."""
    monkeypatch.setattr(ctx.settings, "galaxy_url", "https://galaxy.example.org")
    monkeypatch.setattr(ctx.settings, "galaxy_api_key", "fake-key")
    monkeypatch.setattr(ctx.settings, "galaxy_workflow_id", "wf1")
    monkeypatch.setattr(galaxy, "_gi", lambda c: FakeGalaxy())

    conn = registry.invoke(WORKFLOW, "check_galaxy_connection", {}, ctx)
    assert conn.ok and conn.data["connected"] is True
    wfs = registry.invoke(WORKFLOW, "get_galaxy_workflows", {}, ctx)
    assert wfs.data["n_workflows"] == 1
    val = registry.invoke(WORKFLOW, "validate_galaxy_workflow", {}, ctx)
    assert val.ok and "0" in val.data["inputs"]
    hist = registry.invoke(WORKFLOW, "create_galaxy_history", {}, ctx)
    assert hist.data["history_id"] == "hist1"
    incomplete = registry.invoke(WORKFLOW, "invoke_rnaseq_workflow", {"history_id": "hist1"}, ctx)
    assert incomplete.data["status"] == "CONFIG_REQUIRED"
    assert incomplete.data["missing_inputs"] == [{"index": "0", "label": "FASTQ"}]
    assert incomplete.data["simulated"] is False, "Incomplete inputs must not submit a remote job"
    inv = registry.invoke(WORKFLOW, "invoke_rnaseq_workflow",
                          {"history_id": "hist1", "inputs": {"0": {"id": "ds1", "src": "hda"}}}, ctx)
    assert inv.data["invocation_id"] == "inv1"
    assert "workflow_version" in inv.data
    dup = registry.invoke(WORKFLOW, "invoke_rnaseq_workflow", {"history_id": "hist1"}, ctx)
    assert dup.data["duplicate_submission_prevented"] is True, "Costly job must not be resubmitted"
    status = registry.invoke(WORKFLOW, "get_galaxy_workflow_status", {"invocation_id": "inv1"}, ctx)
    assert status.data["state"] == "ok"
    out = registry.invoke(WORKFLOW, "collect_galaxy_outputs", {"invocation_id": "inv1"}, ctx)
    assert out.data["outputs"][0]["inferred_type"] == "GENE_COUNT_MATRIX"
    cancel = registry.invoke(WORKFLOW, "cancel_galaxy_workflow", {"invocation_id": "inv1"}, ctx)
    assert cancel.ok and cancel.data["cleanup_status"] == "remote_history_still_present"
    clean = registry.invoke(WORKFLOW, "cleanup_galaxy_history", {"history_id": "hist1"}, ctx)
    assert clean.ok and clean.data["cleanup_status"] == "purged"


def test_output_classification_never_treats_normalized_data_as_counts():
    from backend.tools.galaxy import _classify_output
    assert _classify_output("featureCounts gene counts table") == "GENE_COUNT_MATRIX"
    assert _classify_output("gene_count_matrix.csv") == "GENE_COUNT_MATRIX"
    assert _classify_output("salmon quant.sf") == "SALMON_QUANT"
    assert _classify_output("TPM_matrix.tsv") == "SALMON_QUANT"
    assert _classify_output("FPKM_normalized.csv") == "SALMON_QUANT"
    assert _classify_output("MultiQC report") == "OTHER"


def test_layout_selects_the_correct_configured_workflow(ctx, monkeypatch):
    monkeypatch.setattr(ctx.settings, "galaxy_url", "https://galaxy.example.org")
    monkeypatch.setattr(ctx.settings, "galaxy_api_key", "fake-key")
    monkeypatch.setattr(ctx.settings, "galaxy_workflow_id", "wf-paired")
    monkeypatch.setattr(ctx.settings, "galaxy_single_end_workflow_id", "wf-single")
    monkeypatch.setattr(galaxy, "_gi", lambda c: FakeGalaxy())
    single = registry.invoke(WORKFLOW, "validate_galaxy_workflow", {"layout": "single"}, ctx)
    paired = registry.invoke(WORKFLOW, "validate_galaxy_workflow", {"layout": "paired"}, ctx)
    assert single.data["workflow_id"] == "wf-single"
    assert paired.data["workflow_id"] == "wf-paired"

    sheet = ctx.subdir("samplesheet") / "single_end.csv"
    sheet.write_text("sample,fastq_1,fastq_2,layout\nS1,S1.fastq.gz,,single\n", encoding="utf-8")
    rel = ctx.storage.relative(sheet)
    invoke = registry.invoke(WORKFLOW, "invoke_rnaseq_workflow",
                             {"samplesheet_artifact": rel}, ctx)
    assert invoke.data["status"] == "CONFIG_REQUIRED"
    assert invoke.data["workflow_id"] == "wf-single", "Layout must be read from the real samplesheet"


def test_outputs_fall_back_to_real_history_contents(ctx, monkeypatch):
    """Published workflows may declare no workflow_outputs; collect from history instead."""
    class FakeNoOutputs(FakeGalaxy):
        def __init__(self):
            super().__init__()
            self.invocations = type("Inv", (), {
                "show_invocation": lambda self, iid: {
                    "id": iid, "state": "ok", "outputs": {}, "history_id": "hist1",
                    "steps": [], "state_details": {"ok": 1}},
                "cancel_invocation": lambda self, iid: None,
            })()
            self.histories = type("Hist", (), {
                "create_history": lambda self, name: {"id": "hist1", "name": name},
                "delete_history": lambda self, hid, purge=True: None,
                "show_history": lambda self, hid, contents=False: [
                    {"id": "d1", "name": "featureCounts gene counts table"},
                    {"id": "d2", "name": "Salmon quant.sf"},
                    {"id": "d3", "name": "MultiQC report"}],
            })()

    monkeypatch.setattr(ctx.settings, "galaxy_url", "https://galaxy.example.org")
    monkeypatch.setattr(ctx.settings, "galaxy_api_key", "fake-key")
    monkeypatch.setattr(ctx.settings, "galaxy_workflow_id", "wf1")
    monkeypatch.setattr(galaxy, "_gi", lambda c: FakeNoOutputs())
    out = registry.invoke(WORKFLOW, "collect_galaxy_outputs", {"invocation_id": "inv1"}, ctx)
    assert out.ok
    assert out.data["outputs_source"] == "history_contents_fallback"
    kinds = {o["inferred_type"] for o in out.data["outputs"]}
    assert "GENE_COUNT_MATRIX" in kinds and "SALMON_QUANT" in kinds
    assert out.data["warning"]
