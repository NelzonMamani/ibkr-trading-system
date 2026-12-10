"""Run the P17 synthetic walkthrough."""
import argparse
from contextlib import redirect_stderr, redirect_stdout
import json
import os



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo",action="store_true",required=True)
    parser.parse_args()
    with open(os.devnull,"w") as sink, redirect_stdout(sink), redirect_stderr(sink):
        from src.strategies.time_based_seasonality.demo import synthetic_demo
        result = synthetic_demo()
    print(json.dumps(result))


if __name__ == "__main__":
    main()
