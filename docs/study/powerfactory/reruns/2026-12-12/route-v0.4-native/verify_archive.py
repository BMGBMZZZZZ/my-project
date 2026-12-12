"""Check file membership, length and SHA-256 of the published TR4 archive."""

import hashlib
import json
from pathlib import Path


def main():
    archive = Path(__file__).resolve().parent
    manifest = json.loads((archive / "manifest.json").read_text(encoding="utf-8"))
    files = {p.relative_to(archive).as_posix(): p for p in archive.rglob("*")
             if p.is_file() and "__pycache__" not in p.parts and p != archive / "manifest.json"}
    missing = manifest.keys() - files.keys()
    unexpected = files.keys() - manifest.keys()
    if missing or unexpected:
        raise SystemExit(f"Missing files: {sorted(missing)}\nUnexpected files: {sorted(unexpected)}")
    for name, path in files.items():
        data = path.read_bytes()
        expected = manifest[name]
        if len(data) != expected["bytes"] or hashlib.sha256(data).hexdigest() != expected["sha256"]:
            raise SystemExit(f"Size or checksum mismatch: {name}")
    print(f"Verified {len(files)} published files")


if __name__ == "__main__":
    main()
