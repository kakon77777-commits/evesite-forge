"""Synthetic K18 measured batch timings; no speedup threshold or real sites."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from core.forge import pipeline as p, parallel as a
from core.manifest.contract import load_json


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        jobs=[]
        for i in range(24):
            sid=f"synthetic-{i:02d}"
            src=root/sid
            shutil.copytree(ROOT/"examples/forge/product",src)
            manifest=load_json(src/"manifest.json")
            manifest["site_id"]=sid
            spec=load_json(src/"source/site.json")
            spec["site_id"]=sid
            (src/"source/site.json").write_text(json.dumps(spec),encoding="utf-8")
            jobs.append({"site_id":sid,"manifest":manifest,"source_base":src,"engine":"static","expected_generation":0})
        rows=[]
        digests=[]
        for workers in (1,4):
            directory=root/f"store-{workers}"
            directory.mkdir(mode=0o700)
            with p.PreviewStore(directory,create=True):
                pass
            cold=a.build_batch(directory,jobs,workers=workers,budget_bytes=workers*a.RESERVATION_BYTES)
            warm=a.build_batch(directory,[{**j,"expected_generation":1} for j in jobs],
                               workers=workers,budget_bytes=workers*a.RESERVATION_BYTES)
            assert cold["counts"]["ok"]==len(jobs) and cold["counts"]["rendered"]==len(jobs)
            assert warm["counts"]["cache_hits"]==len(jobs)
            rows.append({"workers":workers,"cold_ms":cold["elapsed_ms"],"warm_ms":warm["elapsed_ms"],
                         "sites":len(jobs),"cold_counts":cold["counts"],"warm_counts":warm["counts"]})
            digests.append([r["artifact_sha256"] for r in cold["results"]])
        assert digests[0]==digests[1]
        print(json.dumps({"scope":"synthetic-local-timings","results":rows,"artifact_equivalence":True,
                          "speedup_threshold":None,"deployed":False},indent=2))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
