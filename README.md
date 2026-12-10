# de-id-checker

A Python command-line tool that scans DICOM and SVS/TIFF headers and slide label images for PHI before medical imaging data leaves your hands.

## One forgotten header field is a reportable breach

Research imaging data gets shared constantly: with collaborators, with public archives, with machine learning teams. Before it goes out, every patient identifier has to be gone. In practice, identifiers hide in places that are easy to miss:

- A DICOM file carries hundreds of header elements, some nested inside sequences, some in vendor-private tags nobody documented.
- An Aperio SVS slide stores the original file name, scanner user and scan date inside a free-text `ImageDescription` string.
- Whole slide images often carry a photo of the physical slide label, with the patient name, accession number or barcode printed on it. The tissue image looks clean, and the label rides along unnoticed.

De-identification tools exist, but they fail silently when misconfigured, and a spot check of a few files by eye does not scale to thousands. One missed field can mean an IRB incident report, a pulled dataset and a damaged collaboration.

## An independent last check before the data ships

`deid_check.py` does not de-identify anything. It reads files the way a reviewer would and reports what is still there, so it works as a gate after whatever de-identification tool you already use.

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

## What a scan looks like

```
$ python deid_check.py data/

WARN data/scan.dcm: PatientIdentityRemoved: not set to YES
WARN data/scan.dcm: StudyDate: date present: <8 chars hidden>
FAIL data/scan.dcm: PatientName: <8 chars hidden>
WARN data/scan.dcm: private tags: 2 private elements, content unknown
FAIL data/slide.svs: ImageDescription Filename: <8 chars hidden>
WARN data/slide.svs: ImageDescription Date: scan date/time present: <8 chars hidden>
FAIL data/slide.svs: ImageDescription User: <6 chars hidden>
FAIL data/slide.svs: label image: image present and not blank; OCR read no text (barcode or handwriting may remain)
FAIL data/slide.svs: macro image: image present and not blank; OCR read no text (barcode or handwriting may remain)

2 scanned, 5 FAIL, 4 WARN, 0 skipped
```

`FAIL` means the file should not be shared as it is. `WARN` means a person should decide: shifted dates, for example, are often acceptable under a study protocol.

## Getting started

**Install**

Requires Python 3 and, for OCR of label images, the `tesseract` binary on your `PATH` (optional).

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

**Scan files or folders**

```
.venv/bin/python deid_check.py PATH [PATH ...]
```

Folders are scanned recursively. Files are recognized by content, so DICOM files without a `.dcm` extension are still found. Anything that is neither DICOM nor TIFF is listed as `SKIP`.

**Options**

| Option | Effect |
| --- | --- |
| `--allow REGEX` | Treat values that fully match as clean. Use it for your study's subject codes, for example `--allow '^SUBJ\d+$'`. |
| `--show-values` | Print the offending values. This puts PHI on your screen and in any log that captures it. |

**Exit codes**

| Code | Meaning |
| --- | --- |
| 0 | No `FAIL` findings. Warnings may be present. |
| 1 | At least one `FAIL` finding. |
| 2 | No DICOM or TIFF files were scanned. |

**Run the tests**

```
.venv/bin/python -m pytest
```

## Know the limits

A clean report lowers risk. It does not prove a dataset is free of PHI.

- Text burned into the main image pixels is not detected. OCR runs only on label and macro images.
- OCR does not read barcodes or handwriting, which is why any non-blank label fails.
- File and folder names are not checked.
- Label detection is written for Aperio SVS. Other slide formats, such as `.ndpi` or `.mrxs`, get a generic text scan or are skipped.
- The tool has been tested on synthetic files. Validate it against known-dirty samples from your own scanners before you rely on it.

<br>
