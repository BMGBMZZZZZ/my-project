"""Restore only the pinned input subtrees, without adding Git repositories to the study."""
import argparse
import csv
import hashlib
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
INPUTS = (
    ("source_cases", "cases", "db74192b72d0fa40a12c8371b75938935f40ec91", "projects/tr4-typical"),
    ("source_workflow", "workflow", "231e9ff8233d857c4ac8e23a7eea54b49a4c62de", "cases/tr4-typical"),
)


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def verify_blobs(directory, label):
    with (HERE / "input_git_blobs.csv").open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            path = PurePosixPath(row["file"])
            if path.parts[0] != label:
                continue
            data = directory.joinpath(*path.parts[1:]).read_bytes()
            blob = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
            if blob != row["git_blob"]:
                raise ValueError(f"Git blob mismatch for {path}")


def restore(base, existing, spec):
    label, name, commit, subtree = spec
    target = base / label
    marker = ".tr4-source-revision"
    if target.exists():
        if (target / marker).read_text().strip() != commit:
            raise ValueError(f"Unexpected revision in {target}")
        verify_blobs(target, label)
        print(f"Verified {label} {commit}")
        return
    with tempfile.TemporaryDirectory(dir=base, prefix="tr4-restore-") as tmp:
        work = Path(tmp)
        if existing is None:
            repo = work / "upstream"
            repo.mkdir()
            git(repo, "init", "--bare", "--quiet")
            git(repo, "fetch", "--quiet", "--depth=1", f"https://github.com/BMGBMZZZZZ/{name}.git", commit)
        else:
            repo = existing / label
        if git(repo, "rev-parse", "--verify", commit + "^{commit}") != commit:
            raise ValueError(f"Unavailable commit in {name}")
        archive = work / "inputs.zip"
        git(repo, "-c", "core.autocrlf=false", "archive", "--format=zip", f"--output={archive}", commit, "--", subtree)
        export = work / "export"
        export.mkdir()
        with zipfile.ZipFile(archive) as contents:
            for member in contents.infolist():
                if member.is_dir():
                    continue
                rel = PurePosixPath(member.filename)
                if not rel.is_relative_to(subtree) or ".." in rel.parts or ".git" in rel.parts:
                    raise ValueError(f"Unexpected path in Git export: {rel}")
                dest = export.joinpath(*rel.parts)
                dest.parent.mkdir(parents=True, exist_ok=True)
                with contents.open(member) as src, dest.open("xb") as out:
                    shutil.copyfileobj(src, out)
        verify_blobs(export, label)
        (export / marker).write_text(commit + "\n", encoding="ascii")
        export.rename(target)
    print(f"Restored {label} {commit}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, default=HERE, help="Directory that will contain both input trees")
    parser.add_argument("--existing", type=Path, help="Offline source directory containing source_cases and source_workflow Git clones")
    args = parser.parse_args()
    base = args.destination.resolve()
    base.mkdir(parents=True, exist_ok=True)
    for source in INPUTS:
        restore(base, args.existing, source)
