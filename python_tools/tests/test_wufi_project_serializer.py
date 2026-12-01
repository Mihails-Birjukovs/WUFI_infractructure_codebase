"""Public-safe tests; no WUFI license, native project or experimental data."""
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
import zipfile
import warnings
import xml.etree.ElementTree as ET
from python_tools import wufi_project_serializer as S

XML=b'<WUFI><Cases><Case><Component><Layers><Layer Index="1"><Scalars><Scalar name="Thickness" value="0.025"/></Scalars><Material><Thickness>0.025</Thickness></Material><!--keep--></Layer></Layers></Component></Case></Cases></WUFI>'
PATH="/WUFI/Cases[0]/Case[0]/Component[0]/Layers[0]/Layer[0]"
DIFF=((PATH+"/Scalars[0]/Scalar[0]","@value","0.025","0.026"),(PATH+"/Material[1]/Thickness[0]","text","0.025","0.026"))
def edits(raw,old=b"0.025",new=b"0.026"):
    return tuple(S.ByteEdit(i,old,new) for i in range(len(raw)) if raw.startswith(old,i))
def make(p,raw=XML,checksum=None,duplicate=False):
    with zipfile.ZipFile(p,"x") as z:
        z.writestr("wufi1d.xml",raw)
        z.writestr("~Checksum",S.canonical_checksum(raw) if checksum is None else checksum)
        z.writestr("unchanged.dat",b"fixture")
        z.comment=b"archive comment"
        if duplicate:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore",UserWarning)
                z.writestr("unchanged.dat",b"duplicate")
    return S.sha256(p)
class SerializerTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.d=Path(self.temp.name)
    def test_crc_and_name(self):
        self.assertEqual(S.crc32_mpeg2(b"123456789"),0x0376E6E7)
        self.assertEqual(S.canonical_checksum(b"123456789"),b"wufi1d.xml=376E6E7\n")
        self.assertEqual(S.crc32_mpeg2(b""),0xffffffff)
        for n in ("a/b.xml","a"+chr(92)+"b.xml","x=1","x\n",""):
            with self.assertRaises(S.ProjectValidationError):S.canonical_checksum(b"x",n)
    def test_geometry_boundary(self):
        for v in ("0.001","1e-3","0,001","0.00100000001"):
            S.thickness(v)
        for v in ("0.00099999999999","-1","0","NaN","Inf","",None):
            with self.assertRaises(S.ProjectValidationError):S.thickness(v)
        for raw in (XML.replace(b'value="0.025"',b'value="0.026"'),XML.replace(b"0.025",b"0.0009"),XML.replace(b"<Thickness>0.025</Thickness>",b"")):
            with self.assertRaises(S.ProjectValidationError):S.parse_model(raw)
        dup=XML.replace(b"<Thickness>0.025</Thickness>",b"<Thickness>0.025</Thickness><Thickness>0.025</Thickness>")
        with self.assertRaises(S.ProjectValidationError):S.parse_model(dup)
    def test_byte_plan_rejections(self):
        for plan in ((S.ByteEdit(0,b"not XML",b"x"),),(S.ByteEdit(-1,b"x",b"y"),),(S.ByteEdit(0,b"",b"x"),),(S.ByteEdit(0,b"<",b"<"),S.ByteEdit(0,b"<",b"<"))):
            with self.assertRaises(S.ProjectValidationError):S.apply_byte_edits(XML,plan)
    def test_roundtrip(self):
        src=self.d/"source.w6p";dst=self.d/"edit.w6p";back=self.d/"back.w6p";h=make(src)
        e=edits(XML);new=S.apply_byte_edits(XML,e)
        j=S.publish_candidate(src,dst,h,e,DIFF)
        self.assertEqual(j["byte_edits"],2)
        with zipfile.ZipFile(dst) as z:
            self.assertEqual(z.read("wufi1d.xml"),new)
            self.assertEqual(z.read("unchanged.dat"),b"fixture")
            self.assertEqual(z.comment,b"archive comment")
        S.publish_candidate(dst,back,j["candidate_sha"],edits(new,b"0.026",b"0.025"),tuple((a,b,d,c) for a,b,c,d in DIFF))
        with zipfile.ZipFile(back) as z:self.assertEqual(z.read("wufi1d.xml"),XML)
        self.assertEqual(S.sha256(src),h)
    def test_unexpected_semantics(self):
        src=self.d/"source.w6p";dst=self.d/"edit.w6p";h=make(src)
        with self.assertRaises(S.ProjectValidationError):S.publish_candidate(src,dst,h,edits(XML),())
        comment=(S.ByteEdit(XML.index(b"keep"),b"keep",b"changed"),)
        with self.assertRaises(S.ProjectValidationError):S.publish_candidate(src,dst,h,comment,())
        self.assertFalse(dst.exists())
    def test_source_hash_collision_and_link_failure(self):
        src=self.d/"source.w6p";dst=self.d/"edit.w6p";h=make(src)
        with self.assertRaises(S.ProjectValidationError):S.publish_candidate(src,dst,"0"*64,(),())
        with patch.object(S.os,"link",side_effect=OSError("unsupported")):
            with self.assertRaises(OSError):S.publish_candidate(src,dst,h,(),())
        self.assertFalse(dst.exists());self.assertEqual(list(self.d.glob(".wufi-stage-*")),[])
        dst.write_bytes(b"keep")
        with self.assertRaises(S.ProjectValidationError):S.publish_candidate(src,dst,h,(),())
        self.assertEqual(dst.read_bytes(),b"keep")
    def test_invalid_archive(self):
        src=self.d/"duplicate.w6p";dst=self.d/"edit.w6p";h=make(src,duplicate=True)
        with self.assertRaises(S.ProjectValidationError):S.publish_candidate(src,dst,h,(),())
        raw=next(XML+b"<!--"+str(i).encode()+b"-->" for i in range(4096) if S.crc32_mpeg2(XML+b"<!--"+str(i).encode()+b"-->")<0x10000000)
        src=self.d/"padded.w6p";h=make(src,raw,f"wufi1d.xml={S.crc32_mpeg2(raw):08X}\n".encode())
        with self.assertRaises(S.ProjectValidationError):S.publish_candidate(src,dst,h,(),())
        self.assertFalse(dst.exists())
    def test_input_snapshot(self):
        a=self.d/"outside.wac";b=self.d/"initial.asc";a.write_bytes(b"weather");b.write_bytes(b"initial")
        manifest={str(a):S.sha256(a),str(b):S.sha256(b)}
        q=S.snapshot_inputs(manifest,self.d/"snapshot")
        S.verify_input_manifest(q);S.verify_input_manifest(manifest)
        with self.assertRaises(FileExistsError):S.snapshot_inputs(manifest,self.d/"snapshot")
        a.write_bytes(b"changed")
        with self.assertRaises(S.ProjectValidationError):S.snapshot_inputs(manifest,self.d/"invalid")
        self.assertFalse((self.d/"invalid").exists())
    def test_input_collision(self):
        a=self.d/"a";b=self.d/"b";a.mkdir();b.mkdir();p=a/"same.asc";q=b/"same.asc";p.write_bytes(b"1");q.write_bytes(b"2")
        with self.assertRaises(S.ProjectValidationError):S.snapshot_inputs({str(p):S.sha256(p),str(q):S.sha256(q)},self.d/"snapshot")
        self.assertFalse((self.d/"snapshot").exists())
if __name__=="__main__":
    unittest.main()
