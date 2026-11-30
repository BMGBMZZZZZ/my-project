"""``python -m pudiag network.json [--json]``: diagnose a pandapower network file."""

import sys

import pandapower as pp

from . import diagnose

if __name__ == "__main__":
    arguments = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(arguments) != 1:
        sys.exit("usage: python -m pudiag <pandapower-network.json> [--json]")
    report = diagnose(pp.from_json(arguments[0]))
    print(report.to_json(indent=2) if "--json" in sys.argv else report.to_text())
    sys.exit(1 if report.errors() else 0)
