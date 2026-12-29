"""Provision the local DSH bridge; no DSH accounts or private app records are read."""
import argparse
import json
import os
import pathlib
import secrets
import socket
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent

def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".as-dsh-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)

def provision(path, projects, enable):
    paths = [str(pathlib.Path(p).resolve(strict=True)) for p in projects]
    if any(not pathlib.Path(p).is_dir() or pathlib.Path(p).parent == pathlib.Path(p) for p in paths):
        raise ValueError("select an existing specific project directory, not a volume root")
    if path.exists():
        config = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(config.get("token"), str) or len(config["token"]) < 32 or type(config.get("port")) is not int:
            raise ValueError("invalid existing config; no changes")
    else:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        config = {"port": port, "token": secrets.token_urlsafe(48),
                  "allowedProjects": [], "promptEnabled": False, "timeoutMs": 1800000}
    config["allowedProjects"] = list(dict.fromkeys(config["allowedProjects"] + paths))
    if enable:
        config["promptEnabled"] = True
    write_json(path, config)
    return config

def register(state, config_path):
    path = state / "agents.json"
    profiles = json.loads(path.read_text(encoding="utf-8-sig"))
    profile = {"type": "acp", "command": [sys.executable, "-B", str(HERE / "acp_bridge.py"),
                "--config", str(config_path)], "timeout": 1805,
               "initialize_timeout": 40, "session_timeout": 40}
    if "dsh-native" in profiles and profiles["dsh-native"] != profile:
        raise ValueError("dsh-native is already configured differently; preserve it and review")
    profiles["dsh-native"] = profile
    write_json(path, profiles)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", action="append", required=True, help="explicitly authorized exact project directory; repeat as necessary")
    parser.add_argument("--enable-prompts", action="store_true", help="explicitly opt in to native model execution")
    parser.add_argument("--config", type=pathlib.Path, default=pathlib.Path.home()/".agent-supervisor"/"dsh-native.json")
    parser.add_argument("--register-state", type=pathlib.Path, help="after verification, register the separate dsh-native profile in initialized AS state")
    args = parser.parse_args()
    config_path = args.config.resolve()
    config = provision(config_path, args.project, args.enable_prompts)
    if args.register_state:
        register(args.register_state.resolve(), config_path)
    print("Local setup ready. Authorized project count:", len(config["allowedProjects"]),
          "native model prompts enabled:", config["promptEnabled"])
    print("Reload the DSH plugin, then verify the native bridge. No account API key required.")

if __name__ == "__main__":
    main()
