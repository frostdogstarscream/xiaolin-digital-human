"""Download only pinned public ONNX weights and tokenizer data. Never execute model code."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import hashlib
import requests

ROOT = Path(__file__).resolve().parents[2]/"output"/"knowledge-m3-local"/"models"
MODELS = {
    "bge-small-zh-v1.5": "75c43b069aac4d136ba6bc1122f995fedcfd2781",
    "multilingual-e5-small": "761b726dd34fb83930e26aab4e9ac3899aa1fa78",
    "bge-reranker-base": "280bcc27a84e0b898c251e06fddb25171bd9b101",
}

def get(task):
    model, name = task
    version = MODELS[model]
    dest = ROOT/model/Path(name).name
    dest.parent.mkdir(parents=True,exist_ok=True)
    for host in ["huggingface.co", "hf-mirror.com", "huggingface.co"]:
        try:
            meta = requests.get(f"https://huggingface.co/api/models/Xenova/{model}/revision/{version}?blobs=true",timeout=30)
            meta.raise_for_status()
            info = next(i for i in meta.json()["siblings"] if i["rfilename"] == name)
            tmp = dest.with_suffix(".part")
            if not dest.exists():
                with requests.get(f"https://{host}/Xenova/{model}/resolve/{version}/{name}",stream=True,timeout=60) as r:
                    r.raise_for_status()
                    with tmp.open("wb") as f:
                        for data in r.iter_content(262144):
                            f.write(data)
            data = (dest if dest.exists() else tmp).read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            if "lfs" in info:
                valid = digest == info["lfs"]["sha256"]
            else:
                valid = hashlib.sha1(f"blob {len(data)}\0".encode()+data).hexdigest() == info["blobId"]
            if not valid:
                raise ValueError("Incorrect artifact")
            if not dest.exists():
                tmp.replace(dest)
            print(model,name,len(data),digest,flush=True)
            return
        except Exception as exc:
            print(model,name,host,type(exc).__name__,getattr(getattr(exc,"response",None),"status_code",None),flush=True)
    raise RuntimeError(model+" "+name)

if __name__=="__main__":
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(get,[(m,f) for m in MODELS for f in ("tokenizer.json","onnx/model_quantized.onnx")]))
