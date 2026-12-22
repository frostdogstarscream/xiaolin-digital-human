"""Build the standalone M3.1 service. Models and credentials stay on the deployment host."""
from pathlib import Path
import argparse
import hashlib


def build(target):
    here = Path(__file__).resolve().parent
    kb = here.parents[2] / "ai-knowledge"
    target.mkdir(parents=True, exist_ok=False)
    files = list((kb / "src/ai_knowledge").rglob("*.py")) + list((kb / "migrations").glob("*.sql"))
    files.extend([here / "xiaolin_m31.py", here / "deploy_xiaolin_m31.py"])
    manifest = []
    for src in sorted(files):
        name = src.relative_to(here if here in src.parents else kb).as_posix()
        content = src.read_bytes().replace(b"\r\n", b"\n")
        if src.suffix == ".py":
            compile(content, name, "exec")
        dst = target / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(content)
        manifest.append(hashlib.sha256(content).hexdigest() + "  " + name + "\n")
    data = "".join(manifest).encode()
    (target / "SHA256SUMS").write_bytes(data)
    print("M31", len(files), hashlib.sha256(data).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target",type=Path)
    build(parser.parse_args().target)
