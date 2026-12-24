"""Build a new, offline-only Windows x64 test kit. Never overwrite an existing kit."""
import argparse
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import venv
import zipfile


LAB = Path(__file__).resolve().parent
ROOT = LAB.parents[2]
GATEWAY = LAB.parent / "qwen-realtime-v2"
STATIC = ("studio.html", "studio.css", "mark.svg", "studio.js", "stage.js",
          "portrait.js", "fixtures.json")
EXCLUDED = (
    "ai_knowledge.adapters.onnx_local", "ai_knowledge.adapters.postgres", "onnxruntime",
    "tokenizers", "numpy", "torch", "scipy", "pandas", "matplotlib", "cv2", "aiortc", "av",
    "playwright", "tkinter", "IPython", "jupyter", "pytest", "cryptography", "OpenSSL",
    "asyncpg", "sqlalchemy", "boto3", "psutil", "selenium", "pyarrow", "brotli", "zstandard",
    "setuptools", "pip", "PIL", "pydoc", "sphinx", "docutils", "lxml", "bs4", "yaml",
)
GUIDE = """数字人离线工作台 · E 试用包

解压到新的本机目录，保留 _internal 文件夹。双击 AvatarStudio.exe 打开工作台。
只在本机 127.0.0.1 的临时端口运行。工作台使用系统默认浏览器，不需要云端账号、显卡或 Python。
左下角可退出，或者在控制台按 Ctrl+C。关闭网页后无请求 30 分钟，服务自动退出。
试用包未签名，供本机验证，不提供发布或外部访问。不要共享启动链接。

建议先提问“今天几点开放”，比较星图馆和潮汐馆的不同回答。换成受限展厅再试。
编辑角色保存草稿、切换本地版本、回滚。可以点左栏加号新建虚构角色。
在验收演练页启动六步演练。临时演练不修改工作区，不能批准真实环境上线。

限虚构资料。口型为静音固定样本，模型、音色和 Fay 为离线配置或模拟。
默认检索使用本机字符索引和 SQLite。数据存放于当前用户目录下的 .avatar-studio-offline。
升级前请退出进程并保留数据备份。使用 --state 可另行指定空目录。
执行 AvatarStudio.exe --check 可在临时目录运行两次启动和数据读写自检。
"""


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_python(base):
    # Copy only locally installed distributions into an empty isolated builder.
    # Scanning the full developer environment would include unrelated GUI hooks.
    root = base / "builder"
    venv.EnvBuilder(with_pip=False).create(root)
    site = root / "Lib/site-packages"
    versions = {}
    for name in ("aiohttp", "aiosignal", "frozenlist", "attrs", "multidict", "propcache", "yarl",
                 "aiohappyeyeballs", "idna", "typing_extensions", "PyInstaller", "pyinstaller-hooks-contrib",
                 "pefile", "pywin32-ctypes", "altgraph", "packaging", "setuptools"):
        dist = metadata.distribution(name)
        versions[name] = dist.version
        for relative in dist.files or []:
            if relative.is_absolute() or ".." in relative.parts or relative.suffix == ".pyc":
                continue
            src = Path(dist.locate_file(relative))
            if not src.is_file() or src.is_symlink():
                continue
            target = site / relative
            if not target.resolve().is_relative_to(site):
                raise ValueError("Invalid dependency path")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)
    (base / "build-versions.json").write_text(json.dumps(versions, indent=2), encoding="utf-8")
    return root / "Scripts/python.exe"


def build(directory):
    if os.name != "nt" or sys.maxsize <= 2**32:
        raise RuntimeError("This rehearsal kit targets Windows x64")
    base = directory.resolve()
    base.mkdir(exist_ok=False, parents=True)
    stage = base / "bin"
    cmd = [str(build_python(base)), "-I", "-B", "-m", "PyInstaller", "--name", "AvatarStudio", "--noupx",
           "--console", "--onedir", "--log-level", "WARN", "--distpath", str(stage),
           "--workpath", str(base / "build"), "--specpath", str(base),
           "--paths", str(GATEWAY), "--paths", str(ROOT / "ai-knowledge/src")]
    for name in EXCLUDED:
        cmd.extend(("--exclude-module", name))
    assets = [LAB / f for f in STATIC] + [ROOT / "docs/avatar-lab-pose.json"]
    for path in assets:
        cmd.extend(("--add-data", str(path) + os.pathsep + "."))
    env = dict(os.environ, PYINSTALLER_CONFIG_DIR=str(base / "cache"), PYTHONDONTWRITEBYTECODE="1")
    for key in ("PYTHONPATH", "PYTHONHOME", "CONDA_PREFIX", "VIRTUAL_ENV"):
        env.pop(key, None)
    subprocess.run([*cmd, str(LAB / "web_host.py")], cwd=base, env=env, check=True)
    folder = stage / "AvatarStudio"
    binary = folder / "AvatarStudio.exe"
    for path in assets:
        if digest(folder / "_internal" / path.name) != digest(path):
            raise RuntimeError("Asset mismatch")
    for item in folder.rglob("*"):
        if item.suffix.lower() in {".db", ".sqlite", ".sqlite3", ".pem", ".key", ".pcap", ".pcm",
                                  ".wav", ".mp3", ".onnx", ".pth", ".log", ".env", ".yaml", ".jsonl"}:
            raise RuntimeError("Unexpected bundled resource: " + item.name)
    subprocess.run([str(binary), "--check"], cwd=folder, timeout=120, check=True)
    (folder / "使用说明.txt").write_text(GUIDE, encoding="utf-8-sig")
    manifest = {p.relative_to(folder).as_posix(): digest(p)
                for p in sorted(folder.rglob("*")) if p.is_file()}
    (folder / "SHA256.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
    dest = base / "AvatarStudio-offline.zip"
    with zipfile.ZipFile(dest, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for file in sorted(folder.rglob("*")):
            if file.is_file():
                archive.write(file, file.relative_to(stage).as_posix())
    print(len(manifest), "files", dest.stat().st_size, "bytes", digest(dest))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("new_folder", type=Path)
    build(parser.parse_args().new_folder)
