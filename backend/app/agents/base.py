"""Base ReAct agent: real tool-calling loop driven by LLM decisions.

- Every action goes through the whitelisted tool registry (Pydantic-validated).
- Every tool observation is fed back into the next model round (ReAct).
- When no LLM is available, a deterministic tool plan is executed instead;
  the mode is recorded so it is never confused with LLM reasoning.
- Strict bounds: max tool-call rounds + retries; no infinite loops.
"""
from __future__ import annotations

import json
import time

from app.agents.prompts import build_agent_prompt
from app.events import record_event
from app.llm.provider import LLMNotAvailable, get_llm, parse_json_action
from app.tools import ToolContext, ToolError, execute_tool, tool_schemas_for_agent


class TaskCancelled(Exception):
    pass


class CancelFlag:
    def __init__(self):
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    @property
    def cancelled(self) -> bool:
        return self._cancelled


cancel_registry: dict[str, CancelFlag] = {}


def check_cancelled(task_id: str) -> None:
    flag = cancel_registry.get(task_id)
    if flag and flag.cancelled:
        raise TaskCancelled(f"task {task_id} cancelled by user")


class BaseAgent:
    NAME = "BaseAgent"
    SYSTEM_PROMPT = ""
    MAX_TOOL_CALLS = 5
    MAX_RETRIES = 1

    def __init__(self):
        self.llm = get_llm()
        self._ctx: ToolContext | None = None

    @property
    def mode(self) -> str:
        return "llm" if self.llm else "deterministic"

    # ------------------------------------------------------------------
    def run(self, ctx: ToolContext, brief: str, stage: str = "") -> dict:
        check_cancelled(ctx.task_id)
        self._ctx = ctx
        t0 = time.perf_counter()
        record_event(ctx.task_id, self.NAME, "agent_start",
                     input_summary={"brief": brief[:400], "stage": stage, "mode": self.mode})
        try:
            if self.llm:
                result = self._react(ctx, brief, stage)
            else:
                result = self._deterministic(ctx, brief, stage)
            record_event(ctx.task_id, self.NAME, "agent_completed",
                         output_summary={"result_keys": list(result.keys()) if isinstance(result, dict) else []},
                         duration_ms=(time.perf_counter() - t0) * 1000)
            return result
        except TaskCancelled:
            record_event(ctx.task_id, self.NAME, "agent_failed",
                         output_summary={"error": "cancelled by user"}, status="cancelled")
            raise
        except Exception as e:
            record_event(ctx.task_id, self.NAME, "agent_failed",
                         output_summary={"error": f"{type(e).__name__}: {e}"}, status="error",
                         duration_ms=(time.perf_counter() - t0) * 1000)
            raise

    # ------------------------------------------------------------------
    def _react(self, ctx: ToolContext, brief: str, stage: str) -> dict:
        """Real ReAct loop: model decides actions from observations each round."""
        assert self.llm is not None
        system_prompt = self.SYSTEM_PROMPT + "\n\n" + build_agent_prompt(self.NAME)
        history: list[dict] = []
        tool_calls = 0
        last_error = ""

        for round_i in range(self.MAX_TOOL_CALLS + 1):
            check_cancelled(ctx.task_id)
            user_prompt = self._compose_user_prompt(brief, stage, history, last_error, round_i)
            try:
                resp = self.llm.chat(system_prompt, user_prompt)
                action = parse_json_action(resp.content)
            except LLMNotAvailable as e:
                # LLM went away mid-run - fall through to deterministic plan
                record_event(ctx.task_id, self.NAME, "agent_failed",
                             output_summary={"error": f"LLM unavailable: {e}", "fallback": "deterministic plan"},
                             status="warning")
                return self._deterministic(ctx, brief, stage)
            except ValueError as e:
                last_error = str(e)
                history.append({"role": "system", "note": "上一次输出不是合法 JSON，请重新输出"})
                if round_i >= self.MAX_TOOL_CALLS:
                    raise
                continue

            if "final_answer" in action and action.get("final_answer") is not None:
                record_event(ctx.task_id, self.NAME, "agent_thought",
                             input_summary={"decision": str(action.get("thought", ""))[:200]})
                return action["final_answer"]

            act = action.get("action") or {}
            tool_name = act.get("tool", "")
            if not tool_name:
                last_error = "missing action.tool"
                history.append({"role": "system", "note": last_error})
                continue

            record_event(ctx.task_id, self.NAME, "agent_thought",
                         input_summary={"decision": f"call {tool_name}", "rationale": str(action.get("thought", ""))[:200]})
            tool_calls += 1
            try:
                obs = execute_tool(self.NAME, tool_name, act.get("args") or {}, ctx)
            except ToolError as e:
                obs = {"status": "error", "error": str(e)}
            history.append({
                "tool": tool_name,
                "args": _shrink(act.get("args") or {}),
                "observation": _shrink(obs),
            })
            if obs.get("status") == "error" and self.MAX_RETRIES <= 0:
                break

        return {"status": "warning", "message": "max tool call rounds reached without final answer",
                "tool_calls": tool_calls}

    def _compose_user_prompt(self, brief: str, stage: str, history: list[dict], last_error: str, round_i: int) -> str:
        parts = [f"## 当前任务\n{brief}"]
        if stage:
            parts.append(f"## 阶段\n{stage}")
        if self._ctx is not None:
            state_summary = self.state_brief(self._ctx)
            if state_summary:
                parts.append(f"## 任务状态摘要（仅供决策参考，不是工具输出）\n{json.dumps(state_summary, ensure_ascii=False, default=str)[:2500]}")
        if history:
            parts.append("## 历史动作与观察结果\n" + json.dumps(history, ensure_ascii=False, default=str)[:6000])
        if last_error:
            parts.append(f"## 上次错误\n{last_error}")
        parts.append(
            f"## 第 {round_i + 1} 轮\n请输出一个 JSON 对象（action 调用工具 或 final_answer 结束）。"
            f"你最多还有 {self.MAX_TOOL_CALLS - round_i} 次工具调用机会。"
        )
        return "\n\n".join(parts)

    def state_brief(self, ctx: ToolContext) -> dict:
        """Subclasses override: minimal state fields for decisions (never full matrices)."""
        return {}

    # ------------------------------------------------------------------
    def _deterministic(self, ctx: ToolContext, brief: str, stage: str) -> dict:
        """No-LLM fallback: scripted tool plan, executed through the same registry."""
        plan = self.deterministic_plan(ctx)
        results = {}
        for tool_name, args in plan:
            check_cancelled(ctx.task_id)
            record_event(ctx.task_id, self.NAME, "agent_thought",
                         input_summary={"decision": f"call {tool_name}", "mode": "deterministic plan"})
            try:
                obs = execute_tool(self.NAME, tool_name, args, ctx)
            except ToolError as e:
                obs = {"status": "error", "error": str(e)}
            results[tool_name] = obs
            if obs.get("status") == "error" and obs.get("blocking"):
                break
        return {"status": "deterministic", "results": results}

    def deterministic_plan(self, ctx: ToolContext) -> list[tuple[str, dict]]:
        return []


def _shrink(obj, limit: int = 900):
    """Compact observations for prompt context."""
    s = json.dumps(obj, ensure_ascii=False, default=str)
    if len(s) > limit:
        return s[:limit] + "...(truncated)"
    return obj
