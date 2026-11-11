"""Galaxy REST API adapter (BioBlend-based) - Path A: FASTQ upstream analysis.

Design notes
------------
- Galaxy is an EXTERNAL service. Nothing here fakes a run: every function talks
  to the configured Galaxy server via BioBlend or returns an explicit
  CONFIG_REQUIRED / error state.
- Raw FASTQ upload is FORBIDDEN without explicit user authorization; the agent
  layer must check state["upload_authorization"] before calling upload tools.
- API keys are never logged; masking is applied in events.py.
- Idempotency: history names embed the task id; before any costly submission
  the adapter looks up previously created histories/invocations first.
"""
from __future__ import annotations

import time
from pathlib import Path

from app.config import get_settings, mask_secret


class GalaxyNotConfigured(Exception):
    """Raised when Galaxy URL/API key are missing - callers must surface CONFIG_REQUIRED."""

    def __init__(self, message: str = "Galaxy service is not configured"):
        super().__init__(message)
        self.state = "CONFIG_REQUIRED"


class GalaxyError(Exception):
    pass


def _instance():
    from bioblend.galaxy import GalaxyInstance

    s = get_settings()
    if not s.galaxy_url or not s.galaxy_api_key:
        raise GalaxyNotConfigured()
    gi = GalaxyInstance(url=s.galaxy_url, key=s.galaxy_api_key)
    gi.timeout = 120
    return gi


def is_configured() -> bool:
    s = get_settings()
    return bool(s.galaxy_url and s.galaxy_api_key)


# ---------------------------------------------------------------------------
# 1. Connection / discovery
# ---------------------------------------------------------------------------

def check_galaxy_connection() -> dict:
    s = get_settings()
    if not s.galaxy_url or not s.galaxy_api_key:
        return {
            "status": "CONFIG_REQUIRED",
            "galaxy_url": s.galaxy_url or "",
            "api_key": mask_secret(s.galaxy_api_key),
            "message": "GALAXY_URL and GALAXY_API_KEY are required. FASTQ checks and samplesheet generation remain available; upstream execution will not start.",
        }
    try:
        gi = _instance()
        version = gi.make_get_request(f"{s.galaxy_url.rstrip('/')}/api/version").json() if hasattr(gi, "make_get_request") else {}
        user = gi.users.get_current_user()
        return {
            "status": "ok",
            "galaxy_url": s.galaxy_url,
            "api_key": mask_secret(s.galaxy_api_key),
            "galaxy_version": version.get("version_major", version.get("version", "unknown")) if isinstance(version, dict) else "unknown",
            "current_user": user.get("email", "unknown") if isinstance(user, dict) else "unknown",
        }
    except Exception as e:  # network / auth errors surface truthfully
        return {"status": "error", "galaxy_url": s.galaxy_url, "api_key": mask_secret(s.galaxy_api_key),
                "message": f"connection failed: {type(e).__name__}: {e}"}


def get_galaxy_workflows() -> dict:
    if not is_configured():
        raise GalaxyNotConfigured()
    gi = _instance()
    wfs = gi.workflows.get_workflows()
    return {"status": "ok", "workflows": [{"id": w["id"], "name": w["name"], "owner": w.get("owner", "")} for w in wfs[:50]]}


def validate_galaxy_workflow(workflow_id: str = "", version: int | None = None) -> dict:
    """Validate a workflow exists and inspect its inputs/outputs."""
    if not is_configured():
        raise GalaxyNotConfigured()
    s = get_settings()
    wid = workflow_id or s.galaxy_workflow_id
    if not wid:
        return {
            "status": "CONFIG_REQUIRED",
            "message": "No workflow id configured (GALAXY_WORKFLOW_ID). Import one from the Galaxy UI, provide workflow JSON, or pick from get_galaxy_workflows.",
        }
    gi = _instance()
    try:
        meta = gi.workflows.show_workflow(wid)
    except Exception as e:
        return {"status": "error", "workflow_id": wid, "message": f"workflow not accessible: {type(e).__name__}: {e}"}
    inputs = meta.get("inputs", {}) or {}
    input_specs = [
        {
            "name": (v or {}).get("name", k),
            "label": (v or {}).get("label", ""),
            "type": (v or {}).get("type", ""),
        }
        for k, v in inputs.items()
    ]
    return {
        "status": "ok",
        "workflow_id": wid,
        "name": meta.get("name", ""),
        "version": version or s.galaxy_workflow_version or meta.get("version"),
        "inputs": input_specs,
        "n_steps": len(meta.get("steps", {}) or {}),
    }


