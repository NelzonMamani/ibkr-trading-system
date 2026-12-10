"""Run a reproducible synthetic two-month momentum rotation. No broker connection."""
import argparse
from dataclasses import asdict
import json

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", required=True, action="store_true")
    parser.parse_args()
    # The strategy package logs application configuration during import. Keep stdout machine-readable.
    from contextlib import redirect_stdout
    from io import StringIO
    with redirect_stdout(StringIO()):
        from src.strategies.cross_sectional_relative_strength_rotation.rotation_demo import demo_snapshots
        from src.strategies.cross_sectional_relative_strength_rotation.rotation_replay import replay_snapshots
    steps = replay_snapshots(demo_snapshots(), starting_cash=10_000, method="RETURN_21",
                             target_count=1, exit_rank=1, maximum_weight=.45, fee_per_share=.01)
    print(json.dumps({"evidence": "SYNTHETIC_OFFLINE_ONLY_NO_EMPIRICAL_PERFORMANCE",
                      "broker_orders": 0, "steps": [asdict(step) for step in steps]}, default=str))


if __name__ == "__main__":
    main()
