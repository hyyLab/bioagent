import json
import urllib.request
from collections import Counter
from datetime import datetime

def get(url):
    return json.loads(urllib.request.urlopen(url, timeout=15).read())

TID = "task_72bb7df3a4ba413b9360"  # gpt-6-luna completed run
events = get(f"http://127.0.0.1:8000/api/tasks/{TID}/events?limit=1000")

def ts(e):
    return datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00"))

decisions = [e for e in events if e["event_type"] == "decision"]
guard_actions = {"finish_guard", "repeat_guard", "llm_error_fallback"}
model_calls = [e for e in decisions
               if e.get("output_summary", {}).get("action") not in guard_actions]
guards = [e for e in decisions
          if e.get("output_summary", {}).get("action") in guard_actions]

print("total_events      =", len(events))
print("decision_events   =", len(decisions))
print("guard_events      =", len(guards))
print("real_model_calls  =", len(model_calls))

t_all = [ts(e) for e in events]
t_mc = sorted(ts(e) for e in model_calls)
span = (t_mc[-1] - t_mc[0]).total_seconds() / 60
print("model_call_span_minutes =", round(span, 1))
print("task_span_minutes       =", round((max(t_all) - min(t_all)).total_seconds() / 60, 1))
print("avg_model_rpm           =", round(len(model_calls) / max(span, 0.1), 1))

buckets = Counter(t.strftime("%H:%M") for t in t_mc)
print("model_calls_per_minute:")
for k in sorted(buckets):
    print("  ", k, "#" * buckets[k], buckets[k])
print("peak_model_rpm =", max(buckets.values()))
