"""Galaxy REST API / BioBlend adapter for the FASTQ upstream workflow.

Design constraints implemented here:
* No raw FASTQ is uploaded without a recorded, explicit user authorization.
* When Galaxy is unconfigured, tools return CONFIG_REQUIRED and NEVER simulate a run.
* Remote IDs (history / invocation / dataset) and workflow versions are persisted.
* Costly submissions are idempotent: an existing invocation is queried, not duplicated.
* The configured server is never hard-coded to UseGalaxy.eu.
"""
from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from backend.agents.constants import WORKFLOW
from backend.db.models import Dataset, PipelineRun, RemoteTransfer
from backend.tools.registry import ToolContext, registry

CONFIG_HINT = (
    "Set GALAXY_URL, GALAXY_API_KEY, GALAXY_WORKFLOW_ID in .env. "
    "Use your own Galaxy instance for sensitive data; UseGalaxy.eu is only an example."
)


def _configured(ctx: ToolContext) -> bool:
    return ctx.settings.galaxy_configured


def _not_configured(tool: str) -> dict[str, Any]:
    return {"ok": False, "status": "CONFIG_REQUIRED", "tool": tool,
            "message": f"Galaxy is not configured. {CONFIG_HINT}",
            "simulated": False}


def _gi(ctx: ToolContext):
    from bioblend.galaxy import GalaxyInstance
    return GalaxyInstance(ctx.settings.galaxy_url.rstrip("/"), ctx.settings.galaxy_api_key, verify=True)


def _run(ctx: ToolContext) -> PipelineRun | None:
    return (ctx.db.query(PipelineRun)
            .filter(PipelineRun.task_id == ctx.task_id, PipelineRun.pipeline_type == "galaxy_fastq")
            .order_by(PipelineRun.created_at.desc()).first())


def _update_run(ctx: ToolContext, **fields: Any) -> PipelineRun:
    run = _run(ctx)
    if run is None:
        run = PipelineRun(task_id=ctx.task_id, pipeline_type="galaxy_fastq",
                          remote_provider=ctx.settings.galaxy_url)
        ctx.db.add(run)
    for k, v in fields.items():
        setattr(run, k, v)
    run.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    ctx.db.commit()
    return run


def _require_authorization(ctx: ToolContext, authorization_id: str) -> RemoteTransfer:
    rec = ctx.db.get(RemoteTransfer, authorization_id) if authorization_id else None
    if rec is None or rec.task_id != ctx.task_id or rec.authorized_at is None:
        raise PermissionError(
            "Explicit user authorization is required before uploading raw FASTQ to an external server")
    if rec.target_server.rstrip("/") != ctx.settings.galaxy_url.rstrip("/"):
        raise PermissionError("Authorization was granted for a different Galaxy server")
    return rec


# ---------------------------------------------------------------------------
class NoArgs(BaseModel):
    pass


class BuildFastqSamplesheetArgs(BaseModel):
    pairing_artifact: str = ""
    metadata_artifact: str = ""
    output_name: str = "samplesheet.csv"


@registry.register(
    "build_fastq_samplesheet",
    "Build a samplesheet CSV from verified R1/R2 pairs and validated sample metadata. "
    "Works locally even when Galaxy is not configured.",
    BuildFastqSamplesheetArgs,
    [WORKFLOW],
)
def build_fastq_samplesheet(args: BuildFastqSamplesheetArgs, ctx: ToolContext) -> dict[str, Any]:
    pairing = ctx.storage.read_json(ctx.storage.absolute(args.pairing_artifact), {}) if args.pairing_artifact else {}
    meta = ctx.storage.read_json(ctx.storage.absolute(args.metadata_artifact), {}) if args.metadata_artifact else {}
    pairs = pairing.get("pairs", [])
    by_sample = {r["sample"]: r for r in meta.get("records", [])}
    if not pairs:
        return {"ok": False, "error": "No verified FASTQ pairs available"}
    out = ctx.subdir("samplesheet") / Path(args.output_name).name
    fields = ["sample", "fastq_1", "fastq_2", "group", "batch", "layout"]
    rows = []
    for p in pairs:
        rec = by_sample.get(p["sample"], {})
        r1 = ctx.db.get(Dataset, p["R1"]) if p.get("R1") else None
        r2 = ctx.db.get(Dataset, p["R2"]) if p.get("R2") else None
        rows.append({
            "sample": p["sample"],
            "fastq_1": r1.file_name if r1 else "",
            "fastq_2": r2.file_name if r2 else "",
            "group": rec.get("group", ""),
            "batch": rec.get("batch", ""),
            "layout": p.get("layout", ""),
        })
    with out.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    ctx.register_result("samplesheet", out, {"n_samples": len(rows)})
    rel = ctx.storage.relative(out)
    return {"ok": True, "status": "success", "samplesheet": rel, "artifact": rel,
            "n_samples": len(rows), "rows": rows}


