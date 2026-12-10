#!/usr/bin/env python3
"""De-identification checker: scan DICOM and SVS/TIFF headers and slide labels for PHI.

Usage:
    python deid_check.py PATH [PATH ...] [--allow REGEX] [--show-values]

PATH is a file or a directory (scanned recursively).
--allow REGEX   values that fully match are treated as clean, e.g. '^SUBJ\\d+$'
--show-values   print the offending values (default: hidden, so PHI stays out of logs)

Exit code: 0 = no FAIL findings (WARNs allowed), 1 = FAIL found, 2 = nothing scanned.

Limits: cannot see PHI burned into pixel data, and does not judge file names.
"""
import argparse
import re
import shutil
import subprocess
import sys
import tempfile
import warnings
from pathlib import Path

import numpy as np
import pydicom
from pydicom.datadict import dictionary_has_tag
from pydicom.multival import MultiValue
import tifffile

PLACEHOLDER = re.compile(r"^(|0+|x+|anon\w*|de-?identified|removed|none|unknown|n/?a)$", re.I)

# Non-date DICOM attributes that identify a person, site or specimen (PS3.15 Annex E subset).
# Every PN (person name) element is also flagged, whatever its keyword.
DICOM_FAIL = {
    "PatientID", "OtherPatientIDs", "PatientAddress", "PatientTelephoneNumbers",
    "PatientMotherBirthName", "PatientComments", "AdditionalPatientHistory",
    "MedicalRecordLocator", "AccessionNumber", "StudyID", "InstitutionName",
    "InstitutionAddress", "InstitutionalDepartmentName", "StationName",
    "DeviceSerialNumber", "ImageComments", "ContainerIdentifier",
    "SpecimenIdentifier", "LabelText", "BarcodeValue",
}
DICOM_TEXT_VRS = {"LO", "LT", "SH", "ST", "UT"}

TEXT_PATTERNS = {
    "SSN": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    "email": re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b"),
    "phone": re.compile(r"\(?\b\d{3}\)?[-. ]\d{3}[-. ]\d{4}\b"),
    "accession number": re.compile(r"\b[A-Z]{1,3}-?\d{2}-\d{3,7}\b"),
    "date": re.compile(r"\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b"),
}

APERIO_FAIL = re.compile(r"filename|title|user|barcode|patient|name|mrn|accession|case|birth|dob", re.I)
TIFF_TAGS = {269: "DocumentName", 285: "PageName", 306: "DateTime", 315: "Artist", 316: "HostComputer"}
TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")


def is_clean(text, allow):
    text = text.replace("^", " ").strip()
    return bool(PLACEHOLDER.match(text) or (allow and allow.fullmatch(text)))


def show(text, reveal):
    return repr(text[:80]) if reveal else f"<{len(text)} chars hidden>"


def scan_text(item, text, reveal):
    """Findings for PHI-looking patterns inside free text."""
    return [
        ("WARN" if kind == "date" else "FAIL", item, f"looks like {kind}: {show(text, reveal)}")
        for kind, rx in TEXT_PATTERNS.items()
        if rx.search(text)
    ]


def check_dicom(path, allow, reveal):
    ds = pydicom.dcmread(path, stop_before_pixels=True, force=True)
    if not ds:
        raise ValueError("no DICOM elements found")
    out = []
    if ds.get("PatientIdentityRemoved", "") != "YES":
        out.append(("WARN", "PatientIdentityRemoved", "not set to YES"))
    if ds.get("BurnedInAnnotation", "") == "YES":
        out.append(("FAIL", "BurnedInAnnotation", "YES: text is burned into the pixels"))
    if ds.get("SpecimenLabelInImage", "") == "YES":
        out.append(("FAIL", "SpecimenLabelInImage", "YES: slide label is visible in the image"))
    image_type = str(ds.get("ImageType", ""))
    if "LABEL" in image_type or "OVERVIEW" in image_type:
        out.append(("FAIL", "ImageType", "slide label/overview image"))

    private = 0
    for el in ds.iterall():  # includes elements nested in sequences
        if el.tag.is_private:
            private += 1
            continue
        if el.VR == "SQ" or el.value is None:
            continue
        name = el.keyword or str(el.tag)
        # Judge each value of a multivalued element on its own.
        values = el.value if isinstance(el.value, MultiValue) else [el.value]
        for text in map(str, values):
            if is_clean(text, allow):
                continue
            if el.VR == "PN" or name in DICOM_FAIL:
                out.append(("FAIL", name, show(text, reveal)))
            elif el.VR in ("DA", "DT"):
                out.append(("WARN", name, f"date present: {show(text, reveal)}"))
            elif name == "PatientAge" and re.fullmatch(r"\d{3}Y", text) and int(text[:3]) > 89:
                out.append(("FAIL", name, "age over 89"))
            elif el.VR in DICOM_TEXT_VRS:
                out += scan_text(name, text, reveal)
    if private:
        out.append(("WARN", "private tags", f"{private} private elements, content unknown"))
    return out


def ocr(img):
    """Text tesseract reads from the image, or None if OCR is not available."""
    if not shutil.which("tesseract"):
        return None
    with tempfile.TemporaryDirectory() as tmp:  # the label copy is deleted on exit
        tmp_file = str(Path(tmp) / "label.tif")
        try:
            tifffile.imwrite(tmp_file, img)
            run = subprocess.run(["tesseract", tmp_file, "stdout"],
                                 capture_output=True, text=True, timeout=120)
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
    return " ".join(run.stdout.split()) if run.returncode == 0 else None


