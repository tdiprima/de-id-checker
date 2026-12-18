# de-id-checker — Technical reference

For installation and everyday use, see [README.md](README.md).

## What is checked

The checker is an independent gate after de-identification, not a de-identification tool.

**DICOM headers**

- Flags every person-name element, plus patient, accession, institution, device and specimen identifiers, at any nesting depth.
- Flags `BurnedInAnnotation`, `SpecimenLabelInImage` and slide label or overview image types.
- Flags ages over 89, which HIPAA treats as identifying.
- Scans free-text fields for patterns that look like SSNs, phone numbers, emails and surgical accession numbers.
- Warns about dates, private tags and a missing `PatientIdentityRemoved` flag.

**SVS and TIFF headers**

- Parses the Aperio `ImageDescription` and flags keys such as Filename, User, Title and Barcode.
- Checks TIFF tags that can name a person or machine: Artist, DocumentName, PageName, HostComputer, DateTime.

**Slide label and macro images**

- Finds the label and macro images embedded in an SVS file.
- Passes them only if they have been blanked. Any image with content fails.
- Runs Tesseract OCR, when installed, to report whether readable text is present.

**Built for safe use on real data**

- Offending values are hidden by default, so PHI does not leak into terminals or CI logs.
- A file that cannot be read counts as a failure, never as clean.
- Exit codes make it usable as a pipeline gate.

## File discovery

Folders are scanned recursively. Files are recognized by content, including DICOM files without a `.dcm` extension. Files that are neither DICOM nor TIFF are listed as `SKIP`. Multiple file or folder paths are accepted.

```sh
.venv/bin/python deid_check.py PATH [PATH ...]
```

## What a scan looks like

```
$ python deid_check.py data/

WARN data/scan.dcm: PatientIdentityRemoved: not set to YES
WARN data/scan.dcm: StudyDate: date present: <8 chars hidden>
FAIL data/scan.dcm: PatientName: <8 chars hidden>
WARN data/scan.dcm: private tags: 2 private elements, content unknown
FAIL data/slide.svs: ImageDescription Filename [page 0]: <8 chars hidden>
WARN data/slide.svs: ImageDescription Date [page 0]: scan date/time present: <8 chars hidden>
FAIL data/slide.svs: ImageDescription User [page 0]: <6 chars hidden>
FAIL data/slide.svs: label image [page 1]: image present and not blank; OCR read no text (barcode or handwriting may remain)
FAIL data/slide.svs: macro image [page 2]: image present and not blank; OCR read no text (barcode or handwriting may remain)

2 scanned, 5 FAIL, 4 WARN, 0 skipped
```

`FAIL` means the file should not be shared as it is. `WARN` means a person should decide: shifted dates, for example, are often acceptable under a study protocol.

## Options

| Option | Effect |
| --- | --- |
| `--allow REGEX` | Treat values that fully match as clean. Use it for your study's subject codes, for example `--allow '^SUBJ\d+$'`. |
| `--show-values` | Print the offending values. This puts PHI on your screen and in any log that captures it. |
| `--jobs N` | Number of worker processes (positive integer). Default: 1. Increase to scan files in parallel. Each worker can hold a decoded label image and run Tesseract; keep this low for large images or limited memory. |

If a worker dies, files without completed results receive a per-file `FAIL` and the report finishes. A broken pool cannot scan remaining files; rerun with fewer workers.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | No `FAIL` findings. Warnings may be present. |
| 1 | At least one `FAIL` finding. |
| 2 | No DICOM or TIFF files were scanned. |

## Run the tests

```sh
.venv/bin/python -m pytest
```

Tests run serially by default, so monkeypatches apply even when scanning several files. Tests using `--jobs` greater than 1 must not depend on patches reaching worker processes.

## Know the limits

A clean report lowers risk. It does not prove a dataset is free of PHI.

- Text burned into the main image pixels is not detected. OCR runs only on label and macro images.
- OCR does not read barcodes or handwriting, which is why any non-blank label fails.
- File and folder names are not checked.
- Label detection is written for Aperio SVS. Other slide formats, such as `.ndpi` or `.mrxs`, get a generic text scan or are skipped.
- The tool has been tested on synthetic files. Validate it against known-dirty samples from your own scanners before you rely on it.
