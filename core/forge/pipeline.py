"""K07 private incremental preview store; never deploys public content.

K18 renders cache misses outside the SQLite writer transaction.
A single SQLite writer serializes promotion. Logical per-site pointers and
immutable build objects are distinct. Source is locally staged and unverified.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import sys
import tempfile

from core.forge import generator as g, composition as c
from core.manifest.contract import load_json, portable_path
from core.storage.ledger import db_path

ROOT = g.ROOT
VERSION = "evesite-forge/preview-build/v1"
BATCH = "evesite-forge/preview-batch/v1"
APP_ID = 0x45534637
ENGINES = {"static": g, "composition": c}
HASH = re.compile(r"[0-9a-f]{64}")
MAX_JOBS = 100
CODE_FILES = (
    "core/forge/generator.py", "core/forge/composition.py",
    "core/forge/pipeline.py", "core/manifest/contract.py",
    "schemas/site-manifest.v1.schema.json",
)


class PipelineError(ValueError):
    pass


def check(ok, reason):
    if not ok:
        raise PipelineError(reason)


def encode(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def private_directory(path):
    root = g.local_directory(path)
    check(root != ROOT and ROOT not in root.parents, "preview store must be outside checkout")
    check(not any((p / ".git").exists() for p in (root, *root.parents)),
          "preview store must be outside Git working trees")
    if os.name == "posix":
        info = root.stat()
        check(info.st_uid == os.getuid() and info.st_mode & 0o077 == 0, "private directory must be owner-only")
    return root


def code_identity():
    # Bind installed trusted renderer source and schema, not just version labels.
    # Requires a controlled, unchanged code checkout during process lifetime.
    files = {path: (ROOT / path).read_bytes() for path in CODE_FILES}
    return g.fingerprint({"files": g.inventory(files), "python": list(sys.version_info[:3]),
                          "implementation": sys.implementation.name})


def read_artifact(root):
    """Read bounded exact file inventory, rejecting symlinks and extra directories."""
    check(not root.is_symlink() and root.is_dir(), "artifact directory missing or unsafe")
    check(not g.is_link(root, root.lstat()), "artifact reparse point forbidden")
    files, dirs, total = {}, set(), 0
    for parent, names, filenames in os.walk(root, followlinks=False):
        base = Path(parent)
        for name in names:
            p = base / name
            rel = p.relative_to(root).as_posix()
            info = p.lstat()
            check(portable_path(rel) and stat.S_ISDIR(info.st_mode) and not g.is_link(p, info),
                  "unsafe artifact directory")
            dirs.add(rel)
            check(len(dirs) <= g.MAX_PAGES + 1, "artifact directory cap exceeded")
        for name in filenames:
            p = base / name
            rel = p.relative_to(root).as_posix()
            info = p.lstat()
            check(portable_path(rel) and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                  and not g.is_link(p, info), "unsafe artifact file")
            check(rel in ("index.html", "style.css") or
                  re.fullmatch(r"pages/[a-z0-9][a-z0-9-]{0,62}\.html", rel), "unexpected artifact path")
            check(len(files) < g.MAX_PAGES + 1, "artifact file cap exceeded")
            with p.open("rb") as stream:
                raw = stream.read(g.MAX_ARTIFACT - total + 1)
            total += len(raw)
            check(total <= g.MAX_ARTIFACT, "artifact byte cap exceeded")
            files[rel] = raw
    check("index.html" in files and "style.css" in files, "artifact required files missing")
    check(dirs == ({"pages"} if any(p.startswith("pages/") for p in files) else set()),
          "unexpected artifact directories")
    return g.inventory(files)


class PreviewStore:
    def __init__(self, root, *, create=False):
        self.root = private_directory(root)
        self.objects = self.root / "objects"
        if create:
            self.objects.mkdir(mode=0o700, exist_ok=True)
        check(private_directory(self.objects) == self.objects, "unsafe objects directory")
        self.db = sqlite3.connect(db_path(self.root / "previews.sqlite3", create=create),
                                  timeout=10, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA busy_timeout=10000")
            with self.transaction():
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                app = self.db.execute("PRAGMA application_id").fetchone()[0]
                if version == 0 and app == 0:
                    check(create, "preview store not initialized")
                    check(not self.db.execute("SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchall(),
                          "foreign database")
                    self.db.execute("""CREATE TABLE builds(
                        build_id TEXT PRIMARY KEY, site_id TEXT NOT NULL,
                        key_json TEXT NOT NULL, receipt_json TEXT NOT NULL,
                        receipt_sha256 TEXT NOT NULL)""")
                    self.db.execute("""CREATE TABLE heads(
                        site_id TEXT PRIMARY KEY, generation INTEGER NOT NULL,
                        build_id TEXT NOT NULL REFERENCES builds(build_id))""")
                    self.db.execute("""CREATE TABLE history(
                        site_id TEXT NOT NULL, generation INTEGER NOT NULL,
                        build_id TEXT NOT NULL REFERENCES builds(build_id),
                        PRIMARY KEY(site_id,generation))""")
                    self.db.execute(f"PRAGMA application_id={APP_ID}")
                    self.db.execute("PRAGMA user_version=1")
                else:
                    check(version == 1 and app == APP_ID, "unsupported preview database")
        except BaseException:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    @contextmanager
    def transaction(self, *, write=True):
        self.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def head(self, site_id):
        row = self.db.execute("SELECT * FROM heads WHERE site_id=?", (site_id,)).fetchone()
        return dict(row) if row else None

    def object_path(self, build_id):
        check(isinstance(build_id, str) and HASH.fullmatch(build_id), "invalid build ID")
        return self.objects / build_id

    def verified(self, row):
        key, receipt = json.loads(row["key_json"]), json.loads(row["receipt_json"])
        check(g.fingerprint(key) == row["build_id"], "build key mismatch")
        check(g.fingerprint(receipt) == row["receipt_sha256"], "receipt fingerprint mismatch")
        check(key["site_id"] == row["site_id"] == receipt["site_id"], "receipt site mismatch")
        check(key["manifest_sha256"] == receipt["manifest_sha256"] and
              key["projection_sha256"] == receipt["projection_sha256"], "receipt input mismatch")
        check(g.fingerprint(receipt["projection_files"]) == receipt["projection_sha256"],
              "projection inventory mismatch")
        check(receipt["scope"] == "local-preview-only" and all(receipt[k] is False for k in
              ("source_pin_verified", "publication_approved", "deployed")), "unexpected receipt authority")
        check(g.fingerprint(receipt["artifact_files"]) == receipt["artifact_sha256"], "artifact inventory mismatch")
        check(read_artifact(self.object_path(row["build_id"])) == receipt["artifact_files"],
              "cached artifact integrity mismatch")
        return receipt

    def _promote_object(self, build_id, files, source_root):
        target = self.object_path(build_id)
        if target.exists() or target.is_symlink():
            # Prior crash may leave an unindexed object. Adopt only exact bytes.
            check(read_artifact(target) == g.inventory(files), "orphan artifact mismatch")
        else:
            g.write_preview(files, source_root, target)
            check(read_artifact(target) == g.inventory(files), "new artifact integrity mismatch")

    def _generation(self, site_id, expected_generation):
        head = self.head(site_id)
        actual = head["generation"] if head else 0
        check(actual == expected_generation, "stale preview generation")
        return head, actual

    def build(self, manifest, source_base, engine, *, expected_generation):
        check(isinstance(engine, str) and engine in ENGINES, "unknown trusted engine")
        check(type(expected_generation) is int and expected_generation >= 0, "invalid expected generation")
        manifest = deepcopy(manifest)
        renderer = ENGINES[engine]
        base = g.local_directory(source_base)
        check(not self.root.is_relative_to(base) and not base.is_relative_to(self.root), "source/store overlap")
        inputs = renderer.load_inputs(manifest, base)
        projection = inputs[2]
        input_files = g.inventory(projection.raw)
        site_id = manifest["site_id"]
        key = {"schema_version": VERSION, "site_id": site_id, "engine": engine,
               "renderer_sha256": code_identity(), "manifest_sha256": g.fingerprint(manifest),
               "projection_sha256": g.fingerprint(input_files)}
        bid = g.fingerprint(key)
        # Read-only planning snapshot. Never hold the writer lock during render.
        with self.transaction(write=False):
            self._generation(site_id, expected_generation)
            exists = self.db.execute("SELECT 1 FROM builds WHERE build_id=?", (bid,)).fetchone() is not None
        rendered = None
        if not exists:
            files, receipt, source_root = renderer.render_inputs(manifest, inputs)
            check(receipt["manifest_sha256"] == key["manifest_sha256"] and
                  receipt["projection_sha256"] == key["projection_sha256"], "renderer input mismatch")
            check(receipt["artifact_files"] == g.inventory(files), "renderer artifact mismatch")
            check(code_identity() == key["renderer_sha256"], "renderer changed during build")
            rendered = (files, receipt, source_root)
        # Recheck the head and cache in the writer transaction. A competing
        # update may have completed since planning; stale results never promote.
        with self.transaction():
            head, generation = self._generation(site_id, expected_generation)
            row = self.db.execute("SELECT * FROM builds WHERE build_id=?", (bid,)).fetchone()
            if row:
                check(json.loads(row["key_json"]) == key, "build key collision")
                receipt = self.verified(row)
                if rendered is not None:
                    check(receipt == rendered[1], "concurrent renderer receipt mismatch")
                cache = "hit"
            else:
                check(rendered is not None, "cached build disappeared")
                files, receipt, source_root = rendered
                self._promote_object(bid, files, source_root)
                self.db.execute("INSERT INTO builds VALUES (?,?,?,?,?)",
                                (bid, site_id, encode(key), encode(receipt), g.fingerprint(receipt)))
                cache = "miss"
            changed = head is None or head["build_id"] != bid
            if changed:
                generation += 1
                self.db.execute("""INSERT INTO heads VALUES (?,?,?)
                    ON CONFLICT(site_id) DO UPDATE SET generation=excluded.generation, build_id=excluded.build_id""",
                                (site_id, generation, bid))
                self.db.execute("INSERT INTO history VALUES (?,?,?)", (site_id, generation, bid))
            return {"site_id": site_id, "generation": generation, "build_id": bid,
                    "cache": cache, "changed": changed, "artifact_sha256": receipt["artifact_sha256"],
                    "artifact_directory": "objects/" + bid, "deployed": False}

    def current(self, site_id):
        check(isinstance(site_id, str) and g.SLUG.fullmatch(site_id), "invalid site ID")
        with self.transaction(write=False):
            head = self.head(site_id)
            if not head:
                return None
            row = self.db.execute("SELECT * FROM builds WHERE build_id=?", (head["build_id"],)).fetchone()
            check(row is not None and row["site_id"] == site_id, "head build missing")
            receipt = self.verified(row)
            return {**head, "artifact_directory": "objects/" + head["build_id"], "receipt": receipt}

    def get_generation(self, site_id, generation):
        """Integrity-checked historical preview; no changes to current pointer."""
        check(isinstance(site_id, str) and g.SLUG.fullmatch(site_id), "invalid site ID")
        check(type(generation) is int and generation > 0, "invalid generation")
        with self.transaction(write=False):
            row = self.db.execute("""SELECT b.* FROM history h JOIN builds b USING(build_id)
                WHERE h.site_id=? AND h.generation=?""", (site_id, generation)).fetchone()
            check(row is not None and row["site_id"] == site_id, "unknown historical preview")
            receipt = self.verified(row)
            return {"site_id": site_id, "generation": generation, "build_id": row["build_id"],
                    "artifact_directory": "objects/" + row["build_id"], "receipt": receipt}

    def history(self, site_id):
        check(isinstance(site_id, str) and g.SLUG.fullmatch(site_id), "invalid site ID")
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM history WHERE site_id=? ORDER BY generation DESC LIMIT 500", (site_id,))]

    def batch(self, jobs):
        """Preflight identity uniqueness; independent transactions for each site."""
        check(isinstance(jobs, list) and 1 <= len(jobs) <= MAX_JOBS, "invalid job count")
        ids = set()
        for job in jobs:
            check(isinstance(job, dict) and set(job) == {"site_id", "manifest", "source_base", "engine", "expected_generation"},
                  "invalid batch job fields")
            sid = job["site_id"]
            check(isinstance(sid, str) and g.SLUG.fullmatch(sid) and sid not in ids, "duplicate or invalid batch site ID")
            ids.add(sid)
        results = []
        for job in jobs:
            sid = job["site_id"]
            try:
                manifest = job["manifest"]
                check(isinstance(manifest, dict) and manifest.get("site_id") == sid, "batch site identity mismatch")
                result = self.build(manifest, job["source_base"], job["engine"],
                                    expected_generation=job["expected_generation"])
                results.append({"status": "ok", **result})
            except (OSError, ValueError, TypeError, KeyError, RecursionError, sqlite3.Error) as exc:
                # Do not echo private source content or path-bearing exceptions.
                results.append({"site_id": sid, "status": "failed", "error_type": type(exc).__name__})
        return {"schema_version": BATCH, "results": results,
                "counts": {"ok": sum(r["status"] == "ok" for r in results),
                           "failed": sum(r["status"] == "failed" for r in results),
                           "cache_hits": sum(r.get("cache") == "hit" for r in results),
                           "rendered": sum(r.get("cache") == "miss" for r in results)}, "deployed": False}

    def recover(self):
        """Report orphan objects, remove only abandoned trusted stage directories.

        All compliant writers hold the same DB lock while staging. Never remove
        indexed objects, unknown entries, or orphan object directories.
        """
        with self.transaction():
            indexed = {r[0] for r in self.db.execute("SELECT build_id FROM builds")}
            stages, orphans, unknown = [], [], []
            for entry in sorted(self.objects.iterdir()):
                info = entry.lstat()
                is_dir = stat.S_ISDIR(info.st_mode) and not g.is_link(entry, info)
                if entry.name.startswith(".esf-k05-") and is_dir:
                    shutil.rmtree(entry)
                    stages.append(entry.name)
                elif HASH.fullmatch(entry.name) and is_dir:
                    if entry.name not in indexed:
                        orphans.append(entry.name)
                elif entry.name not in indexed:
                    unknown.append(entry.name)
            missing = sorted(bid for bid in indexed if not self.object_path(bid).is_dir()
                             or self.object_path(bid).is_symlink())
            return {"removed_stages": stages, "orphan_objects": orphans,
                    "unknown_entries": unknown, "missing_objects": missing,
                    "note": "orphan objects preserved; no production paths affected"}


def load_batch(path):
    request = load_json(path)
    check(isinstance(request, dict) and set(request) == {"schema_version", "jobs"} and
          request["schema_version"] == BATCH, "invalid batch request")
    jobs = request["jobs"]
    check(isinstance(jobs, list) and 1 <= len(jobs) <= MAX_JOBS, "invalid job count")
    result = []
    for job in jobs:
        check(isinstance(job, dict) and set(job) == {"site_id", "manifest", "source_base", "engine", "expected_generation"},
              "invalid batch job fields")
        # An unreadable manifest is represented by None so other sites can proceed.
        try:
            check(isinstance(job["manifest"], str) and isinstance(job["source_base"], str),
                  "local paths required")
            manifest = load_json(path.parent / job["manifest"])
        except (OSError, ValueError, TypeError, RecursionError):
            manifest = None
        source_base = str(path.parent / job["source_base"]) if isinstance(job["source_base"], str) else None
        result.append({**job, "manifest": manifest, "source_base": source_base})
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    sub.add_parser("recover")
    b = sub.add_parser("build")
    b.add_argument("manifest", type=Path)
    b.add_argument("--source-base", type=Path, required=True)
    b.add_argument("--engine", choices=sorted(ENGINES), required=True)
    b.add_argument("--expected-generation", type=int, required=True)
    batch = sub.add_parser("batch")
    batch.add_argument("request", type=Path)
    for command in ("current", "history"):
        sub.add_parser(command).add_argument("site_id")
    args = parser.parse_args(argv)
    try:
        with PreviewStore(args.store, create=args.command == "init") as store:
            if args.command == "init":
                result = {"initialized": True, "scope": "private-preview-only"}
            elif args.command == "build":
                result = store.build(load_json(args.manifest), args.source_base, args.engine,
                                     expected_generation=args.expected_generation)
            elif args.command == "batch":
                result = store.batch(load_batch(args.request))
            elif args.command == "recover":
                result = store.recover()
            elif args.command == "current":
                result = store.current(args.site_id)
            else:
                result = store.history(args.site_id)
        print(json.dumps(result, ensure_ascii=True, sort_keys=True, indent=2))
        return 1 if args.command == "batch" and result["counts"]["failed"] else 0
    except (OSError, ValueError, TypeError, KeyError, RecursionError, sqlite3.Error) as exc:
        print(f"preview request rejected ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
