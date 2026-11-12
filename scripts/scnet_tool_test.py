import json
import time
import urllib.error
import urllib.request

KEY = "sk-ODg3LTIyMDIxMzQwNjIwLTE3OTQ1MDE3MjgwOTQ="
BASE = "https://api.scnet.cn/api/llm/v1"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
H = {"Authorization": "Bearer " + KEY, "User-Agent": UA,
     "Content-Type": "application/json"}

TOOLS = [{
    "type": "function",
    "function": {
        "name": "parse_research_request",
        "description": "Parse the user's research request into structured intent",
        "parameters": {
            "type": "object",
            "properties": {
                "request": {"type": "string", "description": "verbatim user request"},
                "samplesheet_groups": {"type": "array", "items": {"type": "string"}},
                "declared_data_type": {"type": "string",
                                       "enum": ["raw_counts", "TPM", "FPKM", ""]},
            },
            "required": ["request", "samplesheet_groups"],
        },
    },
}]

BODY = {
    "messages": [
        {"role": "system", "content": "You are the research planner. You MUST call a tool. "
         "Real groups available: Control, Treated. Data type: raw_counts."},
        {"role": "user", "content": "比较处理组与对照组的差异表达基因"},
    ],
    "tools": TOOLS,
    "tool_choice": "auto",
    "temperature": 0.1,
    "max_tokens": 800,
}

for model in ["Kimi-K3.1-Pro", "DeepSeek-V4.1-Flash-1017"]:
    body = dict(BODY, model=model)
    t0 = time.time()
    try:
        d = json.loads(urllib.request.urlopen(
            urllib.request.Request(BASE + "/chat/completions",
                                   data=json.dumps(body).encode(), headers=H),
            timeout=180).read())
        dt = round(time.time() - t0, 1)
        msg = d["choices"][0]["message"]
        calls = msg.get("tool_calls") or []
        usage = d.get("usage", {})
        print("=" * 8, model, f"{dt}s tool_calls={len(calls)}")
        if calls:
            fn = calls[0]["function"]
            args = fn.get("arguments")
            print("   name=", fn.get("name"))
            print("   args=", (args if isinstance(args, str) else json.dumps(args))[:240])
        else:
            print("   content=", repr(str(msg.get("content"))[:220]))
        print("   usage=", {k: usage.get(k) for k in ("prompt_tokens", "completion_tokens")})
    except urllib.error.HTTPError as e:
        print("=" * 8, model, "HTTP", e.code, e.read().decode()[:250])
    except Exception as e:
        print("=" * 8, model, type(e).__name__, str(e)[:160])
