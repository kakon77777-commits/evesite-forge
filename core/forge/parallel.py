"""K18 bounded parallel local preview rendering; no deployment.

Per batch threads use independent SQLite connections. The renderer stays outside
the writer transaction; promotion and generation CAS remain serialized.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import sys
import time

from core.forge import generator as g, pipeline as p

VERSION = "evesite-forge/parallel-preview-batch/v1"
MAX_WORKERS = 8
# Nominal per-worker input/output byte reservation; not Python RSS or CPU quota.
RESERVATION_BYTES = g.MAX_SOURCE + g.MAX_ARTIFACT
MAX_BUDGET_BYTES = MAX_WORKERS * RESERVATION_BYTES


def preflight(jobs, workers, budget_bytes):
    p.check(type(workers) is int and 1 <= workers <= MAX_WORKERS, "worker limit outside bounds")
    p.check(type(budget_bytes) is int and RESERVATION_BYTES <= budget_bytes <= MAX_BUDGET_BYTES,
            "nominal byte budget outside bounds")
    p.check(isinstance(jobs, list) and 1 <= len(jobs) <= p.MAX_JOBS, "invalid job count")
    ids = set()
    frozen = []
    for job in jobs:
        p.check(isinstance(job, dict) and set(job) == {"site_id","manifest","source_base","engine","expected_generation"},
                "invalid batch job fields")
        sid = job["site_id"]
        p.check(isinstance(sid,str) and g.SLUG.fullmatch(sid) and sid not in ids,
                "duplicate or invalid batch site ID")
        ids.add(sid)
        frozen.append({**job,"manifest":deepcopy(job["manifest"])})
    return frozen, min(workers, len(frozen), budget_bytes // RESERVATION_BYTES)


def _worker(root, job):
    started = time.perf_counter_ns()
    sid = job["site_id"]
    try:
        manifest = job["manifest"]
        p.check(isinstance(manifest,dict) and manifest.get("site_id")==sid, "batch site identity mismatch")
        # No connection crosses threads. Each worker sees current durable state.
        with p.PreviewStore(root) as store:
            result = {"status":"ok", **store.build(manifest,job["source_base"],job["engine"],
                                                  expected_generation=job["expected_generation"])}
    except (OSError,ValueError,TypeError,KeyError,RecursionError,sqlite3.Error) as exc:
        result={"site_id":sid,"status":"failed","error_type":type(exc).__name__}
    return {**result,"elapsed_ms":round((time.perf_counter_ns()-started)/1_000_000,3)}


def build_batch(root, jobs, *, workers=4, budget_bytes=4*RESERVATION_BYTES):
    """Synchronous host call; bounded active jobs, ordered results, no retries.

    Budget is local to this call, not a global memory reservation across hosts.
    Unexpected programming errors fail the call, not silently converted to success.
    """
    root = p.private_directory(root)
    jobs, effective = preflight(jobs,workers,budget_bytes)
    with p.PreviewStore(root):
        pass
    started = time.perf_counter_ns()
    results = []
    with ThreadPoolExecutor(max_workers=effective,thread_name_prefix="esf-preview") as pool:
        # Submit only one wave at a time to bound pending futures and output
        # working sets. Preserve request ordering; no cross-site dependencies.
        for i in range(0,len(jobs),effective):
            pending=[pool.submit(_worker,root,j) for j in jobs[i:i+effective]]
            results.extend(f.result() for f in pending)
    return {"schema_version":VERSION,"results":results,
            "counts":{"ok":sum(r["status"]=="ok" for r in results),
                      "failed":sum(r["status"]=="failed" for r in results),
                      "cache_hits":sum(r.get("cache")=="hit" for r in results),
                      "rendered":sum(r.get("cache")=="miss" for r in results)},
            "limits":{"requested_workers":workers,"effective_workers":effective,
                      "nominal_budget_bytes":budget_bytes,
                      "nominal_reserved_bytes":effective*RESERVATION_BYTES},
            "elapsed_ms":round((time.perf_counter_ns()-started)/1_000_000,3),
            "scope":"local-preview-only","deployed":False}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store",type=Path,required=True)
    parser.add_argument("--request",type=Path,required=True)
    parser.add_argument("--workers",type=int,default=4)
    parser.add_argument("--budget-mib",type=int,default=40)
    args=parser.parse_args(argv)
    try:
        value=build_batch(args.store,p.load_batch(args.request),workers=args.workers,
                          budget_bytes=args.budget_mib*1024*1024)
        print(json.dumps(value,ensure_ascii=True,sort_keys=True,indent=2))
        return 1 if value["counts"]["failed"] else 0
    except (OSError,ValueError,TypeError,KeyError,RecursionError,sqlite3.Error) as exc:
        print(f"parallel batch rejected ({type(exc).__name__})",file=sys.stderr)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
