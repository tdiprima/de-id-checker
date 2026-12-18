import re
import os

import subprocess

import numpy as np
import pytest
import tifffile
from pydicom.dataset import Dataset

import deid_check as dc

REAL_OCR = dc.ocr


@pytest.fixture(autouse=True)
def no_tesseract(monkeypatch):
    """Results must not depend on whether tesseract is installed: tests opt in to OCR."""
    monkeypatch.setattr(dc, "ocr", lambda img: None)


def write_dicom(path, **attrs):
    ds = Dataset()
    for key, value in attrs.items():
        setattr(ds, key, value)
    ds.save_as(path, implicit_vr=True, little_endian=True)
    return path


def write_svs(path, label, kind="label"):
    desc = "Aperio Image Library v12\r\n16x16|Filename = Doe_John_S20-12345|Date = 01/02/20|MPP = 0.25"
    tifffile.imwrite(path, np.zeros((16, 16, 3), "uint8"), description=desc, metadata=None)
    tifffile.imwrite(path, label, description=f"Aperio Image Library v12\r\n{kind} 32x32",
                     metadata=None, append=True)
    return path


def found(findings, sev):
    return {f.item for f in findings if f.severity == sev}


def test_dirty_dicom(tmp_path):
    f = write_dicom(tmp_path / "a.dcm", PatientName="Doe^John", PatientID="MRN123",
                    StudyDate="20200102", PatientAge="092Y", StudyDescription="call 631-555-1234")
    out = dc.check_dicom(f, None)
    assert {"PatientName", "PatientID", "PatientAge", "StudyDescription"} <= found(out, "FAIL")
    assert {"StudyDate", "PatientIdentityRemoved"} <= found(out, "WARN")


def test_clean_dicom(tmp_path):
    f = write_dicom(tmp_path / "a.dcm", PatientName="ANONYMOUS", PatientID="SUBJ001",
                    PatientIdentityRemoved="YES", Modality="SM")
    assert found(dc.check_dicom(f, None), "FAIL") == {"PatientID"}
    assert dc.check_dicom(f, re.compile(r"SUBJ\d+")) == []


def test_dicom_label_image(tmp_path):
    f = write_dicom(tmp_path / "a.dcm", ImageType=["ORIGINAL", "PRIMARY", "LABEL", "NONE"])
    assert "ImageType" in found(dc.check_dicom(f, None), "FAIL")


def test_dicom_nested_identifiers(tmp_path):
    specimen, other_id = Dataset(), Dataset()
    specimen.SpecimenIdentifier = "S20-12345"
    other_id.PatientID = "MRN123"
    f = write_dicom(tmp_path / "a.dcm", PatientIdentityRemoved="YES",
                    SpecimenDescriptionSequence=[specimen], OtherPatientIDsSequence=[other_id])
    assert {"SpecimenIdentifier", "PatientID"} <= found(dc.check_dicom(f, None), "FAIL")


def test_dicom_image_flags(tmp_path):
    flags = {"BurnedInAnnotation": "YES", "SpecimenLabelInImage": "YES",
             "ImageType": ["DERIVED", "PRIMARY", "OVERVIEW", "NONE"]}
    for key, value in flags.items():
        f = write_dicom(tmp_path / f"{key}.dcm", PatientIdentityRemoved="YES", **{key: value})
        assert found(dc.check_dicom(f, None), "FAIL") == {key}
    f = write_dicom(tmp_path / "no.dcm", PatientIdentityRemoved="YES",
                    BurnedInAnnotation="NO", SpecimenLabelInImage="NO")
    assert dc.check_dicom(f, None) == []


def test_dicom_private_tags_warn_without_values(tmp_path, capsys):
    ds = Dataset()
    ds.PatientIdentityRemoved = "YES"
    ds.add_new(0x00090010, "LO", "ACME")
    ds.add_new(0x00091001, "LO", "Roe^Jane MRN 9876543")
    f = tmp_path / "a.dcm"
    ds.save_as(f, implicit_vr=True, little_endian=True)
    out = dc.check_dicom(f, None)
    assert out == [dc.Finding("WARN", "private tags", "2 private elements, content unknown")]
    assert dc.main([str(f), "--show-values"]) == 0
    assert "Roe" not in capsys.readouterr().out


def test_svs_with_label(tmp_path):
    noise = np.random.default_rng(0).integers(0, 255, (32, 32, 3), "uint8")
    out = dc.check_tiff(write_svs(tmp_path / "a.svs", noise), None)
    assert {"ImageDescription Filename", "label image"} <= found(out, "FAIL")
    assert "ImageDescription Date" in found(out, "WARN")


