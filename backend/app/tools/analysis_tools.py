"""Workflow Execution Agent tools: Galaxy (Path A) + local PyDESeq2 (Path B)."""
from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field

from app.services import galaxy_service
from app.services.deseq2_engine import run_deseq2
from app.services.plots import generate_all_rnaseq_plots
from app.storage import abs_path
from app.tools import ToolContext, register_tool


# --- Galaxy tools (13) ----------------------------------------------------

class OptionalWorkflowArgs(BaseModel):
    workflow_id: str = Field(default="", description="workflow id; empty = configured GALAXY_WORKFLOW_ID")


@register_tool("check_galaxy_connection",
               "Check Galaxy URL/API key and server reachability. Returns CONFIG_REQUIRED when not configured.",
               type("Empty", (BaseModel,), {}), ["WorkflowExecutionAgent"])
def check_galaxy_connection(ctx: ToolContext, **_) -> dict:
    return galaxy_service.check_galaxy_connection()


@register_tool("get_galaxy_workflows", "List workflows available on the configured Galaxy server.",
               type("Empty", (BaseModel,), {}), ["WorkflowExecutionAgent"])
def get_galaxy_workflows(ctx: ToolContext, **_) -> dict:
    try:
        return galaxy_service.get_galaxy_workflows()
    except galaxy_service.GalaxyNotConfigured:
        return {"status": "CONFIG_REQUIRED", "message": "Galaxy not configured"}


@register_tool("validate_galaxy_workflow", "Validate the target workflow exists and inspect its inputs/outputs.",
               OptionalWorkflowArgs, ["WorkflowExecutionAgent"])
def validate_galaxy_workflow(ctx: ToolContext, workflow_id: str = "") -> dict:
    try:
        return galaxy_service.validate_galaxy_workflow(workflow_id)
    except galaxy_service.GalaxyNotConfigured:
        return {"status": "CONFIG_REQUIRED", "message": "Galaxy not configured"}


@register_tool("create_galaxy_history", "Create (idempotently) a Galaxy history dedicated to this task.",
               type("Empty", (BaseModel,), {}), ["WorkflowExecutionAgent"])
def create_galaxy_history(ctx: ToolContext, **_) -> dict:
    try:
        return galaxy_service.create_galaxy_history(ctx.task_id)
    except galaxy_service.GalaxyNotConfigured:
        return {"status": "CONFIG_REQUIRED", "message": "Galaxy not configured"}


class UploadAuthArgs(BaseModel):
    confirm_authorized: bool = Field(description="must be true; upload requires explicit prior human authorization")


@register_tool("upload_fastq_files", "Upload the task's FASTQ files to the Galaxy history. FORBIDDEN unless the user has explicitly authorized the transfer.",
               UploadAuthArgs, ["WorkflowExecutionAgent"])
def upload_fastq_files(ctx: ToolContext, confirm_authorized: bool = False) -> dict:
    auth = ctx.state.get("upload_authorization") or {}
    if not confirm_authorized or auth.get("decision") != "authorized":
        return {"status": "error",
                "message": "upload blocked: no explicit user authorization on record (human approval gate)"}
    try:
        history = galaxy_service.create_galaxy_history(ctx.task_id)
        fastqs = [ds for ds in ctx.state.get("dataset_manifest", []) if ds.get("file_type") in ("fastq", "fastq_r2")]
        paths = [str(abs_path(ds["storage_path"])) for ds in fastqs]
        return galaxy_service.upload_fastq_files(history["history_id"], paths, ctx.task_id)
    except galaxy_service.GalaxyNotConfigured:
        return {"status": "CONFIG_REQUIRED", "message": "Galaxy not configured"}


@register_tool("build_fastq_samplesheet", "Build the workflow input mapping (samplesheet) from validated FASTQ pairs and metadata.",
               type("Empty", (BaseModel,), {}), ["WorkflowExecutionAgent"])
def build_fastq_samplesheet(ctx: ToolContext, **_) -> dict:
    from app.tools.qc_tools import validate_samplesheet as _vs

    return _vs(ctx)


class InvokeArgs(BaseModel):
    workflow_id: str = Field(default="")
    params: dict = Field(default_factory=dict)


@register_tool("invoke_rnaseq_workflow", "Invoke the configured Bulk RNA-seq workflow on Galaxy for this task's history.",
               InvokeArgs, ["WorkflowExecutionAgent"])
