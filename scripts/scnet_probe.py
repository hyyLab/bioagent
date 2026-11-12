import json
import urllib.error
import urllib.request

KEY = "sk-ODg3LTIyMDIxMzQwNjIwLTE3OTQ1MDE3MjgwOTQ="

CANDIDATES = [
    "https://ai.scnet.cn/v1",
    "https://ai.scnet.cn/api/v1",
    "https://ai.scnet.cn/openai/v1",
    "https://api.scnet.cn/v1",
    "https://www.scnet.cn/v1",
    "https://scnet.cn/v1",
]

for base in CANDIDATES:
    url = base + "/models"
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + KEY})
    try:
        d = json.loads(urllib.request.urlopen(req, timeout=30).read())
        ids = d.get("data") or d.get("models") or []
        print(f"=== {base}: OK ({len(ids)} entries) ===")
        for m in ids[:40]:
            if isinstance(m, dict):
                print("  ", m.get("id") or m.get("name") or m)
            else:
                print("  ", m)
        break
    except urllib.error.HTTPError as e:
        body = e.read().decode()[:150].replace("\n", " ")
        print(f"=== {base}: HTTP {e.code} {body}")
    except Exception as e:
        print(f"=== {base}: {type(e).__name__} {str(e)[:120]}")