NOISE = np.random.default_rng(1).integers(0, 255, (32, 32, 3), "uint8")


@pytest.mark.parametrize("kind", ["label", "macro"])
@pytest.mark.parametrize("ocr_result, note", [
    ("Roe Jane S20-999", "OCR text"),
    ("", "OCR read no text"),
    (None, "image present and not blank"),  # no tesseract, failed or timed out
])
def test_nonblank_label_or_macro_fails(tmp_path, monkeypatch, capsys, kind, ocr_result, note):
    monkeypatch.setattr(dc, "ocr", lambda img: ocr_result)
    f = write_svs(tmp_path / "a.svs", NOISE, kind)
    [finding] = [x for x in dc.check_tiff(f, None) if x.item == f"{kind} image"]
    assert finding.severity == "FAIL" and note in finding.note
    assert dc.main([str(f)]) == 1
    assert "Roe" not in capsys.readouterr().out  # OCR text hidden by default


@pytest.mark.parametrize("kind", ["label", "macro"])
def test_undecodable_label_or_macro_fails(tmp_path, monkeypatch, kind):
    def broken(self, *a, **k):
        raise ValueError("no codec")

    monkeypatch.setattr(tifffile.TiffPage, "asarray", broken)
    f = write_svs(tmp_path / "a.svs", NOISE, kind)
    out = dc.check_tiff(f, None)
    assert f"{kind} image" in found(out, "FAIL")


def timeout(args, **kwargs):
    raise subprocess.TimeoutExpired(args, 120)


@pytest.mark.parametrize("run, expected", [
    (lambda args, **k: subprocess.CompletedProcess(args, 0, " Roe  Jane\n", ""), "Roe Jane"),
    (lambda args, **k: subprocess.CompletedProcess(args, 1, "", "error"), None),
    (timeout, None),
])
def test_ocr_outcomes_and_temp_cleanup(monkeypatch, run, expected):
    seen = []

    def fake_run(args, **kwargs):
        seen.append(dc.Path(args[1]))
        assert seen[0].exists()  # label copy written for tesseract
        return run(args, **kwargs)

    monkeypatch.setattr(dc.shutil, "which", lambda name: "/usr/bin/tesseract")
    monkeypatch.setattr(dc.subprocess, "run", fake_run)
    assert REAL_OCR(NOISE) == expected
    assert seen and not seen[0].parent.exists()  # temp copy removed after success and failure


def test_ocr_without_tesseract(monkeypatch):
    monkeypatch.setattr(dc.shutil, "which", lambda name: None)
    assert REAL_OCR(NOISE) is None


@pytest.mark.parametrize("text, kind, severity", [
    ("SSN 123-45-6789", "SSN", "FAIL"),
    ("mail jdoe@example.org", "email", "FAIL"),
    ("call (631) 555-1234", "phone", "FAIL"),
    ("case S20-12345", "accession number", "FAIL"),
    ("scanned 2020-01-02", "date", "WARN"),
])
def test_scan_text_patterns(text, kind, severity):
    assert dc.scan_text("item", text) == [dc.Finding(severity, "item", f"looks like {kind}", text)]


def test_scan_text_benign():
    assert dc.scan_text("item", "H&E stain, 20x, MPP 0.25, 40000x30000 px") == []


def write_tiff(path, description=None, tags=()):
    extratags = [(code, "s", 0, value, True) for code, value in tags]
    tifffile.imwrite(path, np.zeros((8, 8), "uint8"), description=description,
                     extratags=extratags, metadata=None, software=None)
    return path


@pytest.mark.parametrize("code, name, severity", [
    (269, "DocumentName", "FAIL"),
    (285, "PageName", "FAIL"),
    (315, "Artist", "FAIL"),
    (306, "DateTime", "WARN"),
    (316, "HostComputer", "WARN"),
])
def test_tiff_identifying_tags(tmp_path, code, name, severity):
    f = write_tiff(tmp_path / "a.tif", tags=[(code, "Doe^John")])
    assert dc.check_tiff(f, None) == [dc.Finding(severity, f"TIFF tag {name}", value="Doe^John", pages=(0,))]


