import argparse
import json
from pathlib import Path

from pydantic import ValidationError

from vibecoding.config import Settings
from vibecoding.manifest import ManifestError, validate


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate the dataset and ACL without writes.")
    parser.add_argument("--root", type=Path)
    parser.add_argument(
        "--dry-run", action="store_true", help="Validation always runs in dry-run mode."
    )
    args = parser.parse_args()
    try:
        corpus = validate(args.root or Settings().dataset_root)
    except ManifestError as error:
        blocked = str(error) == "missing_input"
        print(json.dumps({"status": "BLOCKED" if blocked else "FAIL", "code": str(error)}))
        return 2 if blocked else 1
    except ValidationError:
        print('{"status":"BLOCKED","code":"invalid_settings"}')
        return 2
    print(
        json.dumps(
            {
                "status": "PASS",
                "documents": len(corpus.documents),
                "pairs": corpus.allow + corpus.deny,
                "allow": corpus.allow,
                "deny": corpus.deny,
                "input_sha256": corpus.input_sha256,
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
