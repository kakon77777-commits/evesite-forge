from copy import deepcopy
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from core.forge import generator as g, pipeline as p
from core.handoff import bundle as h
from core.manifest.contract import load_json


class SourceHandoff(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.src=self.root/"input"
        shutil.copytree(ROOT/"examples/forge/product",self.src)
        self.manifest=load_json(self.src/"manifest.json")
        self.stage=self.root/"accepted"

    def pack(self):
        return h.package(self.manifest,self.src,"static",producer_ref="synthetic-producer")

    def pins(self,raw):
        r=h.inspect_receipt(raw)
        return {"expected_archive_sha256":r["archive_sha256"],"expected_handoff_id":r["handoff_id"]}

    def accept(self,raw):
        return h.accept(raw,self.stage,accept=True,**self.pins(raw))

    def outer(self,raw):
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            return {name:z.read(name) for name in z.namelist()}

    def rewrite(self,raw,fn):
        files=self.outer(raw)
        fn(files)
        return h.canonical_zip(files)

    def test_deterministic_bundle_and_inner_pin(self):
        raw=self.pack()
        self.assertEqual(raw,self.pack())
        m,metadata,files=h.inspect(raw)
        self.assertEqual(m["source"]["bundle_sha256"],h.sha(self.outer(raw)["source.zip"]))
        self.assertEqual(metadata["projection_sha256"],g.fingerprint(g.inventory(files)))
        self.assertEqual(metadata["input_manifest_sha256"],g.fingerprint(self.manifest))
        self.assertNotEqual(m["source"]["bundle_sha256"],h.sha(raw))

    def test_package_strips_external_destination_and_approval(self):
        self.manifest["deployment"].update(provider="github-pages",strategy="subdomain",target_id="synthetic-pages")
        self.manifest["governance"]["approval_ref"]="old-approval"
        self.manifest["release"]["request"]="preview"
        m,_,_=h.inspect(self.pack())
        self.assertEqual(m["source"]["kind"],"bundle")
        self.assertEqual(m["source"]["visibility"],"private")
        self.assertIsNone(m["source"]["revision"])
        self.assertEqual(m["lifecycle"],"candidate")
        self.assertEqual(m["deployment"]["provider"],"none")
        self.assertIsNone(m["governance"]["approval_ref"])
        self.assertFalse(m["governance"]["auto_update_requested"])
        self.assertEqual(m["release"]["request"],"none")

    def test_unlisted_source_never_packed(self):
        (self.src/"source/private.txt").write_text("PRIVATE-SENTINEL")
        m,_,files=h.inspect(self.pack())
        self.assertEqual(set(files),set(m["projection"]["files"]))
        self.assertNotIn(b"PRIVATE-SENTINEL",self.pack())

    def test_no_render_during_pack_or_inspection(self):
        with patch.object(g,"render_inputs",side_effect=AssertionError("no render")):
            raw=self.pack()
            self.accept(raw)
            self.assertEqual(h.verify_stage(self.stage,**self.pins(raw))["file_count"],2)

    def test_accept_verify_and_existing_pipeline(self):
        raw=self.pack()
        result=self.accept(raw)
        self.assertEqual(result,h.verify_stage(self.stage,**self.pins(raw)))
        for field in ("producer_authenticated","original_source_pin_verified","publication_authorized",
                      "execution_authorized","registry_mutated","deployed"):
            self.assertFalse(result[field])
        self.assertTrue(result["bundle_bytes_verified"])
        directory=self.root/"preview-store"
        directory.mkdir(mode=0o700)
        with p.PreviewStore(directory,create=True) as store:
            built=store.build(load_json(self.stage/"manifest.json"),self.stage,"static",expected_generation=0)
            current=store.current(built["site_id"])
            self.assertEqual(current["receipt"]["projection_sha256"],result["projection_sha256"])
            self.assertFalse(current["receipt"]["deployed"])
            self.assertFalse(current["receipt"]["source_pin_verified"])

    def test_composition_bundle_compatible(self):
        src=ROOT/"examples/composition/research"
        raw=h.package(load_json(src/"manifest.json"),src,"composition",producer_ref="synthetic-producer")
        self.accept(raw)
        files,receipt,_=p.ENGINES["composition"].prepare(load_json(self.stage/"manifest.json"),self.stage)
        self.assertIn("研究".encode(),files["index.html"])
        self.assertEqual(receipt["template"],"research@1")

    def test_accept_requires_explicit_confirmation_and_pins(self):
        raw=self.pack()
        with self.assertRaisesRegex(h.HandoffError,"explicit"):
            h.accept(raw,self.stage,**self.pins(raw))
        with self.assertRaisesRegex(h.HandoffError,"archive pin mismatch"):
            h.accept(raw,self.stage,accept=True,expected_archive_sha256="f"*64,
                     expected_handoff_id=self.pins(raw)["expected_handoff_id"])
        with self.assertRaisesRegex(h.HandoffError,"handoff pin mismatch"):
            h.accept(raw,self.stage,accept=True,expected_archive_sha256=h.sha(raw),expected_handoff_id="f"*64)
        self.assertFalse(self.stage.exists())

    def test_accept_no_overwrite(self):
        raw=self.pack()
        self.accept(raw)
        original=(self.stage/"intake.json").read_bytes()
        with self.assertRaisesRegex(h.HandoffError,"already exists"):
            self.accept(raw)
        self.assertEqual((self.stage/"intake.json").read_bytes(),original)

    def test_package_output_exclusive_and_private(self):
        raw=self.pack()
        path=self.root/"handoff.zip"
        self.assertEqual(h.write_package(path,raw),path)
        self.assertEqual(h.read_file(path,h.MAX_ARCHIVE),raw)
        if os.name=="posix":
            self.assertEqual(stat.S_IMODE(path.stat().st_mode),0o600)
        with self.assertRaises(FileExistsError):
            h.write_package(path,raw)

    def test_archive_extra_member_rejected(self):
        raw=self.rewrite(self.pack(),lambda f:f.update({"extra.txt":b"extra"}))
        with self.assertRaises(ValueError):
            h.inspect(raw)

    def test_outer_metadata_tamper_rejected(self):
        def change(f):
            value=json.loads(f["handoff.json"])
            value["producer_ref"]="other-producer"
            f["handoff.json"]=h.canonical_json(value)
        with self.assertRaisesRegex(h.HandoffError,"metadata mismatch"):
            h.inspect(self.rewrite(self.pack(),change))

    def test_manifest_authority_injection_rejected(self):
        def change(f):
            m=json.loads(f["manifest.json"])
            m["deployment"].update(provider="github-pages",strategy="subdomain",target_id="synthetic-pages")
            m["release"]["request"]="preview"
            f["manifest.json"]=h.canonical_json(m)
        with self.assertRaisesRegex(h.HandoffError,"unsafe or mismatched"):
            h.inspect(self.rewrite(self.pack(),change))

    def test_source_zip_digest_tamper_rejected(self):
        def change(f):
            inner=self.outer(f["source.zip"])
            inner["docs/guide.md"]=b"modified"
            f["source.zip"]=h.canonical_zip(inner)
        with self.assertRaisesRegex(h.HandoffError,"unsafe or mismatched"):
            h.inspect(self.rewrite(self.pack(),change))

    def test_staged_source_tamper_detected(self):
        raw=self.pack()
        self.accept(raw)
        (self.stage/"source/docs/guide.md").write_text("modified")
        with self.assertRaises(ValueError):
            h.verify_stage(self.stage,**self.pins(raw))

    def test_staged_extra_file_and_directory_rejected(self):
        raw=self.pack()
        self.accept(raw)
        extra=self.stage/"source"/"extra.txt"
        extra.write_text("not allowed")
        with self.assertRaisesRegex(h.HandoffError,"inventory mismatch"):
            h.verify_stage(self.stage,**self.pins(raw))
        extra.unlink()
        (self.stage/"source"/"empty").mkdir()
        with self.assertRaisesRegex(h.HandoffError,"inventory mismatch"):
            h.verify_stage(self.stage,**self.pins(raw))

    def test_stage_missing_file_rejected(self):
        raw=self.pack()
        self.accept(raw)
        (self.stage/"source/docs/guide.md").unlink()
        with self.assertRaisesRegex(h.HandoffError,"inventory mismatch"):
            h.verify_stage(self.stage,**self.pins(raw))

    def test_intake_receipt_tamper_rejected(self):
        raw=self.pack()
        self.accept(raw)
        file=self.stage/"intake.json"
        value=json.loads(file.read_bytes())
        value["publication_authorized"]=True
        file.write_bytes(h.canonical_json(value))
        with self.assertRaisesRegex(h.HandoffError,"intake receipt mismatch"):
            h.verify_stage(self.stage,**self.pins(raw))

    def test_path_collisions_and_traversal_rejected(self):
        for names in (["../outside"],["/absolute"],["C:/drive"],["docs\\file"],["docs/CON.txt"],
                      ["docs/a","DOCS/b"],["file","file/child"],["A","a"]):
            with self.subTest(names=names),self.assertRaises(h.HandoffError):
                h.path_set(names)

    def test_untrusted_zip_encodings_and_links_rejected(self):
        for kind in ("deflate","link","traversal","directory"):
            with self.subTest(kind=kind):
                buf=io.BytesIO()
                with zipfile.ZipFile(buf,"w") as z:
                    info=zipfile.ZipInfo("../escape" if kind=="traversal" else "folder/" if kind=="directory" else "sample.txt")
                    info.create_system=3
                    info.external_attr=((stat.S_IFLNK if kind=="link" else stat.S_IFREG)|0o600)<<16
                    info.compress_type=zipfile.ZIP_DEFLATED if kind=="deflate" else zipfile.ZIP_STORED
                    z.writestr(info,b"example")
                with self.assertRaises(ValueError):
                    h.read_zip(buf.getvalue(),max_bytes=1024,max_files=3,max_member=100,max_total=100)

    def test_duplicate_zip_names_rejected(self):
        import warnings
        buf=io.BytesIO()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore",UserWarning)
            with zipfile.ZipFile(buf,"w") as z:
                z.writestr("same.txt",b"one")
                z.writestr("same.txt",b"two")
        with self.assertRaisesRegex(h.HandoffError,"duplicate"):
            h.read_zip(buf.getvalue(),max_bytes=1024,max_files=3,max_member=100,max_total=100)

    def test_trailing_bytes_and_size_caps_rejected(self):
        with self.assertRaisesRegex(h.HandoffError,"noncanonical"):
            h.inspect(self.pack()+b"hidden")
        raw=h.canonical_zip({"a.txt":b"a"*20})
        with self.assertRaisesRegex(h.HandoffError,"size cap"):
            h.read_zip(raw,max_bytes=1024,max_files=3,max_member=10,max_total=100)
        with self.assertRaisesRegex(h.HandoffError,"byte cap"):
            h.read_zip(raw,max_bytes=10,max_files=3,max_member=100,max_total=100)
        with self.assertRaisesRegex(h.HandoffError,"total member"):
            h.read_zip(raw,max_bytes=1024,max_files=3,max_member=100,max_total=10)

    @unittest.skipUnless(os.name=="posix","POSIX link test")
    def test_staged_symlink_and_hardlink_rejected(self):
        raw=self.pack()
        self.accept(raw)
        path=self.stage/"source/docs/guide.md"
        outside=self.root/"outside.md"
        outside.write_bytes(path.read_bytes())
        path.unlink()
        path.symlink_to(outside)
        with self.assertRaisesRegex(h.HandoffError,"unsafe staged file"):
            h.verify_stage(self.stage,**self.pins(raw))
        path.unlink()
        os.link(outside,path)
        with self.assertRaisesRegex(h.HandoffError,"unsafe staged file"):
            h.verify_stage(self.stage,**self.pins(raw))

    def test_stage_checkout_refused(self):
        raw=self.pack()
        with self.assertRaisesRegex(ValueError,"outside checkout"):
            h.accept(raw,ROOT/"forbidden-k17",accept=True,**self.pins(raw))

    def test_failed_promotion_cleans_stage(self):
        raw=self.pack()
        with patch.object(Path,"rename",side_effect=OSError("synthetic failure")):
            with self.assertRaises(OSError):
                self.accept(raw)
        self.assertFalse(self.stage.exists())
        self.assertEqual(list(self.root.glob(".esf-k17-*")),[])

    def test_schema_and_source_validation(self):
        with self.assertRaisesRegex(h.HandoffError,"unknown renderer"):
            h.package(self.manifest,self.src,"shell",producer_ref="synthetic")
        self.manifest["projection"]["files"].append("private.txt")
        with self.assertRaises(ValueError):
            self.pack()

    def test_cli_roundtrip(self):
        path=self.root/"handoff.zip"
        def run(*args):
            proc=subprocess.run([sys.executable,"-m","core.handoff.bundle",*map(str,args)],
                                cwd=ROOT,capture_output=True,text=True,timeout=30)
            self.assertEqual(proc.returncode,0,proc.stderr)
            return json.loads(proc.stdout)
        rec=run("pack","--manifest",self.src/"manifest.json","--source-base",self.src,
                "--engine","static","--producer","synthetic-producer","--output",path)
        self.assertEqual(run("inspect",path),rec)
        flags=("--expected-archive-sha256",rec["archive_sha256"],"--expected-handoff-id",rec["handoff_id"])
        self.assertEqual(run("accept",path,"--destination",self.stage,"--accept",*flags),rec)
        self.assertEqual(run("verify-stage",self.stage,*flags),rec)


if __name__=="__main__":
    unittest.main(verbosity=2)
