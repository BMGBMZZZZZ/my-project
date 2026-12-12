"""PowerFactory 2024 native static motor-start bindings."""
import json
from pathlib import Path

FIELD = json.loads(Path(__file__).with_name("motor_start_native_interface.json").read_text(encoding="utf8"))