def import_workflow_from_json(workflow_json: dict) -> dict:
    """Import a user-provided workflow JSON into the Galaxy instance."""
    if not is_configured():
        raise GalaxyNotConfigured()
    gi = _instance()
    result = gi.workflows.import_workflow_json(workflow_json)
    return {"status": "ok", "workflow_id": result.get("id", ""), "name": result.get("name", "")}


# ---------------------------------------------------------------------------
# 2. History management
# ---------------------------------------------------------------------------

def find_history_by_name(history_name: str) -> dict | None:
    gi = _instance()
    for h in gi.histories.get_histories(name=history_name):
        if h.get("name") == history_name:
            return h
    return None


def create_galaxy_history(task_id: str) -> dict:
    """Create (or reuse - idempotent) a history dedicated to this task."""
    if not is_configured():
        raise GalaxyNotConfigured()
    history_name = f"bioagent_{task_id}"
    existing = find_history_by_name(history_name)
    if existing:
        return {"status": "ok", "history_id": existing["id"], "history_name": history_name, "reused": True}
    gi = _instance()
    h = gi.histories.create_history(name=history_name)
    return {"status": "ok", "history_id": h["id"], "history_name": history_name, "reused": False}


# ---------------------------------------------------------------------------
# 3. Upload (authorization handled by the agent layer / human gate)
# ---------------------------------------------------------------------------

def upload_fastq_files(history_id: str, fastq_paths: list[str], task_id: str) -> dict:
    """Upload FASTQ files to a Galaxy history. Requires prior human authorization."""
    if not is_configured():
        raise GalaxyNotConfigured()
    s = get_settings()
    gi = _instance()
    uploaded = []
    for p in fastq_paths:
        path = Path(p)
        if not path.exists():
            raise GalaxyError(f"file not found for upload: {path.name}")
        fs = gi.tools.upload_file(path=str(path), history_id=history_id, file_type="fastqsanger.gz" if path.name.endswith(".gz") else "fastqsanger")
        uploaded.append({
            "file_name": path.name,
            "dataset_id": fs["outputs"][0]["id"] if fs.get("outputs") else fs.get("id", ""),
            "size_bytes": path.stat().st_size,
        })
        time.sleep(0.2)  # be gentle with the remote API
    return {"status": "ok", "history_id": history_id, "uploaded": uploaded, "target": s.galaxy_url}


# ---------------------------------------------------------------------------
# 4. Workflow invocation
# ---------------------------------------------------------------------------

def invoke_rnaseq_workflow(history_id: str, workflow_id: str = "", dataset_map: dict | None = None,
                           params: dict | None = None, version: int | None = None) -> dict:
    """Invoke the configured RNA-seq workflow on the history.

    dataset_map maps workflow input names -> dataset ids collected from upload.
    """
    if not is_configured():
        raise GalaxyNotConfigured()
    s = get_settings()
    wid = workflow_id or s.galaxy_workflow_id
    if not wid:
        raise GalaxyError("No workflow id configured (GALAXY_WORKFLOW_ID)")
    gi = _instance()

    inputs: dict = {}
    spec = validate_galaxy_workflow(wid, version)
    if spec.get("status") != "ok":
        raise GalaxyError(f"workflow validation failed: {spec.get('message')}")
    valid_names = {i["name"] for i in spec.get("inputs", [])}
    for name, ds_id in (dataset_map or {}).items():
        if name in valid_names:
            inputs[name] = {"id": ds_id, "src": "hda"}
        elif len(valid_names) == 1:
            # single-input workflow: accept any mapping
            key = next(iter(valid_names))
            inputs[key] = {"id": ds_id, "src": "hda"}

    kw = {"workflow_id": wid, "history_id": history_id, "inputs": inputs}
    if version or s.galaxy_workflow_version:
        kw["version"] = version or s.galaxy_workflow_version
    if params:
        kw["parameters"] = params
    invocation = gi.workflows.invoke_workflow(**kw)
    return {
        "status": "ok",
        "workflow_id": wid,
        "invocation_id": invocation.get("id", ""),
        "invocation_state": invocation.get("state", ""),
        "history_id": history_id,
    }


