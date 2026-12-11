# de-id-checker

**Check medical imaging files for protected health information (PHI) before sharing them.**

Run this after de-identification as an independent safety check. It reports potential identifiers in DICOM and SVS/TIFF headers and embedded SVS label and macro images. It does not remove PHI or modify files.

## Quick start

### 1. Install (once)

From the project directory, with Python 3 and `uv` available:

```sh
uv sync
```

Tesseract is optional for optical character recognition (OCR) of slide labels.

### 2. Scan your data

```sh
.venv/bin/python deid_check.py /path/to/data
```

Replace `/path/to/data` with your file or folder. Folders are scanned recursively; you can also supply multiple paths.

### 3. Review the results

Results appear in the terminal. Potentially sensitive values are hidden by default.

| Result | What to do |
| --- | --- |
| `FAIL` | Do not share the affected file as-is. Fix the issue and rescan. |
| `WARN` | Review the finding against your study protocol. |
| `SKIP` | File was not recognized as DICOM or TIFF; review separately if relevant. |
| No failures | Review warnings and remaining risks before sharing. |

Unreadable files count as failures. If no supported files were scanned, the tool returns exit code 2.

## Important limits

**A clean scan reduces risk. It does not certify that data is PHI-free.**

- Text embedded in the main image pixels and file/folder names are not checked.
- OCR cannot reliably detect barcodes or handwriting; non-blank SVS labels and macro images fail even if OCR finds no text.
- Other slide formats have limited or no coverage.
- Validate against known-dirty samples from your own scanners before relying on this tool.

For detailed checks, automation, options and tests, see [TECHNICAL.md](TECHNICAL.md).