@registry.register("check_galaxy_connection",
                   "Verify the configured Galaxy URL and API key, and report the server version.",
                   NoArgs, [WORKFLOW])
def check_galaxy_connection(_: NoArgs, ctx: ToolContext) -> dict[str, Any]:
    if not _configured(ctx):
        return _not_configured("check_galaxy_connection")
    try:
        gi = _gi(ctx)
        cfg = gi.config.get_config()
        info = {"ok": True, "status": "success", "connected": True,
                "galaxy_url": ctx.settings.galaxy_url,
                "server_version": str(cfg.get("version_major", "unknown")),
                "brand": str(cfg.get("brand", ""))}
    except Exception as exc:  # noqa: BLE001
        info = {"ok": False, "status": "failed", "connected": False,
                "galaxy_url": ctx.settings.galaxy_url,
                "error": f"{type(exc).__name__}: {str(exc)[:300]}", "simulated": False}
    path = ctx.storage.write_json(ctx.subdir("qc") / "galaxy_connection.json", info)
    ctx.register_result("galaxy_connection", path, {"status": info["status"]})
    info["artifact"] = ctx.storage.relative(path)
    return info


@registry.register("get_galaxy_workflows",
                   "List workflows available on the configured Galaxy server.",
                   NoArgs, [WORKFLOW])
def get_galaxy_workflows(_: NoArgs, ctx: ToolContext) -> dict[str, Any]:
    if not _configured(ctx):
        return _not_configured("get_galaxy_workflows")
    try:
        wfs = _gi(ctx).workflows.get_workflows(published=False)
        items = [{"id": w.get("id"), "name": w.get("name"), "tags": w.get("tags", [])}
                 for w in wfs if isinstance(w, dict)]
        return {"ok": True, "status": "success", "workflows": items, "n_workflows": len(items)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "failed", "error": f"{type(exc).__name__}: {exc}"}


class ValidateGalaxyWorkflowArgs(BaseModel):
    workflow_id: str = ""
    layout: str = ""


def _resolve_workflow_id(ctx: ToolContext, explicit: str, layout: str) -> str:
    """Pick the configured workflow by layout; never hard-code a server workflow ID."""
    if explicit:
        return explicit
    if str(layout).strip().lower() in {"single", "single-end", "single_end", "se"}:
        return ctx.settings.galaxy_single_end_workflow_id or ctx.settings.galaxy_workflow_id
    return ctx.settings.galaxy_workflow_id


@registry.register(
    "validate_galaxy_workflow",
    "Check that the configured workflow exists, and inspect its declared inputs, "
    "outputs, steps and tool versions. Supports user-supplied workflow JSON.",
    ValidateGalaxyWorkflowArgs, [WORKFLOW])
def validate_galaxy_workflow(args: ValidateGalaxyWorkflowArgs, ctx: ToolContext) -> dict[str, Any]:
    if not _configured(ctx):
        return _not_configured("validate_galaxy_workflow")
    wf_id = _resolve_workflow_id(ctx, args.workflow_id, args.layout)
    if not wf_id:
        return {"ok": False, "status": "CONFIG_REQUIRED",
                "message": "GALAXY_WORKFLOW_ID is not set; choose one from get_galaxy_workflows"}
    try:
        wf = _gi(ctx).workflows.show_workflow(wf_id)
        inputs = {k: {"label": v.get("label", ""), "uuid": v.get("uuid", ""),
                      "has_default": bool(v.get("value"))}
                  for k, v in (wf.get("inputs") or {}).items() if isinstance(v, dict)}
        steps = wf.get("steps", {})
        tool_versions = sorted({str(s.get("tool_version")) for s in steps.values()
                                if isinstance(s, dict) and s.get("tool_version")})
        outputs = [{"step": str(k), "label": (s.get("workflow_outputs") or [{}])[0].get("label", "")
                    if s.get("workflow_outputs") else ""}
                   for k, s in steps.items() if isinstance(s, dict) and s.get("workflow_outputs")]
        payload = {"ok": True, "status": "success", "workflow_id": wf_id,
                   "workflow_name": wf.get("name", ""), "inputs": inputs,
                   "outputs": outputs, "n_steps": len(steps), "tool_versions": tool_versions,
                   "workflow_version": wf.get("version"),
                   "configured_workflow_version": ctx.settings.galaxy_workflow_version,
                   "layout": args.layout or "paired",
                   "outputs_declared": bool(outputs),
                   "outputs_note": "" if outputs else
                       "This workflow declares no workflow_outputs; outputs will be collected "
                       "from the invocation history after completion."}
        _update_run(ctx, workflow_id=wf_id,
                    output_manifest={"workflow_name": wf.get("name", ""),
                                     "tool_versions": tool_versions,
                                     "workflow_version": wf.get("version")})
    except Exception as exc:  # noqa: BLE001
        payload = {"ok": False, "status": "failed", "workflow_id": wf_id,
                   "error": f"{type(exc).__name__}: {exc}"}
    path = ctx.storage.write_json(ctx.subdir("qc") / "galaxy_workflow_validation.json", payload)
    ctx.register_result("galaxy_workflow_validation", path, {"status": payload["status"]})
    payload["artifact"] = ctx.storage.relative(path)
    return payload


