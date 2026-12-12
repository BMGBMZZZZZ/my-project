"""Check the published historical inputs and the optional private T4 model."""

import argparse
import csv
import hashlib
from pathlib import Path


ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-t4", action="store_true", help="also require the original T4 PFD")
    options = parser.parse_args()
    checked = 0
    absent = []
    with (ROOT / "历史依赖SHA256.csv").open(encoding="utf-8-sig", newline="") as stream:
        for entry in csv.DictReader(stream):
            path = (ROOT / entry["path"]).resolve()
            if not path.is_relative_to(ROOT):
                raise ValueError("Path outside archive root")
            if entry["archive_sha256"]:
                size = int(entry["bytes"])
                expected_hash = entry["archive_sha256"]
            else:
                if not path.is_file():
                    absent.append(entry["path"])
                    continue
                size = None
                expected_hash = entry["original_sha256"]
            if size is not None and path.stat().st_size != size:
                raise ValueError(f"Size mismatch: {entry['path']}")
            if hashlib.sha256(path.read_bytes()).hexdigest() != expected_hash:
                raise ValueError(f"SHA-256 mismatch: {entry['path']}")
            checked += 1
    print(f"Verified {checked} historical files")
    for name in absent:
        print(f"External frozen input: {name}")
    return int(bool(absent) and options.require_t4)


if __name__ == "__main__":
    raise SystemExit(main())