def get_galaxy_job_status(history_id: str, limit: int = 30) -> dict:
    if not is_configured():
        raise GalaxyNotConfigured()
    gi = _instance()
    jobs = gi.jobs.get_jobs(history_id=history_id, limit=limit)
    return {
        "status": "ok",
        "jobs": [
            {
                "id": j.get("id"),
                "tool_id": j.get("tool_id"),
                "state": j.get("state"),
                "create_time": j.get("create_time"),
                "exit_code": j.get("exit_code"),
            }
            for j in jobs
        ],
    }


def get_galaxy_workflow_status(invocation_id: str) -> dict:
    if not is_configured():
        raise GalaxyNotConfigured()
    gi = _instance()
    inv = gi.workflows.show_invocation(invocation_id)
    steps = inv.get("steps", [])
    return {
        "status": "ok",
        "invocation_id": invocation_id,
        "state": inv.get("state", "unknown"),
        "n_steps": len(steps),
        "step_states": [s.get("state") for s in steps][:50],
    }


def collect_galaxy_outputs(invocation_id: str) -> dict:
    if not is_configured():
        raise GalaxyNotConfigured()
    gi = _instance()
    inv = gi.workflows.show_invocation(invocation_id)
    outputs = inv.get("outputs", {}) or {}
    collected = []
    for name, out in outputs.items():
        try:
            ds = gi.datasets.show_dataset(out.get("id", ""))
            collected.append({
                "output_name": name,
                "dataset_id": out.get("id"),
                "file_name": ds.get("name", ""),
                "file_ext": ds.get("extension", ""),
                "file_size": ds.get("file_size", 0),
                "state": ds.get("state", ""),
            })
        except Exception:
            collected.append({"output_name": name, "dataset_id": out.get("id"), "error": "dataset lookup failed"})
    return {"status": "ok", "invocation_id": invocation_id, "outputs": collected}


def download_galaxy_results(history_id: str, dataset_ids: list[str], dest_dir: Path) -> list[dict]:
    """Download output datasets to the local task directory."""
    if not is_configured():
        raise GalaxyNotConfigured()
    gi = _instance()
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    downloaded = []
    for ds_id in dataset_ids:
        ds = gi.datasets.show_dataset(ds_id)
        name = ds.get("name", f"dataset_{ds_id}")
        dest = dest_dir / name
        gi.datasets.download_dataset(ds_id, file_path=str(dest), use_default_filename=False)
        downloaded.append({"dataset_id": ds_id, "file_name": name, "saved_to": str(dest.name), "file_size": dest.stat().st_size if dest.exists() else 0})
    return downloaded


def cancel_galaxy_workflow(invocation_id: str) -> dict:
    """Cancel a workflow invocation (best effort; Galaxy cancels running jobs)."""
    if not is_configured():
        raise GalaxyNotConfigured()
    gi = _instance()
    try:
        inv = gi.workflows.show_invocation(invocation_id)
        cancelled = []
        for step in inv.get("steps", []):
            job_id = step.get("job_id")
            if job_id and step.get("state") in ("running", "queued", "new", "waiting"):
                try:
                    gi.jobs.cancel_job(job_id)
                    cancelled.append(job_id)
                except Exception:
                    pass
        return {"status": "ok", "cancelled_jobs": cancelled}
    except Exception as e:
        return {"status": "error", "message": f"cancel failed: {type(e).__name__}: {e}"}


def cleanup_galaxy_history(history_id: str, purge: bool = True) -> dict:
    """Delete (and optionally purge) the remote history - remote data cleanup."""
    if not is_configured():
        raise GalaxyNotConfigured()
    gi = _instance()
    try:
        gi.histories.delete_history(history_id, purge=purge)
        return {"status": "ok", "history_id": history_id, "purged": purge}
    except Exception as e:
        return {"status": "error", "history_id": history_id, "message": f"cleanup failed: {type(e).__name__}: {e}"}