class CreateGalaxyHistoryArgs(BaseModel):
    name: str = ""


@registry.register("create_galaxy_history",
                   "Create an isolated Galaxy history for this task and persist its remote ID.",
                   CreateGalaxyHistoryArgs, [WORKFLOW])
def create_galaxy_history(args: CreateGalaxyHistoryArgs, ctx: ToolContext) -> dict[str, Any]:
    if not _configured(ctx):
        return _not_configured("create_galaxy_history")
    try:
        h = _gi(ctx).histories.create_history(args.name or f"BioResearchAgent-{ctx.task_id}")
        _update_run(ctx, remote_history_id=h["id"], status="history_created")
        return {"ok": True, "status": "success", "history_id": h["id"], "name": h.get("name", "")}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "failed", "error": f"{type(exc).__name__}: {exc}"}


class UploadFastqFilesArgs(BaseModel):
    authorization_id: str = Field(min_length=1)
    history_id: str = ""
    dataset_ids: list[str] = Field(default_factory=list)


@registry.register(
    "upload_fastq_files",
    "Upload RAW FASTQ files to the configured Galaxy server. REQUIRES a recorded explicit "
    "user authorization for this exact server; refuses otherwise. Never simulates an upload.",
    UploadFastqFilesArgs, [WORKFLOW])
def upload_fastq_files(args: UploadFastqFilesArgs, ctx: ToolContext) -> dict[str, Any]:
    if not _configured(ctx):
        return _not_configured("upload_fastq_files")
    try:
        auth = _require_authorization(ctx, args.authorization_id)
    except PermissionError as exc:
        return {"ok": False, "status": "AUTHORIZATION_REQUIRED", "error": str(exc), "uploaded": []}
    history_id = args.history_id or (_run(ctx).remote_history_id if _run(ctx) else "")
    if not history_id:
        return {"ok": False, "error": "Create a Galaxy history first"}
    gi = _gi(ctx)
    uploaded = []
    for ds_id in args.dataset_ids:
        ds = ctx.db.get(Dataset, ds_id)
        if ds is None or ds.project_id != ctx.project_id:
            return {"ok": False, "error": f"Dataset {ds_id} is not accessible", "uploaded": uploaded}
        path = ctx.storage.absolute(ds.storage_path)
        try:
            res = gi.tools.upload_file(str(path), history_id, file_name=ds.file_name)
            dataset_id = (res.get("outputs") or [{}])[0].get("id") if isinstance(res, dict) else ""
            uploaded.append({"dataset_id": ds_id, "remote_dataset_id": dataset_id,
                             "file_name": ds.file_name, "file_size": ds.file_size})
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "status": "failed", "uploaded": uploaded,
                    "error": f"Upload failed for {ds.file_name}: {type(exc).__name__}: {exc}"}
    _update_run(ctx, status="files_uploaded",
                output_manifest={"uploaded": uploaded, "authorization_id": auth.id,
                                 "authorized_at": auth.authorized_at.isoformat()})
    payload = {"ok": True, "status": "success", "uploaded": uploaded,
               "target_server": ctx.settings.galaxy_url, "history_id": history_id,
               "authorized_at": auth.authorized_at.isoformat()}
    path = ctx.storage.write_json(ctx.subdir("logs") / "remote_upload.json", payload)
    ctx.register_result("remote_upload_manifest", path, {"n_files": len(uploaded)})
    payload["artifact"] = ctx.storage.relative(path)
    return payload


