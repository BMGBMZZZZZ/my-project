"""Verify the published archive without launching PowerFactory."""
import hashlib
import json
from pathlib import Path

root = Path(__file__).resolve().parent
manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
actual = {file.relative_to(root).as_posix() for file in root.rglob("*")
          if file.is_file() and file.name != "manifest.json"}
if actual != set(manifest):
    raise SystemExit(f"Missing: {sorted(set(manifest)-actual)}; extra: {sorted(actual-set(manifest))}")
for name, record in manifest.items():
    payload = (root / name).read_bytes()
    if len(payload) != record["bytes"] or hashlib.sha256(payload).hexdigest() != record["sha256"]:
        raise SystemExit(f"Archive byte mismatch: {name}")
print(f"Verified {len(manifest)} files")
