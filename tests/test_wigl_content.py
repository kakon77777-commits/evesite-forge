"""WIGL-07 restricted multi-format publication evidence."""
import copy
import hashlib
import json
import unittest
from pathlib import Path
from core.infrastructure_governance import content

ROOT=Path(__file__).resolve().parents[1]
REG=json.loads((ROOT/"examples/registry/synthetic-registry.json").read_text())
CASE=json.loads((ROOT/"examples/infrastructure-governance/synthetic-content.json").read_text())


def audit(case=None):
    return content.evaluate(registry=REG,**copy.deepcopy(CASE if case is None else case))


def row(r,id="article-a"):
    return next(x for x in r["documents"] if x["content_id"]==id)


def rep(r,fmt="markdown"):
    return row(r)["formats"][fmt]


def sha(v):
    return hashlib.sha256(v.encode("utf-8")).hexdigest()


class ContentTests(unittest.TestCase):
    def test_fixture(self):
        r=audit()
        self.assertEqual(row(r)["decision"],"candidate-only")
        self.assertEqual(row(r,"article-b")["formats"]["markdown"]["state"],"projection-mismatch")
        self.assertEqual(row(r,"article-c")["formats"]["json"]["state"],"stale")
        self.assertEqual(r["production"],"HOLD")
        self.assertFalse(r["external_execution_authorized"])

    def test_canonical_bytes_and_literal_content(self):
        doc=CASE["documents"][0]["source"]
        rendered=content.project(doc)
        for kind in ("html","markdown","json"):
            self.assertEqual(rendered[kind],CASE["documents"][0]["representations"][kind]["body"])
        self.assertIn("&lt;script&gt;",rendered["html"])
        self.assertNotIn("<script>",rendered["html"])
        self.assertIn(r"\<script\>",rendered["markdown"])
        self.assertEqual(json.loads(rendered["json"])["document"],doc)

    def test_code_preserves_whitespace_and_dynamic_fence(self):
        doc=copy.deepcopy(CASE["documents"][0]["source"])
        doc["blocks"].append({"kind":"code","language":"text","text":"  a\n```\n\tb\n"})
        p=content.project(doc)
        self.assertIn("````text\n  a\n```\n\tb\n````",p["markdown"])
        self.assertIn("<code class=\"language-text\">  a\n```\n\tb\n</code>",p["html"])

    def test_receipt_digest_mismatch(self):
        case=copy.deepcopy(CASE)
        case["documents"][0]["representations"]["markdown"]["body"]+="changed"
        self.assertEqual(rep(audit(case))["state"],"integrity-mismatch")

    def test_honest_hash_but_wrong_projection(self):
        case=copy.deepcopy(CASE)
        receipt=case["documents"][0]["representations"]["markdown"]
        receipt["body"]+="changed"
        receipt["sha256"]=sha(receipt["body"])
        self.assertEqual(rep(audit(case))["state"],"projection-mismatch")

    def test_revision_and_source_digest_mismatch(self):
        for field,value in (("revision_ref","other"),("source_sha256","f"*64)):
            case=copy.deepcopy(CASE)
            case["documents"][0]["representations"]["markdown"][field]=value
            self.assertEqual(rep(audit(case))["state"],"provenance-mismatch")

    def test_media_type_mismatch(self):
        case=copy.deepcopy(CASE)
        case["documents"][0]["representations"]["markdown"]["media_type"]="text/html"
        self.assertEqual(rep(audit(case))["state"],"media-type-mismatch")

    def test_missing_and_incomplete_and_unknown_visibility(self):
        for update in (None,{"complete":False},{"visibility":"unknown"},{"body":None,"sha256":None}):
            case=copy.deepcopy(CASE)
            if update is None:case["documents"][0]["representations"]["markdown"]=None
            else:case["documents"][0]["representations"]["markdown"].update(update)
            self.assertEqual(row(audit(case))["decision"],"insufficient-evidence")

    def test_predates_source(self):
        case=copy.deepcopy(CASE)
        case["documents"][0]["representations"]["markdown"]["captured_at"]="2026-12-18T00:00:00Z"
        self.assertEqual(rep(audit(case))["state"],"predates-source")

    def test_private_source_and_public_capture_conflict(self):
        case=copy.deepcopy(CASE)
        case["documents"][0]["source"]["visibility"]="private"
        r=row(audit(case))
        self.assertEqual(r["decision"],"blocked")
        self.assertTrue(r["privacy_conflict"])

    def test_private_registry_blocks(self):
        registry=copy.deepcopy(REG)
        registry["sites"][0]["manifest"]["classification"]["audience"]="private"
        r=content.evaluate(registry=registry,**CASE)
        self.assertEqual(row(r)["decision"],"blocked")
        self.assertTrue(row(r)["privacy_conflict"])

    def test_no_raw_body_in_report(self):
        r=json.dumps(audit(),ensure_ascii=False)
        self.assertNotIn("Synthetic example <script>",r)
        self.assertNotIn("article body",r)

    def test_duplicate_document_or_receipt(self):
        case=copy.deepcopy(CASE)
        case["documents"].append(copy.deepcopy(case["documents"][0]))
        with self.assertRaises(ValueError):audit(case)
        case=copy.deepcopy(CASE)
        case["documents"][1]["representations"]["html"]["receipt_ref"]=case["documents"][0]["representations"]["html"]["receipt_ref"]
        with self.assertRaises(ValueError):audit(case)

    def test_bad_source_text_and_shape(self):
        for text in (" trailing ","has  double","a\nnewline","a\ttext","a\x00b","a\u202eb"):
            doc=copy.deepcopy(CASE["documents"][0]["source"])
            doc["title"]=text
            with self.assertRaises(ValueError):content.project(doc)
        doc=copy.deepcopy(CASE["documents"][0]["source"])
        doc["blocks"].append({"kind":"raw-html","text":"<script>"})
        with self.assertRaises(ValueError):content.project(doc)

    def test_unknown_site_and_future(self):
        for field,value in (("site_id","old-a"),("updated_at","2027-01-01T00:00:00Z")):
            case=copy.deepcopy(CASE)
            case["documents"][0]["source"][field]=value
            with self.assertRaises(ValueError):audit(case)

    def test_utf8_and_no_normalization(self):
        doc=copy.deepcopy(CASE["documents"][0]["source"])
        doc["title"]="繁體中文 $x^2$ café"
        a=content.project(doc)
        doc["title"]="繁體中文 $x^2$ cafe\u0301"
        b=content.project(doc)
        self.assertNotEqual(a,b)
        self.assertEqual(json.loads(b["json"])["document"]["title"],doc["title"])

    def test_order_and_deterministic_digest(self):
        case=copy.deepcopy(CASE)
        case["documents"].reverse()
        self.assertEqual(audit(case),audit())
        case["documents"][-1]["source"]["blocks"].reverse()
        self.assertNotEqual(audit(case)["report_sha256"],audit()["report_sha256"])

    def test_public_source_private_capture_not_ready(self):
        case=copy.deepcopy(CASE)
        case["documents"][0]["representations"]["html"]["visibility"]="private"
        self.assertEqual(row(audit(case))["decision"],"insufficient-evidence")

    def test_formatting_equivalence_not_assumed(self):
        case=copy.deepcopy(CASE)
        receipt=case["documents"][0]["representations"]["json"]
        receipt["body"]=json.dumps(json.loads(receipt["body"]),indent=2)+"\n"
        receipt["sha256"]=sha(receipt["body"])
        self.assertEqual(rep(audit(case),"json")["state"],"projection-mismatch")

    def test_source_digest_changes_on_metadata_only(self):
        doc=copy.deepcopy(CASE["documents"][0]["source"])
        a=content.project(doc)
        doc["revision_ref"]="new-revision"
        b=content.project(doc)
        self.assertNotEqual(a,b)
        self.assertNotEqual(json.loads(a["json"])["source_sha256"],json.loads(b["json"])["source_sha256"])

    def test_invalid_utf8_surrogate_and_code_eol(self):
        for kind,text in (("paragraph","bad\ud800"),("code","x\r\n"),("code","missing final LF")):
            doc=copy.deepcopy(CASE["documents"][0]["source"])
            b={"kind":kind,"text":text}
            if kind=="code":b["language"]="text"
            doc["blocks"].append(b)
            with self.assertRaises(ValueError):content.project(doc)

    def test_html_plain_text_parse(self):
        from html.parser import HTMLParser
        class Reader(HTMLParser):
            def __init__(self):
                super().__init__(convert_charrefs=True)
                self.tags=[]
                self.text=[]
            def handle_starttag(self, tag, attrs):
                self.tags.append(tag)
            def handle_data(self, data):
                self.text.append(data)
        doc=CASE["documents"][0]["source"]
        r=Reader()
        r.feed(content.project(doc)["html"])
        self.assertNotIn("script",r.tags)
        self.assertIn(doc["title"],r.text)
        self.assertIn(doc["blocks"][0]["text"],r.text)
        self.assertIn(doc["blocks"][2]["text"],r.text)

    def test_future_capture_and_bad_receipt_hash(self):
        for patch in ({"captured_at":"2027-01-01T00:00:00Z"},{"sha256":"not-hex"},{"complete":1},
                      {"body":None},{"extra":"x"}):
            case=copy.deepcopy(CASE)
            case["documents"][0]["representations"]["html"].update(patch)
            with self.assertRaises(ValueError):audit(case)
