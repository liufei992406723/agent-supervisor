"""Portable non-runtime SQLite fixture and initialization boundary."""
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest

from agent_supervisor import setup

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "project_metadata.sqlite3"


class ProjectMetadataFixtureTests(unittest.TestCase):
    def test_portable_metadata_is_not_a_supervisor_database(self):
        self.assertTrue(FIXTURE.is_file(), "portable metadata fixture missing")
        original = FIXTURE.read_bytes()
        with closing(sqlite3.connect(FIXTURE.as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            schema = db.execute("SELECT type,name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchall()
            self.assertEqual(schema, [("table", "project_metadata")])
            values = dict(db.execute("SELECT key,value FROM project_metadata"))
            self.assertEqual(set(values), {"project", "fixture_schema_version", "author", "author_fingerprint"})
            self.assertEqual(values["project"], "agent-supervisor")
            self.assertEqual(values["fixture_schema_version"], "1")
            self.assertEqual(values["author"], "\u5218\u98de")
            self.assertRegex(values["author_fingerprint"], r"^[a-f0-9]{64}$")
        with self.assertRaisesRegex(ValueError, "live state must be outside"):
            setup.validate_state(ROOT, FIXTURE.parent)
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp) / "checkout"
            workspace.mkdir()
            state = Path(temp) / "state"
            state.mkdir()
            foreign_db = state / setup.DB
            shutil.copyfile(FIXTURE, foreign_db)
            before = foreign_db.read_bytes()
            result = setup.inspect_state(workspace, state)
            self.assertIn("database has no recognizable supervisor schema", result["problems"])
            with self.assertRaisesRegex(ValueError, "no recognizable supervisor schema"):
                setup.initialize(workspace, state)
            self.assertEqual(foreign_db.read_bytes(), before)
            self.assertFalse((state / setup.AGENTS).exists())
        self.assertEqual(FIXTURE.read_bytes(), original)