def test_tiff_generic_description(tmp_path):
    f = write_tiff(tmp_path / "a.tif", "slide for jdoe@example.org, SSN 123-45-6789")
    assert found(dc.check_tiff(f, None), "FAIL") == {"ImageDescription"}
    benign = write_tiff(tmp_path / "b.tif", "H&E 20x", tags=[(285, "ANONYMOUS")])
    assert dc.check_tiff(benign, None) == []


def test_tiff_allowlist_must_match_whole_value(tmp_path):
    allow = re.compile(r"SUBJ\d+")
    exact = write_tiff(tmp_path / "a.tif", tags=[(315, "SUBJ001")])
    assert dc.check_tiff(exact, allow) == []
    partial = write_tiff(tmp_path / "b.tif", tags=[(315, "SUBJ001 Doe^John")])
    assert found(dc.check_tiff(partial, allow), "FAIL") == {"TIFF tag Artist"}


def test_svs_blank_label(tmp_path):
    out = dc.check_tiff(write_svs(tmp_path / "a.svs", np.zeros((32, 32, 3), "uint8")), None)
    assert "label image" not in found(out, "FAIL")


def test_main_exit_codes(tmp_path, capsys):
    write_dicom(tmp_path / "bad.dcm", PatientName="Doe^John")
    (tmp_path / "notes.txt").write_text("hi")
    assert dc.main([str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "SKIP" in out and "<8 chars hidden>" in out and "Doe" not in out  # hidden by default
    dc.main([str(tmp_path), "--show-values"])
    assert "'Doe^John'" in capsys.readouterr().out
    assert dc.main([str(tmp_path / "notes.txt")]) == 2


def test_is_blank():
    white = np.full((1000, 1000), 255, "uint8")
    assert dc.is_blank(white)
    assert dc.is_blank(white - 2)  # compression noise
    white[10, :50] = 0  # 50 black pixels: std is 0.06, still content
    assert not dc.is_blank(white)
    faint = np.zeros((100, 100), "float32")
    faint[5, 5] = 0.5  # normalized float image with content
    assert not dc.is_blank(faint)
    assert dc.is_blank(np.zeros((100, 100), "float32"))


def test_svs_pyramid_level_is_not_a_label(tmp_path):
    f = tmp_path / "a.svs"
    tissue = np.random.default_rng(0).integers(0, 255, (64, 64, 3), "uint8")
    desc = "Aperio Image Library v12\r\n64x64|MPP = 0.25"
    tifffile.imwrite(f, tissue, description=desc, metadata=None, tile=(32, 32))
    # reduced-resolution pyramid level: tiled, subfiletype 1, no label marker
    tifffile.imwrite(f, tissue[::2, ::2], description=desc, metadata=None, tile=(16, 16),
                     subfiletype=1, append=True)
    assert dc.check_tiff(f, None) == []
    # stripped, subfiletype 1, no name: still treated as a label
    tifffile.imwrite(f, tissue, description="Aperio Image Library v12", metadata=None,
                     subfiletype=1, append=True)
    assert "label image" in found(dc.check_tiff(f, None), "FAIL")


def test_dicom_without_preamble_or_extension(tmp_path, capsys):
    f = write_dicom(tmp_path / "IM0001", PatientName="Doe^John", StudyDate="20200102")
    assert dc.checker_for(f) is dc.check_dicom
    assert dc.main([str(f)]) == 1
    assert "FAIL" in capsys.readouterr().out
    junk = tmp_path / "junk"
    junk.write_bytes(b"\x08\x00" + bytes(range(7, 250)))  # DICOM-like start, garbage after
    text = tmp_path / "notes"
    text.write_text("patient notes, not DICOM")
    assert dc.checker_for(junk) is None
    assert dc.checker_for(text) is None


def test_dicom_multivalued(tmp_path):
    clean = write_dicom(tmp_path / "a.dcm", PatientIdentityRemoved="YES",
                        OtherPatientNames=["ANONYMOUS", "ANONYMOUS"], OtherPatientIDs=["SUBJ1", "SUBJ2"])
    assert dc.check_dicom(clean, re.compile(r"SUBJ\d+")) == []
    mixed = write_dicom(tmp_path / "b.dcm", PatientIdentityRemoved="YES",
                        OtherPatientNames=["ANONYMOUS", "Doe^John"])
    assert dc.check_dicom(mixed, None) == [dc.Finding("FAIL", "OtherPatientNames", value="Doe^John")]


def test_damaged_bare_dicom_fails_the_scan(tmp_path, capsys):
    write_dicom(tmp_path / "clean.dcm", PatientName="ANONYMOUS", PatientIdentityRemoved="YES")
    good = write_dicom(tmp_path / "IM0002", SpecificCharacterSet="ISO_IR 100").read_bytes()
    # valid first element, then an unknown standard tag: damaged, not "unsupported"
    (tmp_path / "IM0002").write_bytes(good + b"\x08\x00\x07\x08\x04\x00\x00\x00abcd")
    assert dc.main([str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "FAIL" in out and "could not read" in out and "SKIP" not in out


def test_parser_error_text_is_redacted(tmp_path, capsys, monkeypatch):
    f = write_dicom(tmp_path / "a.dcm", PatientName="ANONYMOUS")

    def boom(path, allow):
        raise ValueError("bad value 'Roe^Jane MRN 9876543'")

    monkeypatch.setattr(dc, "check_dicom", boom)
    assert dc.main([str(f)]) == 1
    out, err = capsys.readouterr()
    assert "could not read (ValueError)" in out
    assert "Roe" not in out + err and "9876543" not in out + err
    dc.main([str(f), "--show-values"])
    assert "Roe^Jane" in capsys.readouterr().out


def test_tiff_findings_keep_identity_and_pages(tmp_path, capsys):
    f = tmp_path / "a.svs"
    blank = np.zeros((16, 16, 3), "uint8")
    # pages 0 and 1 repeat one value, page 2 holds a different value of the same length
    for append, name in enumerate(["Doe_John", "Doe_John", "Roe_Jane"]):
        tifffile.imwrite(f, blank, description=f"Aperio Image Library v12\r\n16x16|Filename = {name}",
                         metadata=None, append=bool(append))
    assert dc.check_tiff(f, None) == [
        dc.Finding("FAIL", "ImageDescription Filename", value="Doe_John", pages=(0, 1)),
        dc.Finding("FAIL", "ImageDescription Filename", value="Roe_Jane", pages=(2,)),
    ]
    assert dc.main([str(f)]) == 1
    hidden = capsys.readouterr().out
    assert "[pages 0, 1]" in hidden and "[page 2]" in hidden and "Doe" not in hidden
    dc.main([str(f), "--show-values"])
    shown = capsys.readouterr().out
    assert hidden.splitlines()[-1] == shown.splitlines()[-1] == "1 scanned, 2 FAIL, 0 WARN, 0 skipped"


def test_parallel_report_matches_serial(tmp_path, capsys):
    write_dicom(tmp_path / "a.dcm", PatientName="Doe^John")
    write_dicom(tmp_path / "b.dcm", PatientName="ANONYMOUS", PatientIdentityRemoved="YES")
    (tmp_path / "notes.txt").write_text("hi")
    assert dc.main([str(tmp_path), "--jobs", "1"]) == 1
    serial = capsys.readouterr().out
    assert dc.main([str(tmp_path), "--jobs", "2"]) == 1
    assert capsys.readouterr().out == serial


def killed_worker(allow, path):
    os._exit(1)


def test_killed_worker_reports_every_file(tmp_path, capsys, monkeypatch):
    for name in ("a.dcm", "b.dcm", "c.dcm", "d.dcm", "e.dcm"):
        (tmp_path / name).touch()
    monkeypatch.setattr(dc, "scan_file", killed_worker)
    assert dc.main([str(tmp_path), "--jobs", "2"]) == 1
    out, err = capsys.readouterr()
    for path in sorted(tmp_path.iterdir()):
        assert f"FAIL {path}: file: scan incomplete (BrokenProcessPool)" in out
    assert "5 scanned, 5 FAIL, 0 WARN, 0 skipped" in out
    assert "Traceback" not in out + err


def test_default_multifile_scan_preserves_patches(tmp_path, capsys, monkeypatch):
    for name in ("a.dcm", "b.dcm"):
        write_dicom(tmp_path / name, PatientIdentityRemoved="YES")
    monkeypatch.setattr(dc, "check_dicom", lambda path, allow: [dc.Finding("FAIL", "patched")])
    assert dc.main([str(tmp_path)]) == 1
    assert capsys.readouterr().out.count(": patched") == 2


@pytest.mark.parametrize("jobs", ["0", "-1"])
def test_invalid_jobs(tmp_path, capsys, jobs):
    with pytest.raises(SystemExit) as exc:
        dc.main([str(tmp_path), "--jobs", jobs])
    assert exc.value.code == 2
    assert "--jobs must be at least 1" in capsys.readouterr().err
