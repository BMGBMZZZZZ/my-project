"""PowerFactory 2024 bindings used by the T4 controlled study."""
import json
from pathlib import Path

PF = json.loads(Path(__file__).with_name("controlled_native_interface.json").read_text(encoding="utf8"))
