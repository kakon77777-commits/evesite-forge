"""WIGL-07 deterministic restricted publication profile and offline audit."""
from __future__ import annotations

import hashlib
import html
import json
import re
import string
import unicodedata

from core.registry.model import normalize, identity
from core.infrastructure_governance.baseline import digest
from core.infrastructure_governance.contract import _utc
from core.infrastructure_governance.cost import require, shape, integer

VERSION="evesite-forge/wigl-content-audit/v1"
SOURCE_VERSION="evesite-forge/wigl-content-source/v1"
PROFILE="wigl-literal-publication/v1"
MEDIA={"html":"text/html; charset=utf-8","markdown":"text/markdown; charset=utf-8","json":"application/json"}
MAX_SOURCE=262144
MAX_ARTIFACT=1048576
MAX_BATCH=16777216


def _bytes(text, limit):
    require(isinstance(text,str) and len(text)<=limit,"bounded UTF-8 string required")
    try:
        raw=text.encode("utf-8",errors="strict")
    except UnicodeError as exc:
        raise ValueError("invalid UTF-8 text") from exc
    require(len(raw)<=limit,"UTF-8 byte budget exceeded")
    return raw


def _hash(raw):
    return hashlib.sha256(raw).hexdigest()


def _json(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)+"\n"


def _sha(value):
    require(isinstance(value,str) and re.fullmatch(r"[0-9a-f]{64}",value),"SHA-256 digest required")


def _text(value,code=False):
    raw=_bytes(value,MAX_SOURCE)
    require(bool(raw),"empty text block")
    for ch in value:
        if code and ch in "\n\t":
            continue
        require(not unicodedata.category(ch).startswith("C") and
                (not ch.isspace() or ch==" " or code and ch=="\u00a0"),"unsupported control or whitespace")
    if code:
        require(value.endswith("\n"),"literal code must end with LF")
    else:
        require(value.strip()==value and "  " not in value,"inline text must use single interior spaces")
    return value


def _source(raw):
    shape(raw,("schema_version","site_id","content_id","locale","revision_ref","source_ref",
               "updated_at","visibility","title","blocks"))
    require(raw["schema_version"]==SOURCE_VERSION,"unsupported source schema")
    for k in ("site_id","content_id","revision_ref","source_ref"):
        identity(raw[k],k)
    locale=raw["locale"]
    require(isinstance(locale,str) and re.fullmatch(r"[a-z]{2,3}(?:-[A-Z]{2})?",locale)
            and locale!="und" and not locale.startswith("und-"),"unsupported explicit locale")
    _utc(raw["updated_at"])
    require(raw["visibility"] in ("public","private","unknown"),"invalid source visibility")
    _text(raw["title"])
    require(type(raw["blocks"]) is list and 0<len(raw["blocks"])<=512,"bounded ordered block list required")
    blocks=[]
    size=len(_bytes(raw["title"],MAX_SOURCE))
    for b in raw["blocks"]:
        require(type(b) is dict,"object block required")
        kind=b.get("kind")
        if kind=="code":
            shape(b,("kind","language","text"))
            require(isinstance(b["language"],str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}",b["language"]),
                    "unsupported code language label")
            _text(b["text"],code=True)
        else:
            require(kind in ("heading","paragraph"),"unsupported literal block kind")
            shape(b,("kind","text"))
            _text(b["text"])
        size+=len(_bytes(b["text"],MAX_SOURCE))
        require(size<=MAX_SOURCE,"source text budget exceeded")
        blocks.append(dict(b))
    doc={**raw,"blocks":blocks}
    _bytes(_json(doc),MAX_SOURCE)
    return doc


def _md(text):
    # CommonMark backslash escaping of ASCII punctuation. No inline syntax
    # is interpreted from the canonical literal text fields.
    return "".join("\\"+ch if ch in string.punctuation else ch for ch in text)


def _render(doc):
    canonical=_json(doc)
    digest_value=_hash(_bytes(canonical,MAX_SOURCE))
    h=[f'<!DOCTYPE html>\n<html lang="{doc["locale"]}"><head><meta charset="utf-8">',
       f'<meta name="wigl-source-sha256" content="{digest_value}">',
       f'<title>{html.escape(doc["title"])}</title></head><body><article>',
       f'<h1>{html.escape(doc["title"])}</h1>']
    m=[f'<!-- wigl-source-sha256: {digest_value} -->',f'# {_md(doc["title"])}']
    for b in doc["blocks"]:
        text=b["text"]
        if b["kind"]=="heading":
            h.append(f"<h2>{html.escape(text)}</h2>")
            m.append("## "+_md(text))
        elif b["kind"]=="paragraph":
            h.append(f"<p>{html.escape(text)}</p>")
            m.append(_md(text))
        else:
            longest=max((len(x) for x in re.findall(r"`+",text)),default=0)
            fence="`"*max(3,longest+1)
            h.append(f'<pre><code class="language-{b["language"]}">{html.escape(text)}</code></pre>')
            m.append(fence+b["language"]+"\n"+text+fence)
    h.append("</article></body></html>")
    bodies={"html":"\n".join(h)+"\n","markdown":"\n\n".join(m)+"\n",
            "json":_json({"profile":PROFILE,"source_sha256":digest_value,"document":doc})}
    for body in bodies.values():
        _bytes(body,MAX_ARTIFACT)
    return digest_value,bodies


def project(source):
    """Return canonical local UTF-8 text representations; never publish."""
    return _render(_source(source))[1]