class InvokeRnaseqWorkflowArgs(BaseModel):
    workflow_id: str = ""
    history_id: str = ""
    inputs: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str = ""
    layout: str = ""
    samplesheet_artifact: str = ""


def _layout_from_samplesheet(ctx: ToolContext, rel: str) -> str:
    """Read the verified FASTQ layout from the real samplesheet instead of guessing."""
    if not rel:
        return ""
    try:
        with ctx.storage.absolute(rel).open("r", encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
        layouts = {str(r.get("layout", "")).strip().lower() for r in rows if r.get("layout")}
        if layouts == {"single"}:
            return "single"
        if "paired" in layouts:
            return "paired"
    except Exception:  # noqa: BLE001
        return ""
    return ""


@registry.register(
    "invoke_rnaseq_workflow",
    "Submit the configured RNA-seq workflow to Galaxy. Matches inputs against the "
    "workflow definition, refuses incomplete submissions, and rejects duplicates.",
    InvokeRnaseqWorkflowArgs, [WORKFLOW])
def invoke_rnaseq_workflow(args: InvokeRnaseqWorkflowArgs, ctx: ToolContext) -> dict[str, Any]:
    if not _configured(ctx):
        return _not_configured("invoke_rnaseq_workflow")
    run = _run(ctx)
    if run and run.invocation_id:
        return {"ok": True, "status": "already_submitted", "duplicate_submission_prevented": True,
                "invocation_id": run.invocation_id,
                "message": "Query get_galaxy_workflow_status for this invocation instead of resubmitting"}
    layout = args.layout or _layout_from_samplesheet(ctx, args.samplesheet_artifact)
    wf_id = _resolve_workflow_id(ctx, args.workflow_id, layout)
    if not wf_id:
        return {"ok": False, "status": "CONFIG_REQUIRED", "error": "No workflow ID configured"}
    history_id = args.history_id or (run.remote_history_id if run else "")
    try:
        gi = _gi(ctx)
        wf = gi.workflows.show_workflow(wf_id)
        declared = wf.get("inputs") or {}
        supplied = args.inputs or {}
        missing = []
        for idx, spec in declared.items():
            if not isinstance(spec, dict):
                continue
            label = str(spec.get("label", ""))
            if str(idx) in supplied or label in supplied:
                continue
            if spec.get("value") not in (None, "", [], {}):
                continue  # the workflow itself declares a usable default
            missing.append({"index": str(idx), "label": label})
        if missing:
            payload = {
                "ok": False, "status": "CONFIG_REQUIRED", "workflow_id": wf_id,
                "workflow_name": wf.get("name", ""), "layout": layout or "paired",
                "missing_inputs": missing, "declared_inputs": len(declared),
                "message": "Workflow inputs are not fully supplied; NO remote job was submitted",
                "note": "Provide the FASTQ dataset collection, reference genome/annotation "
                        "and workflow parameters through 'inputs'. Reference resources are "
                        "never invented by the Agent.",
                "simulated": False,
            }
            path = ctx.storage.write_json(ctx.subdir("samplesheet") / "galaxy_input_mapping.json", payload)
            ctx.register_result("galaxy_input_mapping", path, {"status": "CONFIG_REQUIRED"})
            payload["artifact"] = ctx.storage.relative(path)
            return payload
        tool_versions = sorted({str(s.get("tool_version")) for s in (wf.get("steps") or {}).values()
                                if isinstance(s, dict) and s.get("tool_version")})
        version = str(wf.get("version", ctx.settings.galaxy_workflow_version))
        inv = gi.workflows.invoke_workflow(wf_id, inputs=supplied,
                                           params=args.params or None,
                                           history_id=history_id or None)
        inv_id = inv.get("id", "") if isinstance(inv, dict) else ""
        _update_run(ctx, workflow_id=wf_id, invocation_id=inv_id,
                    remote_history_id=inv.get("history_id", history_id) or history_id,
                    status="submitted",
                    output_manifest={"idempotency_key": args.idempotency_key,
                                     "workflow_version": version,
                                     "tool_versions": tool_versions, "layout": layout or "paired"})
        return {"ok": True, "status": "submitted", "invocation_id": inv_id,
                "history_id": history_id, "workflow_id": wf_id,
                "workflow_version": version, "layout": layout or "paired",
                "tool_versions": tool_versions,
                "submitted_at": datetime.now(timezone.utc).isoformat()}
    except Exception as exc:  # noqa: BLE001
        _update_run(ctx, status="failed")
        return {"ok": False, "status": "failed", "error": f"{type(exc).__name__}: {exc}"}


class InvocationArgs(BaseModel):
    invocation_id: str = ""


@registry.register("get_galaxy_job_status",
                   "Query individual Galaxy job states for a workflow invocation.",
                   InvocationArgs, [WORKFLOW])
def get_galaxy_job_status(args: InvocationArgs, ctx: ToolContext) -> dict[str, Any]:
    if not _configured(ctx):
        return _not_configured("get_galaxy_job_status")
    inv_id = args.invocation_id or (_run(ctx).invocation_id if _run(ctx) else "")
    if not inv_id:
        return {"ok": False, "status": "CONFIG_REQUIRED", "error": "No invocation recorded"}
    try:
        gi = _gi(ctx)
        inv = gi.invocations.show_invocation(inv_id)
        jobs = []
        for step in inv.get("steps", []):
            for j in (step.get("jobs") or []):
                jobs.append({"job_id": j.get("id"), "state": j.get("state"),
                             "tool_id": j.get("tool_id"), "step": step.get("order_index")})
        return {"ok": True, "status": "success", "invocation_id": inv_id,
                "invocation_state": inv.get("state", ""), "jobs": jobs}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "failed", "error": f"{type(exc).__name__}: {exc}"}


