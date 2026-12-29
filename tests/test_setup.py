from contextlib import closing
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_supervisor import setup
from agent_supervisor.process_control import daemon_lock
from agent_supervisor.state import Store
from agent_supervisor.workflow import load_workflow

ROOT=Path(__file__).resolve().parents[1]

class SetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.base=Path(self.tmp.name).resolve()
        self.root=self.base/"controller";self.root.mkdir()
        self.state=self.base/"controller-state"
        self.project=self.base/"project";self.project.mkdir()
    def tearDown(self):self.tmp.cleanup()

    def test_terminal_fixture_archives_outside_source_and_keeps_backup(self):
        old=self.root/"test-state-01"
        source=Store(old/"state.sqlite3")
        project=old/"project";project.mkdir()
        id=source.add(project,"w","s","fixture",load_workflow(ROOT/"workflows/example"))
        source.change(id,status="complete")
        preview=setup.archive_test_states(self.root,self.state)
        self.assertTrue(preview["can_archive"]);self.assertTrue(old.exists());self.assertFalse(self.state.exists())
        result=setup.archive_test_states(self.root,self.state,confirm=True)
        dest=Path(result["moved"][0]);backup=Path(result["backup"])/old.name
        self.assertFalse(old.exists());self.assertTrue((backup/"state.sqlite3").is_file())
        self.assertEqual(Store(dest/"state.sqlite3").get(id)["status"],"complete")
        self.assertEqual(setup.archive_test_states(self.root,self.state,confirm=True)["moved"],[])
        active=self.root/"test-state-02"
        another=Store(active/"state.sqlite3");another.add(self.project,"w","s","active fixture",load_workflow(ROOT/"workflows/example"))
        self.assertFalse(setup.archive_test_states(self.root,self.state)["can_archive"])
        with self.assertRaises(ValueError):setup.archive_test_states(self.root,self.state,confirm=True)
        self.assertTrue(active.exists())

    def test_path_defaults_override_and_reject_source(self):
        with patch.dict(os.environ,{},clear=True):
            self.assertEqual(setup.default_state(self.root),self.state)
        with patch.dict(os.environ,{"AGENT_SUPERVISOR_OPEN_STATE":str(self.base/"custom")}):
            self.assertEqual(setup.default_state(self.root),self.base/"custom")
        for bad in (self.root,self.root/"state",self.base):
            with self.assertRaises(ValueError):setup.validate_state(self.root,bad)
        self.assertEqual(setup.validate_state(self.root,self.root/"test-state-01",allow_legacy_test=True),self.root/"test-state-01")

    def test_inspection_is_read_only_and_init_preserves_config_tasks(self):
        before=setup.inspect_state(self.root,self.state)
        self.assertFalse(before["database_exists"]);self.assertFalse(self.state.exists())
        setup.initialize(self.root,self.state)
        config=self.state/"agents.json"
        self.assertEqual(json.loads(config.read_text()),{})
        store=Store(self.state/"state.sqlite3")
        task=store.add(self.project,"w","s","review",load_workflow(ROOT/"workflows/example"))
        data=b'{"a": {"command": ["fixture"]}}'
        config.write_bytes(data)
        status=setup.initialize(self.root,self.state)
        self.assertEqual(config.read_bytes(),data)
        self.assertTrue(status["database_exists"]);self.assertEqual(store.get(task)["status"],"queued")
        self.assertFalse(setup.inspect_state(self.root,self.state)["schema_missing"])

    def test_missing_schema_is_filled_without_rewriting_existing_data(self):
        setup.initialize(self.root,self.state)
        db=self.state/"state.sqlite3"
        store=Store(db)
        task=store.add(self.project,"w","s","legacy schema",load_workflow(ROOT/"workflows/example"))
        with closing(sqlite3.connect(db)) as con:
            con.execute("ALTER TABLE tasks DROP COLUMN max_attempts");con.commit()
        self.assertIn("tasks.max_attempts",setup.inspect_state(self.root,self.state)["schema_missing"])
        result=setup.initialize(self.root,self.state)
        self.assertIn("schema_completed",result["changed"])
        self.assertEqual(store.get(task)["goal"],"legacy schema")
        self.assertFalse(result["schema_missing"])

    def test_invalid_config_and_database_are_not_replaced(self):
        self.state.mkdir()
        config=self.state/"agents.json";config.write_text("not json")
        with self.assertRaises(ValueError):setup.initialize(self.root,self.state)
        self.assertFalse((self.state/"state.sqlite3").exists())
        self.assertEqual(config.read_text(),"not json")
        config.write_text("{}")
        db=self.state/"state.sqlite3"
        with closing(sqlite3.connect(db)) as con:con.execute("create table unrelated(value)");con.commit()
        with self.assertRaises(ValueError):setup.initialize(self.root,self.state)
        with closing(sqlite3.connect(db)) as con:
            self.assertEqual(con.execute("select name from sqlite_master where type='table'").fetchall(),[("unrelated",)])

    def test_migration_preview_conflicts_and_archives(self):
        old=self.root/".state";old.mkdir()
        s=Store(old/"state.sqlite3")
        task=s.add(self.project,"w","s","old task",load_workflow(ROOT/"workflows/example"))
        s.change(task,status="complete")
        (old/"agents.json").write_text('{"w":{}}')
        (old/"notes.txt").write_text("preserved")
        test_archive=self.root/"test-state-02";test_archive.mkdir()
        Store(test_archive/"state.sqlite3")
        preview=setup.migrate_legacy(self.root,self.state)
        self.assertEqual(preview["action"],"dry-run")
        self.assertFalse(self.state.exists());self.assertTrue((old/"state.sqlite3").exists())
        self.assertTrue(preview["test_archives"])
        with self.assertRaises(ValueError):setup.initialize(self.root,self.state)
        self.assertFalse(self.state.exists())
        self.state.mkdir();(self.state/"agents.json").write_text('{"other":{}}')
        with self.assertRaises(ValueError):setup.migrate_legacy(self.root,self.state,confirm=True)
        self.assertEqual((self.state/"agents.json").read_text(),'{"other":{}}')
        self.assertTrue((old/"state.sqlite3").exists())
        self.state.joinpath("agents.json").unlink();self.state.rmdir()
        with daemon_lock(old):
            self.assertFalse(setup.migrate_legacy(self.root,self.state)["can_migrate"])
            with self.assertRaises(Exception):setup.migrate_legacy(self.root,self.state,confirm=True)
        result=setup.migrate_legacy(self.root,self.state,confirm=True)
        self.assertEqual(result["action"],"migrated")
        archive=Path(result["backup"])
        self.assertTrue((archive/"state.sqlite3").is_file())
        self.assertEqual((archive/"notes.txt").read_text(),"preserved")
        self.assertEqual((self.state/"agents.json").read_text(),'{"w":{}}')
        self.assertEqual(Store(self.state/"state.sqlite3").get(task)["status"],"complete")
        self.assertFalse((old/"state.sqlite3").exists())
        self.assertTrue((test_archive/"state.sqlite3").exists())

    def test_migration_refuses_internal_project_and_invalid_database(self):
        old=self.root/".state";old.mkdir()
        db=old/"state.sqlite3";db.write_bytes(b"not sqlite")
        self.assertFalse(setup.migrate_legacy(self.root,self.state)["can_migrate"])
        self.assertFalse((old/"daemon.lock").exists())
        with self.assertRaises(ValueError):setup.migrate_legacy(self.root,self.state,confirm=True)
        self.assertFalse(self.state.exists());db.unlink()
        s=Store(db);p=old/"fixture";p.mkdir()
        s.add(p,"w","s","internal fixture",load_workflow(ROOT/"workflows/example"))
        self.assertFalse(setup.migrate_legacy(self.root,self.state)["can_migrate"])
        self.assertTrue(db.exists());self.assertFalse(self.state.exists())

    def test_selected_external_location_survives_reset_and_fresh_cli(self):
        import subprocess,sys
        custom=self.base/"chosen-descriptor-state"
        env=dict(os.environ,AGENT_SUPERVISOR_OPEN_STATE=str(custom),PYTHONUTF8="1")
        def cli(*args):
            output=subprocess.run([sys.executable,"-B","-m","agent_supervisor",*args],cwd=ROOT,env=env,text=True,encoding="utf-8",capture_output=True,check=True)
            return json.loads(output.stdout)
        self.assertEqual(Path(cli("init")["state"]),custom)
        store=Store(custom/"state.sqlite3")
        w=load_workflow(ROOT/"workflows/example")
        root=store.add(self.project,"w","s","Parent history",w)
        store.change(root,status="complete",attempts=4,judgments=5,evidence={"work":"verified"})
        child=store.add(self.project,"w","s","Linked Bug",w,parent_id=root,task_kind="bug")
        store.change(child,status="complete",reason="verified")
        before=store.get(root)
        config=custom/"agents.json";data=b'{"custom":{"type":"command"}}';config.write_bytes(data)
        self.assertEqual(cli("init")["changed"],[]);self.assertEqual(config.read_bytes(),data)
        self.assertEqual(cli("init")["changed"],[])
        result=cli("reset-config","--confirm")
        self.assertEqual(Path(result["backup"]).read_bytes(),data)
        self.assertEqual(json.loads(config.read_text()),{})
        self.assertEqual(cli("init")["changed"],[])
        family=cli("family",root)
        self.assertEqual([t["id"] for t in family],[root,child])
        self.assertEqual(family[1]["parent_id"],root)
        self.assertEqual(store.get(root),before)
        self.assertEqual(cli("show",root)["attempts"],4)

    def test_reset_requires_confirmation_and_preserves_records(self):
        setup.initialize(self.root,self.state)
        config=self.state/"agents.json";original=b'{"w":{"type":"command"}}'
        config.write_bytes(original)
        store=Store(self.state/"state.sqlite3")
        task=store.add(self.project,"w","s","reset guard",load_workflow(ROOT/"workflows/example"))
        with self.assertRaises(ValueError):setup.reset_config(self.root,self.state)
        with self.assertRaises(ValueError):setup.reset_config(self.root,self.state,confirm=True)
        self.assertEqual(config.read_bytes(),original)
        store.change(task,status="complete")
        board=self.state/"workflow-boards";board.mkdir()
        (board/"record.json").write_text("keep board")
        log=self.state/"daemon.log";log.write_text("keep log")
        with daemon_lock(self.state):
            with self.assertRaises(Exception):setup.reset_config(self.root,self.state,confirm=True)
        self.assertEqual(config.read_bytes(),original)
        result=setup.reset_config(self.root,self.state,confirm=True)
        self.assertEqual(Path(result["backup"]).read_bytes(),original)
        self.assertEqual(json.loads(config.read_text()),{})
        self.assertEqual(store.get(task)["status"],"complete")
        self.assertEqual((board/"record.json").read_text(),"keep board")
        self.assertEqual(log.read_text(),"keep log")

if __name__=="__main__":unittest.main()
