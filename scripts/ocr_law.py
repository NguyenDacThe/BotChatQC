"""Offline only. Install PyMuPDF with Tesseract support in an isolated tools directory."""

import argparse
import hashlib
import importlib
import json
import re
from pathlib import Path
from typing import Any

from minhan.config import Settings
from minhan.kb import digest, legal_page, source
from minhan.manifest import validate


def checkpoint(folder: Path, index: int, identity: str) -> str | None:
    path = folder / f"{index}.json"
    if not path.exists():
        return None
    row = json.loads(path.read_bytes())
    text = row["text"]
    if (
        not isinstance(text, str)
        or not text.strip()
        or row["pin"] != digest([identity, index, text])
    ):
        raise ValueError("invalid_page_checkpoint")
    return text


def extraction_mode(native: str, image_fraction: float) -> str:
    text = legal_page(native)
    if not text and not image_fraction:
        return "empty"
    if "\ufffd" in text or "\x00" in text or "(cid:" in text:
        return "damaged"
    if image_fraction >= 0.12:
        return "mixed" if native.strip() else "scan"
    if not text or not re.search("[À-ỹĐđ]", text):
        return "inspect"
    return "native"


def extract_page(page: Any, mode: str, tessdata: Path, dpi: int) -> str:
    if mode not in {"mixed", "scan", "damaged"}:
        return str(page.get_text())
    # Partial OCR preserves native text and only examines uncovered image areas.
    tp = page.get_textpage_ocr(
        language="vie", dpi=dpi, full=mode != "mixed", tessdata=str(tessdata.resolve())
    )
    return str(page.get_text(textpage=tp, sort=True))


def rotated_image(page: Any, pdf: Any, tessdata: Path, dpi: int) -> str:
    # Explicit operator selection only, for a sideways form under a native header.
    images = page.get_image_info()
    if not images or legal_page(page.get_text()):
        raise ValueError("ambiguous_image_region")
    clip = pdf.Rect(images[0]["bbox"])
    for image in images[1:]:
        clip |= pdf.Rect(image["bbox"])
    matrix = pdf.Matrix(dpi / 72, dpi / 72).prerotate(90)
    pix = page.get_pixmap(matrix=matrix, clip=clip, colorspace=pdf.csGRAY)
    tess = importlib.import_module("tesserocr")
    with tess.PyTessBaseAPI(path=str(tessdata.resolve()), lang="vie", psm=tess.PSM.AUTO) as api:
        api.SetImageBytes(pix.samples, pix.width, pix.height, 1, pix.stride)
        api.SetSourceResolution(dpi)
        return str(api.GetUTF8Text())


def run(
    ids: list[str], tessdata: Path | None, dpi: int, max_ocr: int = 2, rotate: tuple[int, ...] = ()
) -> None:
    pdf = importlib.import_module("pymupdf")
    root = Settings().dataset_root
    docs = {
        d.doc_id: d
        for d in validate(root).documents
        if d.kind == "PUBLIC_LAW" and d.bucket != "G-LOCK"
    }
    if not set(ids) <= docs.keys() or len(set(ids)) != len(ids) or (rotate and len(ids) != 1):
        raise ValueError("invalid_ocr_scope")
    model = (
        hashlib.sha256((tessdata / "vie.traineddata").read_bytes()).hexdigest()
        if tessdata
        else None
    )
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
        legacy = Path(".bootstrap/context/ocr") / digest(profile)
        profile.update(format=3, rotate=sorted(set(rotate)))
        if rotate:
            profile["tesseract"] = importlib.import_module("tesserocr").tesseract_version()
        identity = digest(profile)
        folder = Path(".bootstrap/context/ocr") / identity
        folder.mkdir(exist_ok=True, parents=True)
        with pdf.open(stream=source(root, d), filetype="pdf") as doc:
            if any(n < 1 or n > len(doc) for n in rotate):
                raise ValueError("invalid_image_page")
            pages = []
            for number, page in enumerate(doc, 1):
                native = page.get_text()
                fraction = max(
                    (
                        pdf.Rect(info["bbox"]).get_area() / page.rect.get_area()
                        for info in page.get_image_info()
                    ),
                    default=0.0,
                )
                mode = extraction_mode(native, fraction)
                text = native
                if number in rotate:
                    mode = "rotated_image"
                if mode in {"mixed", "scan", "damaged", "rotated_image"}:
                    cached = checkpoint(folder, number, identity)
                    if cached is None and fraction >= 0.9 and mode in {"scan", "mixed"}:
                        cached = checkpoint(legacy, number, legacy.name)
                        if cached is not None:
                            mode = "legacy_scan"
                    if cached is None:
                        if not tessdata or max_ocr <= 0:
                            raise ValueError("local_ocr_required_or_limit")
                        max_ocr -= 1
                        cached = (
                            rotated_image(page, pdf, tessdata, dpi)
                            if number in rotate
                            else extract_page(page, mode, tessdata, dpi)
                        )
                        if not cached.strip():
                            raise ValueError("empty_ocr")
                        tmp = folder / f"{number}.tmp"
                        tmp.write_text(
                            json.dumps(
                                dict(text=cached, pin=digest([identity, number, cached])),
                                ensure_ascii=False,
                            ),
                            encoding="utf8",
                        )
                        tmp.replace(folder / f"{number}.json")
                    text = cached
                # Retain physical word boxes for table/reading-order review. Never
                # infer a cell value or authorize a page from the parser decision.
                pages.append(
                    dict(
                        page=number,
                        text=legal_page(text),
                        mode=mode,
                        native_hash=digest(native),
                        words=page.get_text("words"),
                    )
                )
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
    parser.add_argument("--tessdata", type=Path)
    parser.add_argument("--dpi", type=int, choices=(200, 250, 300), default=200)
    parser.add_argument("--max-ocr", type=int, choices=range(3), default=2)
    parser.add_argument("--rotate-image-90", type=int, nargs="+", default=[])
    args = parser.parse_args()
    run(args.ids, args.tessdata, args.dpi, args.max_ocr, tuple(args.rotate_image_90))