@registry.register("get_galaxy_workflow_status",
                   "Query the overall Galaxy invocation state without resubmitting the workflow.",
                   InvocationArgs, [WORKFLOW])
def get_galaxy_workflow_status(args: InvocationArgs, ctx: ToolContext) -> dict[str, Any]:
    if not _configured(ctx):
        return _not_configured("get_galaxy_workflow_status")
    inv_id = args.invocation_id or (_run(ctx).invocation_id if _run(ctx) else "")
    if not inv_id:
        return {"ok": False, "status": "CONFIG_REQUIRED", "error": "No invocation recorded"}
    try:
        inv = _gi(ctx).invocations.show_invocation(inv_id)
        state = inv.get("state", "unknown")
        _update_run(ctx, status=state)
        return {"ok": True, "status": "success", "invocation_id": inv_id, "state": state,
                "state_details": {k: v for k, v in (inv.get("state_details") or {}).items()
                                  if isinstance(v, (int, float))}}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "failed", "error": f"{type(exc).__name__}: {exc}"}


def _classify_output(name: str) -> str:
    low = str(name or "").lower()
    if any(k in low for k in ("quant.sf", "salmon", "tpm", "fpkm")):
        return "SALMON_QUANT"  # normalized / transcript-level: never feed to PyDESeq2
    if any(k in low for k in ("count", "counts", "matrix", "featurecounts")):
        return "GENE_COUNT_MATRIX"
    return "OTHER"


@registry.register("collect_galaxy_outputs",
                   "Collect output dataset IDs from a Galaxy invocation and classify the "
                   "output type (gene-level raw count matrix vs Salmon quant.sf).",
                   InvocationArgs, [WORKFLOW])
def collect_galaxy_outputs(args: InvocationArgs, ctx: ToolContext) -> dict[str, Any]:
    if not _configured(ctx):
        return _not_configured("collect_galaxy_outputs")
    inv_id = args.invocation_id or (_run(ctx).invocation_id if _run(ctx) else "")
    if not inv_id:
        return {"ok": False, "status": "CONFIG_REQUIRED", "error": "No invocation recorded"}
    try:
        gi = _gi(ctx)
        inv = gi.invocations.show_invocation(inv_id)
        outputs: list[dict[str, Any]] = []
        for label, ds in (inv.get("outputs") or {}).items():
            if not isinstance(ds, dict):
                continue
            name = str(ds.get("name", label))
            kind = _classify_output(name)
            outputs.append({"label": label, "dataset_id": ds.get("id", ""),
                            "name": name, "inferred_type": kind,
                            "usable_for_pydeseq2": kind == "GENE_COUNT_MATRIX",
                            "source": "invocation_outputs"})
        # Published UseGalaxy.org RNA-seq workflows do not declare workflow_outputs.
        # In that case, inspect the real invocation history contents instead.
        if not outputs:
            hid = inv.get("history_id") or (_run(ctx).remote_history_id if _run(ctx) else "")
            contents = gi.histories.show_history(hid, contents=True) if hid else []
            for ds in contents or []:
                if not isinstance(ds, dict):
                    continue
                name = str(ds.get("name", ""))
                kind = _classify_output(name)
                if kind == "OTHER":
                    continue
                outputs.append({"label": name, "dataset_id": ds.get("id", ""), "name": name,
                                "inferred_type": kind,
                                "usable_for_pydeseq2": kind == "GENE_COUNT_MATRIX",
                                "source": "history_contents_fallback"})
        salmon = [o for o in outputs if o["inferred_type"] == "SALMON_QUANT"]
        payload = {"ok": True, "status": "success", "invocation_id": inv_id, "outputs": outputs,
                   "outputs_source": outputs[0]["source"] if outputs else "none",
                   "warning": "Salmon quant.sf / TPM outputs are NOT raw counts and are rejected "
                              "until a tximport-equivalent conversion is validated" if salmon else ""}
        _update_run(ctx, output_manifest={"outputs": outputs})
        path = ctx.storage.write_json(ctx.subdir("logs") / "galaxy_outputs.json", payload)
        ctx.register_result("galaxy_output_manifest", path, {"n_outputs": len(outputs)})
        payload["artifact"] = ctx.storage.relative(path)
        return payload
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "failed", "error": f"{type(exc).__name__}: {exc}"}


