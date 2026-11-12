import json
import urllib.error
import urllib.request

KEY = "sk-ODg3LTIyMDIxMzQwNjIwLTE3OTQ1MDE3MjgwOTQ="
BASE = "https://api.scnet.cn/api/llm/v1"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
H = {"Authorization": "Bearer " + KEY, "User-Agent": UA,
     "Content-Type": "application/json"}

req = urllib.request.Request(BASE + "/models", headers=H)
try:
    d = json.loads(urllib.request.urlopen(req, timeout=60).read())
    entries = d.get("data") or d.get("models") or []
    print("N_MODELS =", len(entries))
    for m in entries:
        if isinstance(m, dict):
            mid = m.get("id") or m.get("name") or m.get("model")
            extra = {k: m[k] for k in ("owned_by", "owner", "provider", "free",
                                       "is_free", "billing_type") if k in m}
            print(f"   {mid}  {json.dumps(extra, ensure_ascii=False) if extra else ''}")
        else:
            print("   ", m)
except urllib.error.HTTPError as e:
    print("HTTP", e.code, e.read().decode()[:400])
except Exception as e:
    print("ERR", type(e).__name__, str(e)[:200])
