"""CPU-only inference. Model folders are provisioned offline, no auto-download."""
from hashlib import sha256
from pathlib import Path
import sys

if sys.platform == "win32":
    # Anaconda may bundle an older C++ runtime. Load the system copy in this process only.
    import ctypes
    _runtime = ctypes.WinDLL("msvcp140.dll", winmode=0x800)

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from .postgres import VectorSpace

BGE = "bge-small-zh-v1.5"
E5 = "multilingual-e5-small"
CROSS = "bge-reranker-base"


class LocalModel:
    def __init__(self, root, model=BGE, threads=1):
        if model not in {BGE, E5, CROSS}:
            raise ValueError("Unsupported model")
        directory = Path(root)/model
        tokenizer = directory/"tokenizer.json"
        weights = directory/"model_quantized.onnx"
        self.model = model
        self.tokens = Tokenizer.from_file(str(tokenizer))
        self.tokens.enable_truncation(max_length=512)
        config = ort.SessionOptions()
        config.intra_op_num_threads = threads
        config.inter_op_num_threads = 1
        config.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self.session = ort.InferenceSession(str(weights), config, providers=["CPUExecutionProvider"])
        self.inputs = {i.name for i in self.session.get_inputs()}
        h = sha256(tokenizer.read_bytes())
        with weights.open("rb") as f:
            while buf := f.read(1 << 20):
                h.update(buf)
        self.revision = h.hexdigest()
        if model != CROSS:
            self.space = VectorSpace(model+"-"+self.revision[:12], "Xenova/"+model, self.revision,
                512 if model == BGE else 384, "l2",
                "title-body-cls-v1" if model == BGE else "passage-title-body-mean-v1",
                "为这个句子生成表示以用于检索相关文章：" if model == BGE else "query: ")

    def _run(self, text, pair=None):
        seq = self.tokens.encode(text, pair)
        values = dict(input_ids=seq.ids, attention_mask=seq.attention_mask, token_type_ids=seq.type_ids)
        return self.session.run(None, {k: np.asarray([values[k]],dtype=np.int64) for k in self.inputs})[0][0]

    def embed(self, text, *, query=True):
        prefix = self.space.query_instruction if query else ("passage: " if self.model == E5 else "")
        states = self._run(prefix+text)
        vec = states[0] if self.model == BGE else states.mean(axis=0)
        if vec.shape != (self.space.dimensions,) or not np.isfinite(vec).all() or not vec.any():
            raise ValueError("Invalid model output")
        return (vec / np.linalg.norm(vec)).tolist()

    def score(self, query, text):
        if self.model != CROSS:
            raise ValueError("A cross encoder is required")
        score = float(self._run(query, text).item())
        if not np.isfinite(score):
            raise ValueError("Invalid relevance")
        return score
