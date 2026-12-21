import argparse
import json
from pathlib import Path

from pydantic import ValidationError

from minhan.config import Settings
from minhan.manifest import ManifestError, validate


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate the dataset and ACL without writes.")
    parser.add_argument("--root", type=Path)
    parser.add_argument(
        "--dry-run", action="store_true", help="Validation always runs in dry-run mode."
    )
    parser.add_argument(
        "--emit-acl",
        action="store_true",
        help="Print local staging ACL JSON only. Never publish or ingest.",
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
    if args.emit_acl:
        print(
            json.dumps(
                {
                    "corpus": corpus.input_sha256,
                    "activation_default": "deny",
                    "records": {
                        d.record_id: {"group": d.bucket, "allow": sorted(d.allowed)}
                        for d in corpus.documents
                    },
                },
                sort_keys=True,
            )
        )
        return 0
    print(
        json.dumps(
            {
                "status": "PASS",
                "documents": len(corpus.documents),
                "logical": len({d.doc_id for d in corpus.documents}),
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