def invoke_rnaseq_workflow(ctx: ToolContext, workflow_id: str = "", params: dict | None = None) -> dict:
    try:
        history = galaxy_service.create_galaxy_history(ctx.task_id)
        uploads = [u for u in (ctx.state.get("galaxy_uploads") or {}).get("uploaded", [])]
        if not uploads:
            return {"status": "error", "message": "no FASTQ datasets uploaded to Galaxy yet (upload step missing)"}
        spec = galaxy_service.validate_galaxy_workflow(workflow_id)
        input_names = [i["name"] for i in spec.get("inputs", [])] if spec.get("status") == "ok" else []
        dataset_map: dict[str, str] = {}
        if len(input_names) == 1:
            dataset_map[input_names[0]] = uploads[0]["dataset_id"]
        else:
            for name in input_names[: len(uploads)]:
                dataset_map[name] = uploads[len(dataset_map)]["dataset_id"]
        return galaxy_service.invoke_rnaseq_workflow(history["history_id"], workflow_id, dataset_map, params)
    except galaxy_service.GalaxyNotConfigured:
        return {"status": "CONFIG_REQUIRED", "message": "Galaxy not configured"}
    except galaxy_service.GalaxyError as e:
        return {"status": "error", "message": str(e)}


@register_tool("get_galaxy_job_status", "Query Galaxy job states for this task's history.",
               type("Empty", (BaseModel,), {}), ["WorkflowExecutionAgent"])
def get_galaxy_job_status(ctx: ToolContext, **_) -> dict:
    hid = (ctx.state.get("pipeline_run") or {}).get("remote_history_id")
    if not hid:
        return {"status": "error", "message": "no Galaxy history recorded for this task yet"}
    try:
        return galaxy_service.get_galaxy_job_status(hid)
    except galaxy_service.GalaxyNotConfigured:
        return {"status": "CONFIG_REQUIRED", "message": "Galaxy not configured"}


class InvocationArgs(BaseModel):
    invocation_id: str = Field(default="", description="workflow invocation id; empty = recorded one")


@register_tool("get_galaxy_workflow_status", "Query the state of a Galaxy workflow invocation.",
               InvocationArgs, ["WorkflowExecutionAgent"])
def get_galaxy_workflow_status(ctx: ToolContext, invocation_id: str = "") -> dict:
    iid = invocation_id or (ctx.state.get("pipeline_run") or {}).get("invocation_id")
    if not iid:
        return {"status": "error", "message": "no invocation id available"}
    try:
        return galaxy_service.get_galaxy_workflow_status(iid)
    except galaxy_service.GalaxyNotConfigured:
        return {"status": "CONFIG_REQUIRED", "message": "Galaxy not configured"}


@register_tool("collect_galaxy_outputs", "Collect output datasets produced by the workflow invocation.",
               InvocationArgs, ["WorkflowExecutionAgent"])
def collect_galaxy_outputs(ctx: ToolContext, invocation_id: str = "") -> dict:
    iid = invocation_id or (ctx.state.get("pipeline_run") or {}).get("invocation_id")
    if not iid:
        return {"status": "error", "message": "no invocation id available"}
    try:
        return galaxy_service.collect_galaxy_outputs(iid)
    except galaxy_service.GalaxyNotConfigured:
        return {"status": "CONFIG_REQUIRED", "message": "Galaxy not configured"}


class DownloadArgs(BaseModel):
    dataset_ids: list[str] = Field(default_factory=list, description="Galaxy dataset ids; empty = all outputs")


@register_tool("download_galaxy_results", "Download Galaxy output datasets into the task directory.",
               DownloadArgs, ["WorkflowExecutionAgent"])
def download_galaxy_results(ctx: ToolContext, dataset_ids: list[str] | None = None) -> dict:
    try:
        manifest = ctx.state.get("galaxy_outputs") or {}
        ids = dataset_ids or [o["dataset_id"] for o in manifest.get("outputs", []) if o.get("dataset_id")]
        if not ids:
            return {"status": "error", "message": "no output dataset ids to download"}
        dest = ctx.task_path / "counts"
        res = galaxy_service.download_galaxy_results((ctx.state.get("pipeline_run") or {}).get("remote_history_id", ""), ids, dest)
        return {"status": "ok", "downloaded": res}
    except galaxy_service.GalaxyNotConfigured:
        return {"status": "CONFIG_REQUIRED", "message": "Galaxy not configured"}


@register_tool("cancel_galaxy_workflow", "Cancel the running Galaxy workflow invocation for this task (used on user cancel).",
               InvocationArgs, ["WorkflowExecutionAgent"])
def cancel_galaxy_workflow(ctx: ToolContext, invocation_id: str = "") -> dict:
    iid = invocation_id or (ctx.state.get("pipeline_run") or {}).get("invocation_id")
    if not iid:
        return {"status": "error", "message": "no invocation id available"}
    try:
        return galaxy_service.cancel_galaxy_workflow(iid)
    except galaxy_service.GalaxyNotConfigured:
        return {"status": "CONFIG_REQUIRED", "message": "Galaxy not configured"}


