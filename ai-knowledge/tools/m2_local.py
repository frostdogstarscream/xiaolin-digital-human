"""Local lab only. No remote hosts, no production configuration or destructive reset."""
import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import time

ROOT = Path(__file__).resolve().parents[2] / "output" / "knowledge-m2-local"
NAME = "digital-human-m2-01a29d0a"
CONFIG = ROOT / "local.json"


def docker(*args, **opts):
    return subprocess.check_output(["docker", "--context", "desktop-linux", *args],
                                   text=True, **opts).strip()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["start","stop","status"])
    action = parser.parse_args().action
    endpoint = docker("context","inspect","desktop-linux","--format","{{.Endpoints.docker.Host}}")
    if not endpoint.startswith("npipe:"):
        raise RuntimeError("Local Docker Desktop required")
    ROOT.mkdir(parents=True,exist_ok=True)
    if not CONFIG.exists():
        if action != "start":
            raise RuntimeError("Missing local lab")
        if docker("ps","-aq","--filter","name=^/"+NAME+"$") or NAME in docker("volume","ls","-q").splitlines():
            raise RuntimeError("Refusing an existing resource")
        credentials = {key:secrets.token_urlsafe(32) for key in ("postgres","m2_app","m2_editor")}
        image = docker("image","inspect","pgvector/pgvector:pg16","--format","{{.Id}}")
        cid = docker("run","--pull=never","-d","--name",NAME,
                     "--cpus=2","--memory=1g","--restart=no",
                     "-p","127.0.0.1::5432","-v",NAME+":/var/lib/postgresql/data",
                     "-e","POSTGRES_PASSWORD","-e","POSTGRES_DB=m2",image,
                     env=dict(os.environ,POSTGRES_PASSWORD=credentials["postgres"]))
        CONFIG.write_text(json.dumps(dict(cid=cid,keys=credentials)),encoding="utf8")
    state = json.loads(CONFIG.read_text(encoding="utf8"))
    if docker("inspect",NAME,"--format","{{.Id}}") != state["cid"]:
        raise RuntimeError("Unexpected container")
    if action == "stop":
        docker("stop",NAME)
        print("Stopped; volume retained")
        return
    if action == "start" and docker("inspect",NAME,"--format","{{.State.Running}}") != "true":
        docker("start",NAME)
    for _ in range(40):
        try:
            if "accepting connections" in docker("exec",NAME,"pg_isready","-h","127.0.0.1","-d","m2","-U","postgres"):
                break
        except subprocess.CalledProcessError:
            pass
        time.sleep(.5)
    else:
        raise TimeoutError("Local PostgreSQL not ready")
    address = docker("port",NAME,"5432/tcp")
    if not address.startswith("127.0.0.1:"):
        raise RuntimeError("Unexpected binding")
    state["port"] = int(address.split(":")[1])
    CONFIG.write_text(json.dumps(state),encoding="utf8")
    print(NAME,address,docker("exec",NAME,"postgres","--version"))


if __name__ == "__main__":
    main()
