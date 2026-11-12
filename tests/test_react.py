"""ReAct loop tests: real whitelisted tool calls and observation-driven branching."""
from __future__ import annotations

from backend.agents.constants import DATA_QC, PLANNER, WORKFLOW
from backend.agents.graph import AGENT_DEFS
from backend.agents.llm import build_chat_model
from backend.agents.react import AgentDefinition, ReActRunner
from backend.db.models import AgentEvent
from backend.tools.registry import registry
from tests.conftest import DATA, base_state, register_dataset


def test_planner_react_executes_real_tools_and_feeds_observations(ctx):
    state = base_state(ctx, [])
    result = ReActRunner(ctx, llm=None).run(AGENT_DEFS[PLANNER], state, "planning")
    assert result.model_driven is False, "No key configured: must report NOT model-driven"
    assert result.rounds == 2
    assert [c["tool"] for c in result.tool_calls] == ["parse_research_request", "build_research_plan"]
    assert all(c["ok"] for c in result.tool_calls)
    assert result.observations[0]["parsed"]["research_goal"]
    plan = result.observations[1]["plan"]
    assert plan["organism"] == "Homo sapiens"
    assert plan["comparison"]["control"] == "Control"
    assert plan["requires_user_confirmation"] is True

    events = ctx.db.query(AgentEvent).filter(AgentEvent.task_id == ctx.task_id).all()
    kinds = [e.event_type for e in events]
    for expected in ("agent_start", "task_received", "decision", "tool_call",
                     "tool_result", "observation", "agent_completed"):
        assert expected in kinds, f"missing trace event {expected}"
    assert sum(1 for e in events if e.event_type == "observation") == 2
    assert all(e.duration_ms >= 0 for e in events)
    assert all("api_key" not in str(e.input_summary).lower() or "[REDACTED]" in str(e.input_summary)
               for e in events)


def test_observation_blocks_next_tool_call(ctx):
    ds = register_dataset(ctx, DATA / "tpm_matrix.csv")
    state = base_state(ctx, [{"id": ds, "file_name": "tpm_matrix.csv", "kind": "COUNT_MATRIX"}],
                       declared_data_type="TPM")
    result = ReActRunner(ctx, llm=None).run(AGENT_DEFS[DATA_QC], state, "qc")
    assert result.rounds == 1
    assert result.tool_calls[0]["tool"] == "inspect_count_matrix"
    assert "NOT_RAW_COUNTS" in str(result.observations[0].get("issues", []))
    assert result.stop_reason == "agent_decided_finish", \
        "The Agent must STOP after observing a blocker, not proceed to statistics"


def test_tool_whitelist_and_schema_enforcement(ctx):
    r = registry.invoke(DATA_QC, "run_pydeseq2", {}, ctx)
    assert not r.ok and "whitelist" in r.error
    r2 = registry.invoke(WORKFLOW, "search_pubmed", {"query": "x"}, ctx)
    assert not r2.ok and "whitelist" in r2.error
    r3 = registry.invoke(PLANNER, "parse_research_request", {"request": ""}, ctx)
    assert not r3.ok and "Invalid arguments" in r3.error
    r4 = registry.invoke(PLANNER, "__import__('os').system", {}, ctx)
    assert not r4.ok and "Unknown tool" in r4.error


def test_max_rounds_caps_tool_calls(ctx):
    ds = register_dataset(ctx, DATA / "raw_counts.csv")
    mds = register_dataset(ctx, DATA / "metadata.csv", "METADATA")
    state = base_state(ctx, [{"id": ds, "file_name": "raw_counts.csv", "kind": "COUNT_MATRIX"}])
    state["metadata_dataset_id"] = mds
    agent = AgentDefinition(DATA_QC, "restricted", max_tool_rounds=2, max_retries=1)
    result = ReActRunner(ctx, llm=None).run(agent, state, "qc")
    assert result.rounds == 2
    assert result.stop_reason == "max_rounds_reached"
    assert len(result.observations) == 2


def test_llm_tool_calling_is_explicitly_unverified_without_key(ctx):
    model = build_chat_model(ctx.settings)
    assert model is None
    state = base_state(ctx, [])
    result = ReActRunner(ctx, llm=model).run(AGENT_DEFS[PLANNER], state, "planning")
    assert result.model_driven is False
    assert registry.openai_schemas(PLANNER), "Tool schemas must still be generated for real LLM use"
    schema = registry.openai_schemas(PLANNER)[0]
    assert schema["type"] == "function" and "parameters" in schema["function"]


def test_model_driven_args_are_grounded_in_real_state_and_observation():
    """A model must not invent factual arguments; grounding injects real values."""
    from backend.agents.react import ground_tool_args

    state = {
        "user_request": "比较处理组与对照组的差异表达基因",
        "project_organism": "Homo sapiens",
        "datasets": [{"id": "ds_real", "file_name": "counts.csv", "kind": "COUNT_MATRIX"}],
        "available_groups": ["Control", "Treated"],
        "declared_data_type": "raw_counts",
        "user_confirmed_raw_counts": True,
        "research_plan": {"comparison": {"control": "Control", "treatment": "Treated"}},
        "metadata_artifact": "projects/p/tasks/t/qc/metadata.json",
        "significant_csv": "projects/p/tasks/t/differential_expression/significant_genes.csv",
        "results_csv": "projects/p/tasks/t/differential_expression/deseq2_results.csv",
        "organism_gprofiler_id": "hsapiens",
        "padj_threshold": 0.05,
        "log2fc_threshold": 1.0,
    }
    parsed = {"research_goal": "识别差异表达基因", "organism": "Homo sapiens",
              "data_input_type": "COUNT_MATRIX",
              "comparison": {"control": "Control", "treatment": "Treated", "direction": ""},
              "missing_information": []}
    observations = [
        {"tool_name": "parse_research_request", "ok": True, "parsed": parsed,
         "artifact": "projects/p/tasks/t/input/parsed.json"},
    ]

    args, fixes = ground_tool_args("parse_research_request",
                                   {"request": "模型编的请求", "samplesheet_groups": []},
                                   state, observations)
    assert args["request"] == state["user_request"]
    assert args["samplesheet_groups"] == ["Control", "Treated"]
    assert args["declared_data_type"] == "raw_counts"
    assert fixes

    args, fixes = ground_tool_args("inspect_count_matrix",
                                   {"dataset_id": "ds_hallucinated",
                                    "user_confirmed_raw_counts": False,
                                    "declared_data_type": "TPM"},
                                   state, observations)
    assert args["dataset_id"] == "ds_real"
    assert args["user_confirmed_raw_counts"] is True
    assert args["declared_data_type"] == "raw_counts"

    args, fixes = ground_tool_args("build_research_plan",
                                   {"parsed": {"research_goal": "模型自己编的目标"},
                                    "confirmed": True, "control": "", "treatment": ""},
                                   state, observations)
    assert args["parsed"] == parsed
    assert args["confirmed"] is False
    assert args["control"] == "Control" and args["treatment"] == "Treated"

    args, fixes = ground_tool_args("check_experimental_design",
                                   {"metadata_artifact": "ds_not_a_path"},
                                   state, observations)
    assert args["metadata_artifact"] == state["metadata_artifact"]
    assert args["control"] == "Control"

    args, fixes = ground_tool_args("run_go_enrichment",
                                   {"genes_file": "deg_up", "organism": "human"},
                                   state, observations)
    assert args["genes_file"] == state["significant_csv"]
    assert args["background_file"] == state["results_csv"]
    assert args["organism"] == "hsapiens"
    assert fixes
