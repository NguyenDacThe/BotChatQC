"""Offline only. Install PyMuPDF with Tesseract support in an isolated tools directory."""

import argparse
import hashlib
import importlib
import json
from pathlib import Path

from minhan.config import Settings
from minhan.kb import digest, source
from minhan.manifest import validate


def checkpoint(folder: Path, index: int, identity: str) -> str | None:
    path = folder / f"{index}.json"
    if not path.exists():
        return None
    row = json.loads(path.read_bytes())
    text = row["text"]
    if not isinstance(text, str) or row["pin"] != digest([identity, index, text]):
        raise ValueError("invalid_page_checkpoint")
    return text


def run(ids: list[str], tessdata: Path, dpi: int) -> None:
    pdf = importlib.import_module("pymupdf")
    root = Settings().dataset_root
    docs = {
        d.doc_id: d
        for d in validate(root).documents
        if d.kind == "PUBLIC_LAW" and d.bucket != "G-LOCK"
    }
    if not set(ids) <= docs.keys() or len(set(ids)) != len(ids):
        raise ValueError("invalid_ocr_scope")
    model = hashlib.sha256((tessdata / "vie.traineddata").read_bytes()).hexdigest()
    for key in ids:
        d = docs[key]
        profile = dict(
            source=d.sha256,
            record=d.record_id,
            engine=pdf.__version__,
            vie=model,
            dpi=dpi,
            format=1,
        )
        identity = digest(profile)
        folder = Path(".bootstrap/context/ocr") / identity
        folder.mkdir(exist_ok=True, parents=True)
        with pdf.open(stream=source(root, d), filetype="pdf") as doc:
            pages = []
            for number, page in enumerate(doc, 1):
                text = checkpoint(folder, number, identity)
                if text is None:
                    tp = page.get_textpage_ocr(
                        language="vie", dpi=dpi, full=True, tessdata=str(tessdata.resolve())
                    )
                    text = "\n".join(
                        " ".join(s["text"].strip() for s in line["spans"])
                        for block in page.get_text("dict", textpage=tp)["blocks"]
                        for line in block.get("lines", [])
                    )
                    tmp = folder / f"{number}.tmp"
                    tmp.write_text(
                        json.dumps(
                            dict(text=text, pin=digest([identity, number, text])),
                            ensure_ascii=False,
                        ),
                        encoding="utf8",
                    )
                    tmp.replace(folder / f"{number}.json")
                pages.append(dict(page=number, text=text))
            blob = json.dumps(
                dict(profile=profile, pages=pages), ensure_ascii=False, separators=(",", ":")
            ).encode()
            sha = hashlib.sha256(blob).hexdigest()
            out = folder / (sha + ".json")
            if out.exists() and out.read_bytes() != blob:
                raise ValueError("derivative_corrupted")
            if not out.exists():
                tmp = folder / "build.tmp"
                tmp.write_bytes(blob)
                tmp.replace(out)
            print(key, len(pages), identity, sha, "REVIEW_REQUIRED", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("ids", nargs="+")
    parser.add_argument("--tessdata", required=True, type=Path)
    parser.add_argument("--dpi", type=int, choices=(200, 250, 300), default=200)
    args = parser.parse_args()
    run(args.ids, args.tessdata, args.dpi)
