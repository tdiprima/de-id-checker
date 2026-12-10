import re

import numpy as np
import tifffile
from pydicom.dataset import Dataset

import deid_check as dc


def write_dicom(path, **attrs):
    ds = Dataset()
    for key, value in attrs.items():
        setattr(ds, key, value)
    ds.save_as(path, implicit_vr=True, little_endian=True)
    return path


def write_svs(path, label):
    desc = "Aperio Image Library v12\r\n16x16|Filename = Doe_John_S20-12345|Date = 01/02/20|MPP = 0.25"
    tifffile.imwrite(path, np.zeros((16, 16, 3), "uint8"), description=desc, metadata=None)
    tifffile.imwrite(path, label, description="Aperio Image Library v12\r\nlabel 32x32",
                     metadata=None, append=True)
    return path


def found(findings, sev):
    return {item for s, item, _ in findings if s == sev}


def test_dirty_dicom(tmp_path):
    f = write_dicom(tmp_path / "a.dcm", PatientName="Doe^John", PatientID="MRN123",
                    StudyDate="20200102", PatientAge="092Y", StudyDescription="call 631-555-1234")
    out = dc.check_dicom(f, None, False)
    assert {"PatientName", "PatientID", "PatientAge", "StudyDescription"} <= found(out, "FAIL")
    assert {"StudyDate", "PatientIdentityRemoved"} <= found(out, "WARN")
    assert "Doe" not in str(out)  # values hidden by default


def test_clean_dicom(tmp_path):
    f = write_dicom(tmp_path / "a.dcm", PatientName="ANONYMOUS", PatientID="SUBJ001",
                    PatientIdentityRemoved="YES", Modality="SM")
    assert found(dc.check_dicom(f, None, False), "FAIL") == {"PatientID"}
    assert dc.check_dicom(f, re.compile(r"SUBJ\d+"), False) == []


def test_dicom_label_image(tmp_path):
    f = write_dicom(tmp_path / "a.dcm", ImageType=["ORIGINAL", "PRIMARY", "LABEL", "NONE"])
    assert "ImageType" in found(dc.check_dicom(f, None, False), "FAIL")


def test_svs_with_label(tmp_path):
    noise = np.random.default_rng(0).integers(0, 255, (32, 32, 3), "uint8")
    out = dc.check_tiff(write_svs(tmp_path / "a.svs", noise), None, False)
    assert {"ImageDescription Filename", "label image"} <= found(out, "FAIL")
    assert "ImageDescription Date" in found(out, "WARN")


def test_svs_blank_label(tmp_path):
    out = dc.check_tiff(write_svs(tmp_path / "a.svs", np.zeros((32, 32, 3), "uint8")), None, False)
    assert "label image" not in found(out, "FAIL")


def test_main_exit_codes(tmp_path, capsys):
    write_dicom(tmp_path / "bad.dcm", PatientName="Doe^John")
    (tmp_path / "notes.txt").write_text("hi")
    assert dc.main([str(tmp_path)]) == 1
    assert "SKIP" in capsys.readouterr().out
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
    assert dc.check_tiff(f, None, False) == []
    # stripped, subfiletype 1, no name: still treated as a label
    tifffile.imwrite(f, tissue, description="Aperio Image Library v12", metadata=None,
                     subfiletype=1, append=True)
    assert "label image" in found(dc.check_tiff(f, None, False), "FAIL")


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
    assert dc.check_dicom(clean, re.compile(r"SUBJ\d+"), False) == []
    mixed = write_dicom(tmp_path / "b.dcm", PatientIdentityRemoved="YES",
                        OtherPatientNames=["ANONYMOUS", "Doe^John"])
    assert dc.check_dicom(mixed, None, True) == [("FAIL", "OtherPatientNames", "'Doe^John'")]


def test_damaged_bare_dicom_fails_the_scan(tmp_path, capsys):
    write_dicom(tmp_path / "clean.dcm", PatientName="ANONYMOUS", PatientIdentityRemoved="YES")
    good = write_dicom(tmp_path / "IM0002", SpecificCharacterSet="ISO_IR 100").read_bytes()
    # valid first element, then an unknown standard tag: damaged, not "unsupported"
    (tmp_path / "IM0002").write_bytes(good + b"\x08\x00\x07\x08\x04\x00\x00\x00abcd")
    assert dc.main([str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "FAIL" in out and "could not read" in out and "SKIP" not in out