def _receipt(raw,fmt,doc,source_hash,expected,now,max_age,seen):
    result={"state":"missing","receipt_ref":None,"source_ref":None,"captured_at":None,
            "visibility":None,"observed_sha256":None,"expected_sha256":_hash(_bytes(expected,MAX_ARTIFACT))}
    if raw is None:
        return result,0
    shape(raw,("receipt_ref","source_ref","captured_at","complete","visibility","media_type",
               "revision_ref","source_sha256","sha256","body"))
    for k in ("receipt_ref","source_ref"):
        identity(raw[k],k)
    require(raw["receipt_ref"] not in seen,"duplicate representation receipt")
    seen.add(raw["receipt_ref"])
    when=_utc(raw["captured_at"])
    require(when<=now,"future capture")
    require(type(raw["complete"]) is bool,"explicit completion required")
    require(raw["visibility"] in ("public","private","unknown"),"invalid capture visibility")
    require(raw["media_type"] is None or (isinstance(raw["media_type"],str) and 0<len(raw["media_type"])<=128 and raw["media_type"].isascii()),"invalid media type")
    if raw["revision_ref"] is not None:
        identity(raw["revision_ref"],"revision_ref")
    for k in ("source_sha256","sha256"):
        if raw[k] is not None:
            _sha(raw[k])
    body=None if raw["body"] is None else _bytes(raw["body"],MAX_ARTIFACT)
    require(body is not None or raw["sha256"] is None,"hash without capture body")
    actual=None if body is None else _hash(body)
    result.update(receipt_ref=raw["receipt_ref"],source_ref=raw["source_ref"],captured_at=raw["captured_at"],
                  visibility=raw["visibility"],observed_sha256=actual)
    if body is not None and raw["sha256"] is not None and actual!=raw["sha256"]:
        state="integrity-mismatch"
    elif not raw["complete"] or body is None or raw["sha256"] is None:
        state="unknown"
    elif when<_utc(doc["updated_at"]):
        state="predates-source"
    elif (now-when).total_seconds()>max_age:
        state="stale"
    elif raw["media_type"] is None or raw["revision_ref"] is None or raw["source_sha256"] is None:
        state="unknown"
    elif raw["media_type"]!=MEDIA[fmt]:
        state="media-type-mismatch"
    elif raw["revision_ref"]!=doc["revision_ref"] or raw["source_sha256"]!=source_hash:
        state="provenance-mismatch"
    elif body!=_bytes(expected,MAX_ARTIFACT):
        state="projection-mismatch"
    elif raw["visibility"]!="public":
        state="visibility-unverified"
    else:
        state="matched"
    result["state"]=state
    return result,0 if body is None else len(body)


def evaluate(*,registry,as_of,max_age_seconds,documents):
    reg=normalize(registry)
    now=_utc(as_of)
    require(_utc(reg["as_of"])<=now,"registry newer than evaluation")
    integer(max_age_seconds,31_536_000)
    sites={r["manifest"]["site_id"]:r["manifest"]["classification"]["audience"] for r in reg["sites"]}
    require(type(documents) is list and 0<len(documents)<=1000,"bounded document list required")
    seen,receipts,rows=set(),set(),[]
    budget=0
    for raw in documents:
        shape(raw,("source","representations"))
        doc=_source(raw["source"])
        require(doc["site_id"] in sites and _utc(doc["updated_at"])<=now,"source outside registry or time scope")
        key=(doc["site_id"],doc["content_id"],doc["locale"])
        require(key not in seen,"duplicate document identity")
        seen.add(key)
        shape(raw["representations"],MEDIA)
        source_hash,bodies=_render(doc)
        budget+=len(_bytes(_json(doc),MAX_SOURCE))+sum(len(_bytes(x,MAX_ARTIFACT)) for x in bodies.values())
        require(budget<=MAX_BATCH,"audit byte budget exceeded")
        formats={}
        for fmt in MEDIA:
            item,size=_receipt(raw["representations"][fmt],fmt,doc,source_hash,bodies[fmt],now,max_age_seconds,receipts)
            budget+=size
            require(budget<=MAX_BATCH,"audit byte budget exceeded")
            formats[fmt]=item
        public=sites[doc["site_id"]]=="public" and doc["visibility"]=="public"
        privacy_conflict=not public and any(x["visibility"]=="public" for x in formats.values())
        states={x["state"] for x in formats.values()}
        if not public or states & {"integrity-mismatch","media-type-mismatch","provenance-mismatch","projection-mismatch"}:
            decision="blocked"
        elif states=={"matched"}:
            decision="candidate-only"
        else:
            decision="insufficient-evidence"
        rows.append({"site_id":key[0],"content_id":key[1],"locale":key[2],
                     "revision_ref":doc["revision_ref"],"source_ref":doc["source_ref"],
                     "source_sha256":source_hash,"updated_at":doc["updated_at"],"visibility":doc["visibility"],
                     "privacy_conflict":privacy_conflict,"formats":formats,"decision":decision,
                     "external_execution_authorized":False})
    report={"schema_version":VERSION,"profile":PROFILE,"as_of":as_of,"max_age_seconds":max_age_seconds,
            "registry_sha256":digest(reg),"documents":sorted(rows,key=lambda x:(x["site_id"],x["content_id"],x["locale"])),
            "production":"HOLD","external_execution_authorized":False,"semantic_equivalence_general":None}
    return {**report,"report_sha256":digest(report)}
