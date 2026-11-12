import json
import time
import urllib.error
import urllib.request

KEY = "sk-ODg3LTIyMDIxMzQwNjIwLTE3OTQ1MDE3MjgwOTQ="
BASE = "https://api.scnet.cn/api/llm/v1"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
H = {"Authorization": "Bearer " + KEY, "User-Agent": UA,
     "Content-Type": "application/json"}

ALL = ["DeepSeek-V4.1-Flash-1017", "Kimi-K3.1-Pro", "Kimi-K3.1-Pro-Highspeed",
       "GLM-5.3-Flash", "MiniMax-M3.1-Flash", "Qwen3.8-Flash", "GLM-5.3",
       "MiniMax-M3", "DeepSeek-V4.1-Flash", "Kimi-K3", "DeepSeek-V4-Pro-0813",
       "Qwen3.8-Max", "DeepSeek-V4-Flash-0731", "GLM-5.2", "Spark-X2.5",
       "GLM-5.1", "Qwen3.7-Max", "Kimi-K2.7-Code", "Kimi-K2.6", "Kimi-K2.5",
       "GLM-5", "MiniMax-M2.7", "MiniMax-M2.5", "Qwen3.7-Plus", "Qwen3.6-Plus",
       "Qwen3.6-Flash", "Qwen3.6-27B", "Qwen3.5-122B-A10B", "MiMo-V2.5-Pro",
       "Qwen3-235B-A22B", "SCNet-Max"]

usable = []
for model in ALL:
    body = {"model": model,
            "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 5}
    t0 = time.time()
    try:
        d = json.loads(urllib.request.urlopen(
            urllib.request.Request(BASE + "/chat/completions",
                                   data=json.dumps(body).encode(), headers=H),
            timeout=90).read())
        dt = round(time.time() - t0, 1)
        content = str(d["choices"][0]["message"].get("content", ""))[:20]
        print(f"  OK   {model:32s} {dt}s  {content!r}")
        usable.append(model)
    except urllib.error.HTTPError as e:
        detail = e.read().decode()[:80].replace("\n", " ")
        print(f"  {e.code}  {model:32s} {detail}")
    except Exception as e:
        print(f"  ERR  {model:32s} {type(e).__name__} {str(e)[:60]}")
    time.sleep(0.5)

print("\nUSABLE (no 402):", usable)
