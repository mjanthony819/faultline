"""One command: python run.py

Builds the lab incidents by running and breaking a real pipeline, investigates each one, and scores the result.
Needs Python 3.12 or newer and git. Installs nothing.
"""
import argparse
import os
import shutil
import subprocess
import sys

if sys.version_info < (3, 12):
    sys.exit(f"Python 3.12 or newer is needed. This is {sys.version.split()[0]}.")
if not shutil.which("git"):
    sys.exit("git is needed and was not found.")

from lab.build import build, load  # noqa: E402
from lab.score import gates, gate_table, score, table  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--set", default="all", choices=["dev", "heldout", "fresh", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "all"])
    parser.add_argument("--skip-build", action="store_true", help="reuse the incidents already in ./incidents")
    parser.add_argument("--model", action="store_true", help="also ask the language model set in FAULTLINE_MODEL")
    parser.add_argument("--remediate", action="store_true", help="also recommend a change and prepare the approval package")
    args = parser.parse_args()
    names = list(load(args.set))
    if not args.skip_build:
        print("Running and breaking the pipeline to make incidents (about half a minute)...", flush=True)
        build(args.set)
    print("\nInvestigating...", flush=True)
    # Each incident is independent, so share them between a few processes. One at a time with a model, to not overload it.
    workers = 1 if args.model else min(4, os.cpu_count() or 1, len(names))
    command = "remediate" if args.remediate else "investigate"
    jobs = [subprocess.Popen([sys.executable, "-m", "faultline", command, *[f"incidents/{n}" for n in names[i::workers]],
                              *(["--model"] if args.model else [])], stdout=subprocess.PIPE, text=True, encoding="utf-8") for i in range(workers)]
    for job in jobs:
        print(job.communicate()[0], end="", flush=True)
    failed = any(job.returncode for job in jobs)
    print("\nScore against the answer keys, which the agent cannot see:\n")
    print(table(score(names)))
    print("\nOpen runs/<incident>/report.md to read a diagnosis.")
    if args.remediate:
        print("\nWhat was recommended, and where each change stands:\n")
        print(gate_table(gates(names)))
        print("\nEvery package is awaiting a person. Nothing was applied: faultline has no code that applies a change.")
        print("Open runs/<incident>/approval-package.md to read one.")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
