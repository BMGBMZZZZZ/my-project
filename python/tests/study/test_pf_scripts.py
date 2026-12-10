"""Part 5 (PowerFactory scripts): syntax and format only. 未在 PowerFactory 中运行过 — nothing here runs them."""

from __future__ import annotations

import json
import py_compile
import re

import pytest

import pf_fixtures as fx

SCRIPTS = sorted(fx.SCRIPTS.glob("*.py"))
PACKAGES = [p for p in SCRIPTS if re.match(r"pkg\d_", p.name)]
STATUSES = {"待我核对", "已核对"}


def _iface():
    return json.loads(fx.INTERFACE.read_text(encoding="utf-8"))


def _has(data, dotted):
    node = data
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return False
        node = node[part]
    return True


def test_eight_packages_and_the_common_module():
    assert [p.name[:4] for p in PACKAGES] == [f"pkg{i}" for i in range(8)]
    assert (fx.SCRIPTS / "pf_common.py").is_file()


@pytest.mark.parametrize("path", SCRIPTS, ids=lambda p: p.name)
def test_compiles(path, tmp_path):
    py_compile.compile(str(path), cfile=str(tmp_path / "x.pyc"), doraise=True)


@pytest.mark.parametrize("path", PACKAGES, ids=lambda p: p.name)
def test_package_status_has_evidence(path):
    directory = fx.SCRIPTS.parent / "verification"
    status = json.loads((directory / "study_status.json").read_text(encoding="utf-8"))[path.name[:4]]
    assert status["status"] in {"pending", "executed", "partial", "awaiting_protection", "blocked"}
    if status["status"] != "pending":
        assert (directory / status["evidence"]).is_file()


@pytest.mark.parametrize("path", PACKAGES, ids=lambda p: p.name)
def test_package_names_functions_and_licences(path):
    text = path.read_text(encoding="utf-8")
    assert "PowerFactory functions:" in text and re.search(r"Licences?:", text)
    assert re.search(r'main\("pkg\d"', text)


def test_interface_is_json_and_every_name_has_a_status():
    data = _iface()

    def walk(node, path):
        if isinstance(node, dict) and "value" in node:
            assert node.get("status") in STATUSES, path
            return 1
        if isinstance(node, dict):
            return sum(walk(v, f"{path}.{k}") for k, v in node.items() if not k.startswith("_") and k != "exports")
        return 0

    assert walk(data, "") > 50
    for name in ("licence", "packages", "paths", "project", "classes", "commands", "attributes", "options", "exports"):
        assert name in data, name


def test_every_name_used_by_a_script_is_in_the_interface():
    data = _iface()
    prefix = {"attr": "attributes.", "opt": "options.", "cmd": "commands.", "cls": "classes.", "get": "attributes.",
              "set": "attributes.", "set_options": "options.", "find": "classes."}
    missing = []
    for path in SCRIPTS:
        text = path.read_text(encoding="utf-8")
        for fn, p in prefix.items():
            for m in re.finditer(r'ctx\.%s\((?:[^"()]+?,\s*)?"([\w.]+)"\s*[,)]' % fn, text):
                if not _has(data, p + m.group(1)):
                    missing.append((path.name, p + m.group(1)))
        for m in re.finditer(r'iface\.v\("([\w.]+)"\s*[,)]', text):
            if not _has(data, m.group(1)):
                missing.append((path.name, m.group(1)))
    assert not missing


def test_no_powerfactory_name_written_into_a_script():
    """Attribute, folder and class names come from the interface; no literal in a call."""
    bad = []
    for path in SCRIPTS:
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if re.search(r'\.(SetAttribute|GetAttribute|GetProjectFolder|CreateObject|GetFromStudyCase)\("', line):
                bad.append(f"{path.name}:{i}")
    assert not bad


def test_exports_written_are_declared_and_declared_are_written():
    spec = fx.exports_spec()
    written = set()
    for path in PACKAGES:
        written |= set(re.findall(r'"(pkg\d_[\w]+\.csv)"', path.read_text(encoding="utf-8")))
    written.discard("pkg3_hourly_input_pf.csv")  # pkg3's input for PowerFactory (loads negated), not an export
    assert written == set(spec)
    for name, cols in spec.items():
        assert len(cols) == len(set(cols)) and all(re.fullmatch(r"[a-z0-9_]+", c) for c in cols), name


def test_every_package_has_a_licence_gate_and_a_guide():
    data = _iface()
    for i in range(8):
        assert f"pkg{i}" in data["packages"]
        for need in data["packages"][f"pkg{i}"]["needs"]:
            assert need in data["licence"], (i, need)
        assert (fx.REPO / f"docs/study/powerfactory/guides/pkg{i}.md").is_file()


# keys the scripts build by concatenation (the regex above cannot see them)
DYNAMIC = [f"attributes.{c}.{q}" for c in ("line", "transformer")
           for q in ("p_from_mw", "q_from_mvar", "p_to_mw", "q_to_mvar", "i_from_ka", "i_to_ka", "loading_percent", "loss_mw")] + \
          ["attributes.source.p_mw", "attributes.source.q_mvar", "attributes.external_grid.p_mw", "attributes.external_grid.q_mvar"] + \
          [f"options.short_circuit.{k}" for k in ("method_iec", "method_complete", "case_max", "case_min")]


def test_concatenated_keys_are_in_the_interface():
    data = _iface()
    assert [k for k in DYNAMIC if not _has(data, k)] == []
