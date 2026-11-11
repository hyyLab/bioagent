from __future__ import annotations

from pathlib import Path
from typing import Any

from bioresearch.config import get_settings


class GalaxyConfigurationError(RuntimeError):
    pass


class GalaxyAuthorizationError(PermissionError):
    pass


def _client():
    settings = get_settings()
    if not settings.galaxy_configured:
        raise GalaxyConfigurationError("GALAXY_URL and GALAXY_API_KEY must be configured.")
    try:
        from bioblend.galaxy import GalaxyInstance
    except ImportError as exc:
        raise GalaxyConfigurationError("BioBlend is not installed.") from exc
    return GalaxyInstance(url=settings.galaxy_url, key=settings.galaxy_api_key)


def check_galaxy_connection() -> dict[str, Any]:
    gi = _client()
    try:
        user = gi.users.get_current_user()
        return {
            "connected": True,
            "user": user.get("username") or user.get("email"),
            "server": get_settings().galaxy_url,
        }
    except Exception as exc:
        return {
            "connected": False,
            "server": get_settings().galaxy_url,
            "error": f"{type(exc).__name__}: {exc}",
        }


def get_galaxy_workflows() -> list[dict[str, Any]]:
    gi = _client()
    return [
        {
            "id": item.get("id"),
            "name": item.get("name"),
            "version": item.get("version"),
            "number_of_steps": item.get("number_of_steps"),
            "published": item.get("published"),
        }
        for item in gi.workflows.get_workflows()
    ]


def validate_galaxy_workflow(workflow_id: str) -> dict[str, Any]:
    if not workflow_id.strip():
        raise ValueError("workflow_id is required.")
    gi = _client()
    workflow = gi.workflows.show_workflow(workflow_id)
    steps = workflow.get("steps", {})
    inputs = []
    outputs = []
    for step_id, step in steps.items():
        if step.get("type") == "data_input":
            inputs.append(
                {
                    "step_id": str(step_id),
                    "label": step.get("label"),
                    "input_type": step.get("input_type"),
                }
            )
        for output_name in (step.get("workflow_outputs") or []):
            outputs.append({"step_id": str(step_id), "name": output_name})
    return {
        "id": workflow.get("id"),
        "name": workflow.get("name"),
        "number_of_steps": workflow.get("number_of_steps", len(steps)),
        "inputs": inputs,
        "outputs": outputs,
        "raw_workflow_definition": workflow,
    }


def create_galaxy_history(name: str) -> str:
    history = _client().histories.create_history(name=name)
    return str(history["id"])


def upload_fastq_files(
    file_paths: list[Path],
    history_id: str,
    *,
    user_authorized: bool,
) -> list[dict[str, Any]]:
    if not user_authorized:
        raise GalaxyAuthorizationError(
            "The user has not explicitly authorized transfer of raw FASTQ data to Galaxy."
        )
    if not file_paths:
        raise ValueError("No FASTQ files were supplied.")
    gi = _client()
    uploaded = []
    for path in file_paths:
        if not path.is_file() or not path.name.lower().endswith(
            (".fastq", ".fq", ".fastq.gz", ".fq.gz")
        ):
            raise ValueError(f"Not a readable FASTQ/FASTQ.GZ file: {path.name}")
        result = gi.tools.upload_file(str(path), history_id, file_type="fastqsanger")
        uploaded.append(
            {
                "file_name": path.name,
                "dataset_id": result.get("outputs", [{}])[0].get("id"),
            }
        )
    return uploaded


def invoke_rnaseq_workflow(
    workflow_id: str,
    history_id: str,
    inputs: dict[str, dict[str, str]],
    parameters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not workflow_id or not history_id:
        raise ValueError("workflow_id and history_id are required.")
    invocation = _client().workflows.invoke_workflow(
        workflow_id,
        inputs=inputs,
        params=parameters or {},
        history_id=history_id,
        import_inputs_to_history=True,
    )
    return {
        "invocation_id": invocation.get("id"),
        "history_id": history_id,
        "workflow_id": workflow_id,
        "raw": invocation,
    }


def get_galaxy_invocation_status(invocation_id: str) -> dict[str, Any]:
    if not invocation_id:
        raise ValueError("invocation_id is required.")
    result = _client().workflows.show_invocation(invocation_id)
    return result


def cancel_galaxy_invocation(invocation_id: str) -> dict[str, Any]:
    if not invocation_id:
        raise ValueError("invocation_id is required.")
    return _client().workflows.cancel_invocation(invocation_id)


def cleanup_galaxy_history(history_id: str) -> None:
    if not history_id:
        raise ValueError("history_id is required.")
    _client().histories.delete_history(history_id)
