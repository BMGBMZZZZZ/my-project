"""Reopen the saved package 1 scenarios and verify their database values."""
from pkg1_scenarios import main, run


if __name__ == "__main__":
    raise SystemExit(main("pkg1", lambda ctx: run(ctx, verify_only=True)))
