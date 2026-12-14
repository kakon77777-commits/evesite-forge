import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from core.acceptance import synthetic
from core.console import views,server
from core.storage.ledger import AssetStore
from core.tasks import ledger as tasks, model as tm
from core.manifest.contract import load_json


class FinalAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report=synthetic.run()

    def test_end_to_end_all_checkpoints(self):
        self.assertEqual(self.report["counts"],{"passed":8,"failed":0})
        self.assertEqual({x["status"] for x in self.report["checks"]},{"pass"})

    def test_acceptance_does_not_claim_production(self):
        self.assertEqual(self.report["actual_external_site_observations"],0)
        self.assertEqual(self.report["actual_deployments"],0)
        self.assertEqual(self.report["actual_model_connections"],0)
        self.assertFalse(self.report["production_authorized"])
        self.assertEqual(self.report["operational_acceptance"],"not-run")

    def test_console_unconfigured_tasks_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            db=root/"assets.sqlite3"
            with AssetStore(db,create=True):
                pass
            config={"schema_version":views.CONFIG,"scope":"operator-all-registered",
                    **{k:None for k in views.PATHS},"registry_db":str(db)}
            data=views.Dashboard(config).overview(now=synthetic.AT)
            self.assertIsNone(data["tasks"]["total"])
            self.assertEqual(data["tasks"]["state"],"not-configured")
            self.assertIn("K16",server.render(data))

    def test_console_never_migrates_v1_task_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            db=root/"assets.sqlite3"
            task_db=root/"tasks.sqlite3"
            with AssetStore(db,create=True):
                pass
            with tasks.TaskLedger(task_db,create=True,operator_key=synthetic.TASK_KEY,
                    policy={"schema_version":tm.POLICY,"daily_attempt_limit":10,
                            "lease_seconds":60,"retry_delay_seconds":30}) as ledger:
                ledger.db.execute("DROP TABLE reconciliations")
                ledger.db.execute("PRAGMA user_version=1")
            config={"schema_version":views.CONFIG,"scope":"operator-all-registered",
                    **{k:None for k in views.PATHS},"registry_db":str(db),"tasks_db":str(task_db)}
            data=views.Dashboard(config).overview(now=synthetic.AT)
            self.assertEqual(data["tasks"]["state"],"unavailable")
            self.assertIsNone(data["tasks"]["total"])
            with sqlite3.connect(task_db) as connection:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0],1)


if __name__=="__main__":
    unittest.main(verbosity=2)