@register_tool("cleanup_galaxy_history", "Delete and purge this task's Galaxy history (remote data cleanup).",
               type("Empty", (BaseModel,), {}), ["WorkflowExecutionAgent"])
def cleanup_galaxy_history(ctx: ToolContext, **_) -> dict:
    hid = (ctx.state.get("pipeline_run") or {}).get("remote_history_id")
    if not hid:
        return {"status": "error", "message": "no Galaxy history recorded"}
    try:
        return galaxy_service.cleanup_galaxy_history(hid)
    except galaxy_service.GalaxyNotConfigured:
        return {"status": "CONFIG_REQUIRED", "message": "Galaxy not configured"}


# --- Local analysis tools (Path B) ---------------------------------------

@register_tool("run_pydeseq2", "Run the PyDESeq2 differential expression pipeline on the validated raw count matrix and write all result files.",
               type("Empty", (BaseModel,), {}), ["WorkflowExecutionAgent"])
def tool_run_pydeseq2(ctx: ToolContext, **_) -> dict:
    from app.services.qc_matrix import read_table

    state = ctx.state
    matrix_entry = state.get("count_matrix") or {}
    if not matrix_entry.get("path"):
        return {"status": "error", "message": "no count matrix registered for this task"}
    meta_entry = state.get("sample_metadata") or {}
    if not meta_entry.get("path"):
        return {"status": "error", "message": "no sample metadata registered; experimental design unknown"}

    matrix = abs_path(matrix_entry["path"])
    meta = abs_path(meta_entry["path"])
    counts_df = read_table(matrix)
    meta_df = read_table(meta)

    cfg = state.get("analysis_config") or {}
    group_col = cfg.get("group_column", "condition")
    control = cfg.get("control_label", "control")
    treatment = cfg.get("treatment_label", "treatment")
    batch = cfg.get("batch_column") or None
    padj = float(cfg.get("padj_threshold", 0.05))
    lfc = float(cfg.get("lfc_threshold", 1.0))

    out_dir = ctx.task_path / "differential_expression"
    summary = run_deseq2(
        counts_df, meta_df, group_col, control, treatment,
        batch_column=batch, out_dir=out_dir, padj_threshold=padj, lfc_threshold=lfc,
    )
    return {"status": "ok", "summary": summary, "out_dir": "differential_expression"}


@register_tool("generate_rnaseq_plots", "Generate the QC/analysis figure set (library size, distribution, PCA, correlation, distance, volcano, DE heatmap) from real analysis outputs.",
               type("Empty", (BaseModel,), {}), ["WorkflowExecutionAgent"])
def tool_generate_rnaseq_plots(ctx: ToolContext, **_) -> dict:
    from app.services.qc_matrix import read_table

    de_dir = ctx.task_path / "differential_expression"
    res_file = de_dir / "deseq2_results.csv"
    norm_file = de_dir / "normalized_counts.csv"
    sig_file = de_dir / "significant_genes.csv"
    if not res_file.exists() or not norm_file.exists():
        return {"status": "error", "message": "PyDESeq2 outputs not found; run_pydeseq2 must complete first"}
    import pandas as pd

    results = pd.read_csv(res_file, index_col=0)
    norm = pd.read_csv(norm_file, index_col=0)
    sig_genes: list[str] = []
    if sig_file.exists():
        sig_genes = pd.read_csv(sig_file, index_col=0).index.astype(str).tolist()
    group_labels = None
    meta_entry = ctx.state.get("sample_metadata") or {}
    if meta_entry.get("path"):
        meta_df = read_table(abs_path(meta_entry["path"]))
        cfg = ctx.state.get("analysis_config") or {}
        col = cfg.get("group_column", "condition")
        if col in meta_df.columns:
            from app.services.qc_matrix import meta_sample_ids

            ids = meta_sample_ids(meta_df)
            group_labels = pd.Series(meta_df[col].to_numpy(),
                                     index=[str(x) for x in ids]).reindex(norm.columns)

    cfg = ctx.state.get("analysis_config") or {}
    plots = generate_all_rnaseq_plots(
        norm, results, ctx.task_path / "plots",
        group_labels=group_labels,
        padj_threshold=float(cfg.get("padj_threshold", 0.05)),
        lfc_threshold=float(cfg.get("lfc_threshold", 1.0)),
        sig_genes=sig_genes,
    )
    return {"status": "ok", "plots": plots, "out_dir": "plots"}
