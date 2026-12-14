"""K17 deterministic portable source handoff, private intake, no execution.

An outer canonical ZIP contains manifest.json, handoff.json and source.zip.
The manifest's bundle pin hashes the exact inner source ZIP, not itself.
Neither a digest nor an asserted producer is an authenticated release grant.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import zipfile

from core.forge import generator as g, pipeline as p
from core.manifest.contract import load_json, load_json_bytes, portable_path
from core.registry.model import identity

VERSION = "evesite-forge/source-handoff/v1"
INTAKE = "evesite-forge/source-intake/v1"
MAX_ARCHIVE = 3 * 1024 * 1024
MAX_METADATA = 256 * 1024
MAX_SOURCE_ARCHIVE = g.MAX_SOURCE + 128 * 1024
OUTER = {"manifest.json", "handoff.json", "source.zip"}
ZIP_TIME = (1980, 1, 1, 0, 0, 0)


class HandoffError(ValueError):
    pass


def check(ok, reason):
    if not ok:
        raise HandoffError(reason)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def hex_digest(value):
    check(isinstance(value, str) and len(value) == 64 and
          all(c in "0123456789abcdef" for c in value), "invalid SHA-256")
    return value


def canonical_json(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"),
                       allow_nan=False) + "\n").encode("utf-8")


def parse_json(raw):
    check(len(raw) <= MAX_METADATA, "metadata cap exceeded")
    value = load_json_bytes(raw)
    check(canonical_json(value) == raw, "noncanonical metadata")
    return value


def path_set(names):
    """Reject portable file/dir collisions, including different parent casing."""
    names = list(names)
    check(len(names) == len(set(names)), "duplicate archive path")
    seen = {}
    leaves = set(names)
    for name in names:
        check(isinstance(name, str) and portable_path(name), "unsafe archive path")
        parts = name.split("/")
        for i in range(1, len(parts)+1):
            prefix = "/".join(parts[:i])
            folded = prefix.casefold()
            check(folded not in seen or seen[folded] == prefix, "case-insensitive path collision")
            seen[folded] = prefix
            if i < len(parts):
                check(prefix not in leaves, "file/directory collision")
    return set(names)


def canonical_zip(files):
    path_set(files)
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w", compression=zipfile.ZIP_STORED, allowZip64=False) as z:
        for name, raw in sorted(files.items()):
            info = zipfile.ZipInfo(name, date_time=ZIP_TIME)
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o600) << 16
            info.compress_type = zipfile.ZIP_STORED
            z.writestr(info, raw)
    return result.getvalue()


def read_zip(raw, *, max_bytes, max_files, max_member, max_total):
    """Read canonical stored ZIP only; no extraction, decompression or links."""
    check(isinstance(raw, bytes) and 0 < len(raw) <= max_bytes, "archive byte cap exceeded")
    try:
        with zipfile.ZipFile(io.BytesIO(raw), "r") as z:
            entries = z.infolist()
            check(1 <= len(entries) <= max_files, "archive entry cap exceeded")
            path_set([i.filename for i in entries])
            total = 0
            files = {}
            for info in entries:
                check(info.orig_filename == info.filename and not info.is_dir(), "invalid ZIP member name")
                check(info.compress_type == zipfile.ZIP_STORED and info.flag_bits == 0
                      and not info.extra and not info.comment and info.create_system == 3
                      and stat.S_IFMT(info.external_attr >> 16) == stat.S_IFREG,
                      "noncanonical or unsafe ZIP member")
                check(0 <= info.file_size <= max_member and info.compress_size == info.file_size,
                      "ZIP member size cap or mismatch")
                total += info.file_size
                check(total <= max_total, "ZIP total member cap exceeded")
                with z.open(info) as stream:
                    data = stream.read(info.file_size + 1)
                check(len(data) == info.file_size, "ZIP member length mismatch")
                files[info.filename] = data
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError) as exc:
        raise HandoffError("invalid ZIP") from exc
    # Reject hidden trailing bytes, local/central header ambiguities, comments,
    # noncanonical metadata and other layouts not emitted by this protocol.
    check(canonical_zip(files) == raw, "noncanonical ZIP encoding")
    return files


def validate_source(manifest, engine, files):
    check(isinstance(engine, str) and engine in p.ENGINES, "unknown renderer")
    g.manifest_check(manifest)
    check(set(files) == set(manifest["projection"]["files"]), "source projection mismatch")
    path_set(files)
    check(sum(len(v) for v in files.values()) <= g.MAX_SOURCE, "source byte cap exceeded")
    check(all(len(v) <= g.MAX_FILE for v in files.values()), "source file cap exceeded")
    spec_raw = files["site.json"]
    check(len(spec_raw) <= g.MAX_SPEC, "site spec cap exceeded")
    spec = load_json_bytes(spec_raw)
    if engine == "static":
        docs = g.validate_spec(spec, manifest)
    else:
        _, docs, _ = p.ENGINES[engine].validate_spec(spec, manifest)
    for path in sorted(docs):
        g.decode_document(files[path])


def portable_manifest(original, source_zip):
    # A handoff is a new bundle source, NOT proof of the original Git revision.
    # Preserve logical identity and content contract, strip release authority
    # and external destination, and declare local private source custody.
    value = deepcopy(original)
    value.pop("origin", None)
    value["source"] = {"kind":"bundle", "visibility":"private", "repository":None,
                       "revision":None, "bundle_sha256":sha(source_zip), "root":"source"}
    value["lifecycle"] = "candidate"
    value["deployment"] = {"provider":"none","strategy":"none","target_id":None,"mount_path":None}
    value["release"] = {"request":"none"}
    value["governance"] = {"policy_id":"handoff-local","approval_ref":None,"auto_update_requested":False}
    value["projection"]["files"] = sorted(value["projection"]["files"])
    g.manifest_check(value)
    return value


def metadata(manifest, engine, files, source_zip, producer_ref, input_manifest_sha256):
    body = {"schema_version":VERSION,"site_id":manifest["site_id"],"engine":engine,
            "producer_ref":identity(producer_ref,"producer_ref"),
            "input_manifest_sha256":hex_digest(input_manifest_sha256),
            "manifest_sha256":g.fingerprint(manifest),"source_bundle_sha256":sha(source_zip),
            "source_files":g.inventory(files),"projection_sha256":g.fingerprint(g.inventory(files)),
            "publication_authorized":False,"execution_authorized":False}
    return {**body,"handoff_id":g.fingerprint(body)}


def package(manifest, source_base, engine, *, producer_ref):
    """Validate staged input, package exact consumed bytes without rendering."""
    check(isinstance(engine,str) and engine in p.ENGINES,"unknown renderer")
    identity(producer_ref,"producer_ref")
    original=deepcopy(manifest)
    inputs=p.ENGINES[engine].load_inputs(original,source_base)
    files=dict(inputs[2].raw)
    source_zip=canonical_zip(files)
    portable=portable_manifest(original,source_zip)
    validate_source(portable,engine,files)
    handoff=metadata(portable,engine,files,source_zip,producer_ref,g.fingerprint(original))
    outer=canonical_zip({"manifest.json":canonical_json(portable),"handoff.json":canonical_json(handoff),
                         "source.zip":source_zip})
    inspect(outer)
    return outer


def inspect(raw):
    """Return canonical manifest, handoff and source bytes; no local writes."""
    outer=read_zip(raw,max_bytes=MAX_ARCHIVE,max_files=3,
                   max_member=MAX_SOURCE_ARCHIVE,max_total=MAX_ARCHIVE)
    check(set(outer)==OUTER,"unexpected outer archive members")
    manifest=parse_json(outer["manifest.json"])
    handoff=parse_json(outer["handoff.json"])
    check(isinstance(handoff,dict) and handoff.get("schema_version")==VERSION,"unsupported handoff version")
    source_zip=outer["source.zip"]
    files=read_zip(source_zip,max_bytes=MAX_SOURCE_ARCHIVE,max_files=g.MAX_DOCS+1,
                   max_member=g.MAX_FILE,max_total=g.MAX_SOURCE)
    g.manifest_check(manifest)
    check(manifest==portable_manifest(manifest,source_zip),"unsafe or mismatched bundle manifest")
    engine=handoff.get("engine")
    validate_source(manifest,engine,files)
    expected=metadata(manifest,engine,files,source_zip,handoff.get("producer_ref"),
                      handoff.get("input_manifest_sha256"))
    check(handoff==expected,"handoff metadata mismatch")
    return manifest,handoff,files


def receipt(raw, manifest, handoff):
    return {"schema_version":INTAKE,"archive_sha256":sha(raw),"handoff_id":handoff["handoff_id"],
            "site_id":manifest["site_id"],"engine":handoff["engine"],
            "source_bundle_sha256":handoff["source_bundle_sha256"],
            "manifest_sha256":handoff["manifest_sha256"],"projection_sha256":handoff["projection_sha256"],
            "file_count":len(handoff["source_files"]),
            "bundle_bytes_verified":True,"producer_authenticated":False,
            "original_source_pin_verified":False,"publication_authorized":False,
            "execution_authorized":False,"registry_mutated":False,"deployed":False}


def inspect_receipt(raw):
    manifest,handoff,_=inspect(raw)
    return receipt(raw,manifest,handoff)


def read_file(path, maximum):
    path=Path(path)
    info=path.lstat()
    check(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and not g.is_link(path,info),
          "regular unlinked file required")
    with path.open("rb") as stream:
        raw=stream.read(maximum+1)
    check(len(raw)<=maximum,"file byte cap exceeded")
    return raw


def write_package(path, raw):
    """Exclusive private archive creation, no overwrite."""
    inspect(raw)
    path=Path(path)
    check(portable_path(path.name) and path.name.lower().endswith(".zip"),"portable ZIP filename required")
    parent=p.private_directory(path.parent)
    target=parent/path.name
    fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    try:
        with os.fdopen(fd,"wb") as stream:
            stream.write(raw)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return target


def staged_files(manifest,handoff,files,record):
    return {"manifest.json":canonical_json(manifest),"handoff.json":canonical_json(handoff),
            "intake.json":canonical_json(record),
            **{"source/"+name:raw for name,raw in files.items()}}


def tree_inventory(root):
    """Enumerate bounded exact regular files and directories; no link traversal."""
    files,dirs=set(),set()
    for parent,names,filenames in os.walk(root,followlinks=False):
        base=Path(parent)
        for name in names:
            path=base/name
            info=path.lstat()
            check(stat.S_ISDIR(info.st_mode) and not g.is_link(path,info),"unsafe staged directory")
            rel=path.relative_to(root).as_posix()
            check(portable_path(rel),"unsafe staged directory name")
            dirs.add(rel)
            check(len(dirs)<=g.MAX_DOCS*12+12,"staging directory cap exceeded")
        for name in filenames:
            path=base/name
            info=path.lstat()
            check(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and not g.is_link(path,info),
                  "unsafe staged file")
            rel=path.relative_to(root).as_posix()
            check(portable_path(rel),"unsafe staged file name")
            files.add(rel)
            check(len(files)<=g.MAX_DOCS+4,"staging file count exceeded")
    return files,dirs


def verify_stage(stage, *, expected_archive_sha256, expected_handoff_id):
    """Reconstruct exact archive from staged bytes and compare trusted pins."""
    expected_archive_sha256=hex_digest(expected_archive_sha256)
    expected_handoff_id=hex_digest(expected_handoff_id)
    root=p.private_directory(stage)
    present,dirs=tree_inventory(root)
    manifest=parse_json(read_file(g.confined(root,"manifest.json"),MAX_METADATA))
    handoff=parse_json(read_file(g.confined(root,"handoff.json"),MAX_METADATA))
    g.manifest_check(manifest)
    names=set(manifest["projection"]["files"])
    path_set(names)
    expected_paths={"manifest.json","handoff.json","intake.json",*("source/"+n for n in names)}
    expected_dirs={str(Path(name).parent.as_posix()) for name in expected_paths if "/" in name}
    expected_dirs={ "/".join(path.split("/")[:i]) for path in expected_dirs for i in range(1,len(path.split("/"))+1)}
    check(present==expected_paths and dirs==expected_dirs,"staged file/directory inventory mismatch")
    source_files={name:read_file(g.confined(root,"source/"+name),g.MAX_FILE) for name in sorted(names)}
    check(sum(len(v) for v in source_files.values())<=g.MAX_SOURCE,"source byte cap exceeded")
    raw=canonical_zip({"manifest.json":canonical_json(manifest),"handoff.json":canonical_json(handoff),
                       "source.zip":canonical_zip(source_files)})
    actual=inspect_receipt(raw)
    check(actual["archive_sha256"]==expected_archive_sha256 and actual["handoff_id"]==expected_handoff_id,
          "staged archive or handoff pin mismatch")
    check(parse_json(read_file(g.confined(root,"intake.json"),MAX_METADATA))==actual,"intake receipt mismatch")
    return actual


def accept(raw, destination, *, expected_archive_sha256, expected_handoff_id, accept=False):
    """Explicit trusted local intake, fresh isolated stage only.

    Digest comparison detects alteration relative to a separately trusted pin;
    it does not authenticate sender, verify content rights or authorize builds.
    """
    check(accept is True,"explicit intake confirmation required")
    check(sha(raw)==hex_digest(expected_archive_sha256),"archive pin mismatch")
    manifest,handoff,files=inspect(raw)
    check(handoff["handoff_id"]==hex_digest(expected_handoff_id),"handoff pin mismatch")
    record=receipt(raw,manifest,handoff)
    destination=Path(destination)
    check(portable_path(destination.name),"invalid stage name")
    parent=p.private_directory(destination.parent)
    target=parent/destination.name
    check(not target.exists() and not target.is_symlink(),"staging target already exists")
    stage=Path(tempfile.mkdtemp(prefix=".esf-k17-",dir=parent))
    try:
        for name,data in staged_files(manifest,handoff,files,record).items():
            path=stage/name
            path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,"wb") as stream:
                stream.write(data)
        # Verify staged bytes before promotion. Single trusted local writer;
        # no guarantee against a malicious concurrent filesystem actor.
        verify_stage(stage,expected_archive_sha256=expected_archive_sha256,expected_handoff_id=expected_handoff_id)
        check(not target.exists() and not target.is_symlink(),"staging target appeared")
        stage.rename(target)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return record


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="command",required=True)
    pack=sub.add_parser("pack")
    pack.add_argument("--manifest",type=Path,required=True)
    pack.add_argument("--source-base",type=Path,required=True)
    pack.add_argument("--engine",choices=sorted(p.ENGINES),required=True)
    pack.add_argument("--producer",required=True)
    pack.add_argument("--output",type=Path,required=True)
    sub.add_parser("inspect").add_argument("archive",type=Path)
    intake=sub.add_parser("accept")
    intake.add_argument("archive",type=Path)
    intake.add_argument("--destination",type=Path,required=True)
    intake.add_argument("--accept",action="store_true")
    verify=sub.add_parser("verify-stage")
    verify.add_argument("stage",type=Path)
    for cmd in (intake,verify):
        cmd.add_argument("--expected-archive-sha256",required=True)
        cmd.add_argument("--expected-handoff-id",required=True)
    args=parser.parse_args(argv)
    try:
        if args.command=="pack":
            raw=package(load_json(args.manifest),args.source_base,args.engine,producer_ref=args.producer)
            write_package(args.output,raw)
            result=inspect_receipt(raw)
        elif args.command=="inspect":
            result=inspect_receipt(read_file(args.archive,MAX_ARCHIVE))
        elif args.command=="accept":
            result=accept(read_file(args.archive,MAX_ARCHIVE),args.destination,accept=args.accept,
                          expected_archive_sha256=args.expected_archive_sha256,expected_handoff_id=args.expected_handoff_id)
        else:
            result=verify_stage(args.stage,expected_archive_sha256=args.expected_archive_sha256,
                                expected_handoff_id=args.expected_handoff_id)
        print(json.dumps(result,ensure_ascii=True,sort_keys=True,indent=2))
        return 0
    except (OSError,ValueError,KeyError,TypeError,RecursionError,zipfile.BadZipFile,NotImplementedError) as exc:
        print(f"handoff rejected ({type(exc).__name__})",file=sys.stderr)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
