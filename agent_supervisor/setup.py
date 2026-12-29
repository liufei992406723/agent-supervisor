"""Portable local-state initialization and explicitly confirmed maintenance.

Initialization never replaces existing personal data. Known old in-tree state is
reported, not guessed or merged. Dedicated historical test states are distinct
archives and are deliberately not relocated by this module.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import tempfile
import uuid

from .process_control import daemon_lock
from .state import Store, TERMINAL

ENV_STATE = "AGENT_SUPERVISOR_OPEN_STATE"
DB = "state.sqlite3"
AGENTS = "agents.json"
LOCK = "daemon.lock"
SCHEMA = {"tasks", "events", "daemon_state", "notifications", "launch_failures"}


def default_state(root):
    """Stable external sibling default; optional absolute environment override."""
    root = Path(root).resolve()
    override = os.environ.get(ENV_STATE)
    if override:
        chosen = Path(override).expanduser()
        if not chosen.is_absolute():
            raise ValueError(ENV_STATE + " must be an absolute directory")
        return chosen.resolve()
    return root.parent / (root.name + "-state")


def validate_state(root, state, allow_legacy_test=False):
    root = Path(root).resolve()
    state = Path(state).expanduser().resolve()
    if state == root or root.is_relative_to(state):
        raise ValueError("state cannot be the source checkout or its ancestor")
    if state.is_relative_to(root) and not allow_legacy_test:
        raise ValueError("live state must be outside the source checkout; select an external --state")
    return state


def _linked(path):
    """Reject symlinks and Windows junctions/reparse points in relocated data."""
    if path.is_symlink():
        return True
    try:
        flags = getattr(path.lstat(), "st_file_attributes", 0)
        return bool(flags & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))
    except FileNotFoundError:
        return False


def _read_database(path, *, full=False):
    if _linked(path) or not path.is_file():
        raise ValueError("database is not a regular local file")
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=3)) as db:
            checks = db.execute("PRAGMA integrity_check" if full else "PRAGMA quick_check").fetchall()
            if checks != [("ok",)]:
                raise ValueError("SQLite integrity check failed")
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if tables and not (tables & SCHEMA):
                raise ValueError("database has no recognizable supervisor schema")
            missing = sorted(SCHEMA-tables)
            projects, statuses = [], []
            if "tasks" in tables:
                columns = {row[1] for row in db.execute("PRAGMA table_info(tasks)")}
                if not {"id","project","status","workflow"} <= columns:
                    raise ValueError("unrecognized supervisor task schema")
                for name in ("max_attempts","parent_id","family_id","task_kind","external_ref","discovered_at","discovery_source"):
                    if name not in columns:missing.append("tasks."+name)
                for project,status in db.execute("SELECT project,status FROM tasks"):
                    projects.append(project)
                    statuses.append(status)
            return {"schema_missing":missing,"task_count":len(statuses),"statuses":statuses,"projects":projects}
    except sqlite3.Error as exc:
        raise ValueError("database could not be verified: "+str(exc)) from exc


def _read_config(path):
    if _linked(path) or not path.is_file():
        raise ValueError("agent config is not a regular local file")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError) as exc:
        raise ValueError("agent config is invalid; existing file preserved") from exc
    if not isinstance(data,dict):
        raise ValueError("agent config must be a JSON object; existing file preserved")
    return data


def _legacy(root):
    root=Path(root).resolve()
    source=root/".state"
    if _linked(source):
        return {"path":str(source),"present":True,"database_exists":False,"problem":"linked internal state; manual review required"}
    if not source.exists():
        return {"path":str(source),"present":False,"database_exists":False}
    if not source.is_dir():
        return {"path":str(source),"present":True,"database_exists":False,"problem":"internal state is not a directory"}
    children=[p for p in source.iterdir() if p.name!=LOCK]
    item={"path":str(source),"present":bool(children),"database_exists":(source/DB).is_file()}
    if children and not item["database_exists"]:
        item["problem"]="internal state contains files but no database; do not guess ownership"
    return item


def _test_archives(root):
    return [{"path":str(p),"note":"distinct historical test archive; explicit archive-test-states operation only"}
            for p in sorted(Path(root).resolve().iterdir())
            if re.fullmatch(r"test-state-\d+",p.name) and p.is_dir() and (p/DB).is_file()]


def inspect_state(root, state, *, allow_legacy_test=False):
    """Read-only check: no directory/config/schema/lock is created."""
    root=Path(root).resolve();state=validate_state(root,state,allow_legacy_test)
    db=state/DB;cfg=state/AGENTS
    result={"state":str(state),"database":str(db),"agents":str(cfg),
            "state_exists":state.exists(),"database_exists":db.is_file(),
            "agents_exists":cfg.is_file(),"schema_missing":sorted(SCHEMA),
            "configured_agents":0,"task_count":0,"problems":[],
            "legacy_internal":_legacy(root),"test_archives":_test_archives(root)}
    if state.exists() and not state.is_dir():
        result["problems"].append("state is not a directory")
    if db.exists() or _linked(db):
        try:
            info=_read_database(db)
            result.update(schema_missing=info["schema_missing"],task_count=info["task_count"])
        except ValueError as exc:
            result["problems"].append(str(exc))
    if state.is_dir():
        try:result["daemon_lock_held"]=_lock_held(state)
        except ValueError as exc:result["problems"].append(str(exc))
    else:result["daemon_lock_held"]=False
    if cfg.exists() or _linked(cfg):
        try:result["configured_agents"]=len(_read_config(cfg))
        except ValueError as exc:result["problems"].append(str(exc))
    return result


def _new_config(path):
    """Do not overwrite a file another initializer/configurator already created."""
    try:
        with path.open("x",encoding="utf-8") as f:
            f.write("{}\n");f.flush();os.fsync(f.fileno())
        return True
    except FileExistsError:
        _read_config(path)
        return False


def initialize(root,state,*,allow_legacy_test=False):
    """Create missing state pieces and safely extend the known Store schema."""
    result=inspect_state(root,state,allow_legacy_test=allow_legacy_test)
    if result["problems"]:
        raise ValueError("; ".join(result["problems"]))
    state=Path(result["state"])
    if result["legacy_internal"]["present"] and not result["database_exists"] and not allow_legacy_test:
        raise ValueError("internal .state exists; inspect and explicitly migrate it before creating an empty replacement")
    changed=[]
    if not result["database_exists"]:changed.append("database_created")
    elif result["schema_missing"]:changed.append("schema_completed")
    Store(state/DB)
    if _new_config(state/AGENTS):changed.append("agents_config_created")
    result=inspect_state(root,state,allow_legacy_test=allow_legacy_test)
    if result["problems"]:raise ValueError("; ".join(result["problems"]))
    result.update(action="initialized",changed=changed,note="Existing personal config, tasks and records preserved; no new Agent automatically configured.")
    return result


def _known_dashboard(state):
    # This detects the documented shared endpoint. Custom ports cannot be
    # discovered reliably here, so migration/reset additionally require the
    # operator to stop any custom dashboard first.
    from .dashboard import dashboard_identity
    identity=dashboard_identity(18872)
    try:return bool(identity and Path(identity["state"]).resolve()==state)
    except (KeyError,TypeError,ValueError):return False


def _lock_held(state):
    """Probe an existing byte lock without creating/writing it during a dry run."""
    path=state/LOCK
    if _linked(path):raise ValueError("linked daemon lock refused")
    if not path.exists():return False
    try:
        with path.open("r+b") as f:
            if os.name=="nt":
                import msvcrt
                try:msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
                except OSError:return True
                f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
            else:
                import fcntl
                try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except OSError:return True
                fcntl.flock(f,fcntl.LOCK_UN)
    except OSError as exc:raise ValueError("daemon lock could not be checked") from exc
    return False


def _hash(path):
    h=hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda:f.read(1<<20),b""):h.update(block)
    return h.hexdigest()


def _tree(root):
    """Exact regular-file/directory manifest; no links, special files or lock byte."""
    result={}
    root=Path(root)
    def fail(exc):raise exc
    for directory,dirs,files in os.walk(root,followlinks=False,onerror=fail):
        base=Path(directory)
        for name in dirs:
            p=base/name
            if _linked(p) or not p.is_dir():raise ValueError("legacy state contains a linked directory")
            result[str(p.relative_to(root))]=None
        for name in files:
            p=base/name
            if p==root/LOCK:continue
            if _linked(p) or not p.is_file():raise ValueError("legacy state contains a linked or special file")
            result[str(p.relative_to(root))]=_hash(p)
    return result


def _stamp():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")+"-"+uuid.uuid4().hex[:8]


def _ensure_source_quiet(source):
    for suffix in ("-wal","-shm","-journal"):
        if (source/(DB+suffix)).exists():
            raise ValueError("SQLite sidecar present; close all database users before migration")
    info=_read_database(source/DB,full=True)
    if "tasks" in info["schema_missing"]:
        raise ValueError("legacy database lacks the task table")
    if any(s in {"running","judging","uncertain"} for s in info["statuses"]):
        raise ValueError("legacy task execution is not reconciled; migration refused")
    for project in info["projects"]:
        if isinstance(project,str) and Path(project).resolve().is_relative_to(source):
            raise ValueError("legacy task refers to a project inside the state directory; relocation would break its identity")
    if (source/AGENTS).exists():_read_config(source/AGENTS)


def migrate_legacy(root,state,*,confirm=False):
    """Relocate only the known .state directory, with a verified external archive.

    The source lock remains as an inert file; all user data moves to an external
    archive before publication. Existing destination data is never merged.
    """
    root=Path(root).resolve();state=validate_state(root,state)
    old=_legacy(root);source=root/".state"
    problems=[]
    if not old["present"]:problems.append("no known internal .state data")
    elif old.get("problem"):problems.append(old["problem"])
    elif not old["database_exists"]:problems.append("no verified legacy database")
    if state.exists():problems.append("destination already exists; choose a new directory, never merge")
    if not problems:
        try:
            if _lock_held(source):raise ValueError("legacy supervisor is running; stop it before migration")
            if _known_dashboard(source):raise ValueError("legacy dashboard is running; stop it before migration")
            _ensure_source_quiet(source)
            _tree(source)
        except (OSError,ValueError) as exc:problems.append(str(exc))
    preview={"action":"dry-run","source":str(source),"state":str(state),"problems":problems,
             "can_migrate":not problems,"test_archives":_test_archives(root),
             "note":"Stop all supervisor/dashboard/DB users before confirmation; test archives are not moved."}
    if not confirm:return preview
    if problems:raise ValueError("; ".join(problems))
    if _known_dashboard(source):raise ValueError("legacy dashboard is running; stop it before migration")
    if _linked(source/LOCK):raise ValueError("linked daemon lock refused")
    if _linked(source) or source.resolve()!=source:raise ValueError("invalid linked migration source")
    state.parent.mkdir(parents=True,exist_ok=True)
    # Archive sits on the source volume, not inside the portable checkout.
    # Stage lives on the destination volume so publication is a single rename.
    archive=root.parent/(root.name+"-legacy-state-"+_stamp())
    stage=state.parent/("."+state.name+"-migration-"+_stamp())
    moved=[]
    with daemon_lock(source):
        _ensure_source_quiet(source)
        if state.exists():raise ValueError("destination appeared; migration refused")
        original=_tree(source)
        stage.mkdir(exist_ok=False)
        try:
            for name,digest in original.items():
                target=stage/name
                if digest is None:target.mkdir(parents=True,exist_ok=True)
                else:
                    target.parent.mkdir(parents=True,exist_ok=True)
                    shutil.copy2(source/name,target)
            if _tree(stage)!=original or _tree(source)!=original:
                raise ValueError("legacy files changed during copy")
            _read_database(stage/DB,full=True)
            if _tree(stage)!=original or _tree(source)!=original:
                raise ValueError("legacy database changed during verification")
            archive.mkdir(exist_ok=False)
            try:
                for child in list(source.iterdir()):
                    if child.name==LOCK:continue
                    dest=archive/child.name
                    if dest.exists():raise ValueError("archive conflict")
                    child.rename(dest);moved.append((child,dest))
                if _tree(archive)!=original:
                    raise ValueError("archive verification failed")
                if state.exists():raise ValueError("destination appeared; cannot publish")
                stage.rename(state)
            except BaseException:
                # No published destination; restore every successfully moved
                # child by its literal name under the still-held source lock.
                for child,dest in reversed(moved):
                    if dest.exists() and not child.exists():dest.rename(child)
                if archive.exists() and not any(archive.iterdir()):archive.rmdir()
                raise
        finally:
            # No recursive deletion: a failed staging folder remains identifiable
            # outside the checkout for manual review; never remove unknown data.
            pass
    try:result=initialize(root,state)
    except Exception as exc:
        raise RuntimeError(f"state relocated to {state}; archive {archive} preserved; initialization failed: {exc}") from exc
    result.update(action="migrated",backup=str(archive),source=str(source))
    return result


def _atomic_empty(path):
    with tempfile.NamedTemporaryFile("w",encoding="utf-8",dir=path.parent,prefix=".agents-",delete=False) as f:
        temp=Path(f.name);f.write("{}\n");f.flush();os.fsync(f.fileno())
    try:os.replace(temp,path)
    finally:temp.unlink(missing_ok=True)


def reset_config(root,state,*,confirm=False):
    """Archive the exact old agent config and write an empty one; keep all history."""
    state=validate_state(root,state)
    if not confirm:raise ValueError("reset-config requires explicit confirmation")
    if not state.is_dir() or not (state/DB).is_file():
        raise ValueError("state is not initialized; initialize first")
    if _known_dashboard(state):raise ValueError("dashboard is running; stop it before resetting configuration")
    cfg=state/AGENTS
    if _linked(state/LOCK):raise ValueError("linked daemon lock refused")
    with daemon_lock(state):
        _read_database(state/DB)
        with closing(sqlite3.connect(str(state/DB),timeout=3)) as db:
            db.execute("BEGIN IMMEDIATE")
            statuses=[r[0] for r in db.execute("SELECT status FROM tasks")]
            if any(status not in TERMINAL for status in statuses):
                raise ValueError("nonterminal tasks exist; finish or explicitly cancel them before reset")
            if _linked(cfg):raise ValueError("linked config refused")
            backup=None
            if cfg.exists():
                if not cfg.is_file():raise ValueError("invalid config path")
                original=cfg.read_bytes()
                backup_dir=state/"config-backups"
                if _linked(backup_dir):raise ValueError("linked backup directory refused")
                backup_dir.mkdir(exist_ok=True)
                backup=backup_dir/("agents-"+_stamp()+".json")
                with backup.open("xb") as f:
                    f.write(original);f.flush();os.fsync(f.fileno())
                if cfg.read_bytes()!=original:
                    raise ValueError("config changed during reset; original preserved")
            _atomic_empty(cfg)
            db.rollback()
    return {"action":"reset-config","state":str(state),"backup":str(backup) if backup else None,
            "database":str(state/DB),"agents":str(cfg),"note":"Only Agent configuration reset. Task records, logs, boards and platform authorization are unchanged."}


def archive_test_states(root,state,*,confirm=False):
    """Move stopped terminal test fixtures to the external state, with verified backup.

    Keep historical project identities unchanged. Imported terminal board snapshots
    remain readable; archived test fixtures must not be treated as runnable projects.
    """
    root=Path(root).resolve();state=validate_state(root,state)
    target=state/"legacy-test-archives"
    sources=[Path(x["path"]) for x in _test_archives(root)]
    previews=[]
    for source in sources:
        problem=None
        try:
            if source.parent!=root or source.resolve()!=source or _linked(source):raise ValueError("unsafe legacy test path")
            dest=target/source.name
            if not target.resolve().is_relative_to(state) or dest.resolve()!=dest or dest.exists():raise ValueError("archive destination conflict")
            if _known_dashboard(source) or _lock_held(source):raise ValueError("test archive still in use")
            for suffix in ("-wal","-shm","-journal"):
                if (source/(DB+suffix)).exists():raise ValueError("SQLite sidecar present; close users")
            info=_read_database(source/DB,full=True)
            if any(status not in TERMINAL for status in info["statuses"]):raise ValueError("nonterminal test task; do not archive")
            _tree(source)
        except (ValueError,OSError) as exc:problem=str(exc)
        previews.append({"source":str(source),"destination":str(target/source.name),"problem":problem})
    report={"action":"archive-test-states-preview","archives":previews,"can_archive":all(not x["problem"] for x in previews)}
    if not confirm:return report
    if not report["can_archive"]:raise ValueError("test archive precheck failed: "+json.dumps(previews))
    if not sources:return dict(report,action="archived-test-states",moved=[])
    target.mkdir(parents=True,exist_ok=True)
    if _linked(target) or target.resolve()!=target:raise ValueError("linked archive directory")
    backup_root=target/("backup-"+_stamp());backup_root.mkdir(exist_ok=False)
    moved=[]
    try:
        for source in sources:
            dest=target/source.name;backup=backup_root/source.name
            with daemon_lock(source):
                manifest=_tree(source)
                backup.mkdir(exist_ok=False)
                for name,digest in manifest.items():
                    target_file=backup/name
                    if digest is None:target_file.mkdir(parents=True,exist_ok=True)
                    else:
                        target_file.parent.mkdir(parents=True,exist_ok=True)
                        shutil.copy2(source/name,target_file)
                if _tree(backup)!=manifest or _tree(source)!=manifest:raise ValueError("archive backup verification failed")
                _read_database(backup/DB,full=True)
            # Windows cannot rename a directory while its lock handle is open.
            # New live-state commands reject in-tree paths; recheck lock and tree.
            if _lock_held(source) or _known_dashboard(source) or _tree(source)!=manifest or dest.exists():
                raise ValueError("archive changed before move")
            if source.parent!=root or dest.parent!=target or source.resolve()!=source or dest.resolve()!=dest:
                raise ValueError("archive path no longer matches")
            source.rename(dest);moved.append((source,dest))
            if _tree(dest)!=manifest:raise ValueError("archive move verification failed")
            _read_database(dest/DB,full=True)
    except BaseException:
        for source,dest in reversed(moved):
            if not source.exists() and dest.exists():dest.rename(source)
        raise
    return dict(report,action="archived-test-states",backup=str(backup_root),moved=[str(dest) for _,dest in moved])