def is_blank(img):
    """True only if every pixel is (nearly) the same value: one odd pixel means content."""
    if img.size == 0:
        return True
    # Integer images get a small tolerance for compression noise (3 of 255 levels for uint8).
    # Float images have no known scale, so they must be exactly uniform.
    tolerance = np.iinfo(img.dtype).max // 64 if img.dtype.kind in "iu" else 0
    return float(img.max()) - float(img.min()) <= tolerance


def check_label(page, kind, reveal):
    try:
        img = page.asarray()
    except Exception as e:  # missing codec (pip install imagecodecs) or damaged image
        return [("FAIL", kind, f"image present, could not decode ({type(e).__name__}): inspect by eye")]
    if is_blank(img):  # a de-id tool blanked it
        return []
    msg = "image present and not blank"
    text = ocr(img)
    if text:
        msg += f"; OCR text: {show(text, reveal)}"
    elif text is not None:
        msg += "; OCR read no text (barcode or handwriting may remain)"
    return [("FAIL", f"{kind} image", msg)]


def check_tiff(path, allow, reveal):
    out = []
    with tifffile.TiffFile(path) as tif:
        for page in tif.pages:
            desc = page.description or ""
            aperio = desc.startswith("Aperio")
            # Aperio marks the label and macro pages on line 2 of the description.
            label = re.search(r"^(label|macro)\b", desc, re.M | re.I)
            kind = label.group(1).lower() if label else None
            # Fallback for an unnamed page: subfiletype 1 alone only means "reduced resolution",
            # which pyramid levels also carry. Levels are tiled, label and macro are stripped.
            if not kind and aperio and not page.is_tiled:
                kind = {1: "label", 9: "macro"}.get(page.subfiletype)
            if kind:
                out += check_label(page, kind, reveal)

            if aperio:
                for part in desc.split("|")[1:]:
                    key, _, val = (s.strip() for s in part.partition("="))
                    item = f"ImageDescription {key}"
                    if is_clean(val, allow):
                        continue
                    if APERIO_FAIL.search(key):
                        out.append(("FAIL", item, show(val, reveal)))
                    elif key.lower() in ("date", "time"):
                        out.append(("WARN", item, f"scan date/time present: {show(val, reveal)}"))
                    else:
                        out += scan_text(item, val, reveal)
            else:
                out += scan_text("ImageDescription", desc, reveal)

            for code, name in TIFF_TAGS.items():
                tag = page.tags.get(code)
                if tag and not is_clean(str(tag.value), allow):
                    sev = "WARN" if code in (306, 316) else "FAIL"
                    out.append((sev, f"TIFF tag {name}", show(str(tag.value), reveal)))
    return list(dict.fromkeys(out))  # pyramid levels repeat the same metadata


# First tag group of a dataset saved without the Part 10 preamble, in either byte order.
BARE_DICOM_START = tuple(
    group.to_bytes(2, order) for group in (0x0002, 0x0004, 0x0008, 0x0010) for order in ("little", "big")
)


def starts_like_dicom(head):
    """True if the file opens with a standard DICOM tag: a dataset saved without the Part 10 preamble."""
    return head[:2] in BARE_DICOM_START and any(
        dictionary_has_tag(int.from_bytes(head[:2], order) << 16 | int.from_bytes(head[2:4], order))
        for order in ("little", "big")
    )


def validate_bare_dicom(path):
    """Raise unless a suspected preamble-less DICOM parses into only standard or private elements."""
    with warnings.catch_warnings():  # pydicom warns loudly on damaged data
        warnings.simplefilter("ignore")
        ds = pydicom.dcmread(path, stop_before_pixels=True, force=True)
        if not ds or not all(el.keyword or el.tag.is_private for el in ds):
            raise ValueError("starts like DICOM but does not parse cleanly, file may be damaged")


def checker_for(path):
    """The check function for a recognized file, None for an unsupported one.

    Raises for a file that looks like DICOM but cannot be read; main() reports that as FAIL.
    """
    with open(path, "rb") as f:
        head = f.read(132)
    if head[128:132] == b"DICM" or path.suffix.lower() in (".dcm", ".dicom"):
        return check_dicom
    if head[:4] in TIFF_MAGIC:
        return check_tiff
    if starts_like_dicom(head):
        # Suspected DICOM that cannot be read must fail the scan, not be skipped: this raises.
        validate_bare_dicom(path)
        return check_dicom
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description="Scan DICOM and SVS/TIFF files for PHI before sharing.")
    ap.add_argument("paths", nargs="+", type=Path)
    ap.add_argument("--allow", type=re.compile, help="regex: values that fully match are clean")
    ap.add_argument("--show-values", action="store_true", help="print offending values (PHI!)")
    args = ap.parse_args(argv)

    files = []
    for p in args.paths:
        files += sorted(f for f in p.rglob("*") if f.is_file()) if p.is_dir() else [p]

    scanned = fails = warns = skipped = 0
    for f in files:
        try:
            check = checker_for(f)
            if check is None:
                print(f"SKIP {f}: not DICOM or TIFF")
                skipped += 1
                continue
            findings = check(f, args.allow, args.show_values)
        except Exception as e:  # an unreadable file is not a clean file
            findings = [("FAIL", "file", f"could not read ({type(e).__name__}: {str(e)[:100]})")]
        scanned += 1
        if not findings:
            print(f"OK   {f}")
        for sev, item, msg in findings:
            print(f"{sev} {f}: {item}: {msg}")
            fails += sev == "FAIL"
            warns += sev == "WARN"

    print(f"\n{scanned} scanned, {fails} FAIL, {warns} WARN, {skipped} skipped")
    if not scanned:
        return 2
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
