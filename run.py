#!/usr/bin/env python3
import argparse
import json

from pipeline import privacy, queries, rules
from pipeline.build import Builder


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--data", required=True, help="folder holding the four CSV files"
    )
    parser.add_argument("--out", default="out", help="output folder (default: out)")
    parser.add_argument("--key-file", default=".cdp_key", help="secret for made-up IDs")
    parser.add_argument("--no-date-shift", action="store_true")
    parser.add_argument(
        "--as-of", type=rules.parse_date, help="dates after this are impossible"
    )
    args = parser.parse_args()

    builder = Builder(
        args.data,
        privacy.load_key(args.key_file),
        not args.no_date_shift,
        args.as_of,
    )
    print(json.dumps(builder.run(args.out), indent=2))
    with queries.connect(f"{args.out}/clinical.db") as db:
        try:
            print(f"\nResearch question answer: {queries.research_question(db)}")
        except queries.Refused as refusal:
            print(f"\nResearch question: {refusal}")


if __name__ == "__main__":
    main()
