"""Run T4 static motor starting and export "pkg7_motor.csv".

PowerFactory functions: controlled ComLdf and static ComMot with Complete short circuit.
Licences: Scripting and Automation, Motor Starting Functions.
"""
from pf_common import main
from motor_start_controlled import body


if __name__ == "__main__":
    raise SystemExit(main("pkg7", body))