class DownloadGalaxyResultsArgs(BaseModel):
    dataset_id: str
    file_name: str = "gene_counts.csv"


@registry.register("download_galaxy_results",
                   "Download a Galaxy output dataset into the task's counts/ directory.",
                   DownloadGalaxyResultsArgs, [WORKFLOW])
def download_galaxy_results(args: DownloadGalaxyResultsArgs, ctx: ToolContext) -> dict[str, Any]:
    if not _configured(ctx):
        return _not_configured("download_galaxy_results")
    dest = ctx.subdir("counts") / Path(args.file_name).name
    try:
        _gi(ctx).datasets.download_dataset(args.dataset_id, file_path=str(dest),
                                           use_default_filename=False)
        ctx.register_result("galaxy_result_file", dest, {"remote_dataset_id": args.dataset_id})
        return {"ok": True, "status": "success", "path": ctx.storage.relative(dest),
                "file_size": dest.stat().st_size, "remote_dataset_id": args.dataset_id}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "failed", "error": f"{type(exc).__name__}: {exc}"}


@registry.register("cancel_galaxy_workflow",
                   "Cancel a running Galaxy invocation and record the cancellation state.",
                   InvocationArgs, [WORKFLOW])
def cancel_galaxy_workflow(args: InvocationArgs, ctx: ToolContext) -> dict[str, Any]:
    if not _configured(ctx):
        return _not_configured("cancel_galaxy_workflow")
    inv_id = args.invocation_id or (_run(ctx).invocation_id if _run(ctx) else "")
    if not inv_id:
        return {"ok": False, "error": "No invocation recorded"}
    try:
        _gi(ctx).invocations.cancel_invocation(inv_id)
        _update_run(ctx, status="cancelled")
        return {"ok": True, "status": "cancelled", "invocation_id": inv_id,
                "cleanup_status": "remote_history_still_present",
                "note": "Call cleanup_galaxy_history to purge uploaded data"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "failed", "error": f"{type(exc).__name__}: {exc}"}


class CleanupGalaxyHistoryArgs(BaseModel):
    history_id: str = ""
    purge: bool = True


@registry.register("cleanup_galaxy_history",
                   "Delete/purge the remote Galaxy history and record the cleanup status.",
                   CleanupGalaxyHistoryArgs, [WORKFLOW])
def cleanup_galaxy_history(args: CleanupGalaxyHistoryArgs, ctx: ToolContext) -> dict[str, Any]:
    if not _configured(ctx):
        return _not_configured("cleanup_galaxy_history")
    run = _run(ctx)
    history_id = args.history_id or (run.remote_history_id if run else "")
    if not history_id:
        return {"ok": False, "error": "No remote history recorded"}
    try:
        _gi(ctx).histories.delete_history(history_id, purge=args.purge)
        for tr in ctx.db.query(RemoteTransfer).filter(RemoteTransfer.task_id == ctx.task_id).all():
            tr.cleanup_status = "purged" if args.purge else "deleted"
        _update_run(ctx, status="cleaned_up")
        return {"ok": True, "status": "success", "history_id": history_id,
                "cleanup_status": "purged" if args.purge else "deleted"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "failed", "error": f"{type(exc).__name__}: {exc}",
                "cleanup_status": "failed"}
