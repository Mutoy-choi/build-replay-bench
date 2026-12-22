"""Protocol smoke: observe a task, then voluntarily stop without a submission."""
import json
import sys

line = sys.stdin.readline()
if not line:
    raise SystemExit("Missing opening event")
opening = json.loads(line)
if "tools" not in opening:
    raise SystemExit("Missing public tool definitions")
print(json.dumps({"name": "observe_task", "arguments": {}}), flush=True)
line = sys.stdin.readline()
if not line or not json.loads(line).get("ok"):
    raise SystemExit("No successful observe_task reply")
print("null", flush=True)
