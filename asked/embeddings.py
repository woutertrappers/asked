"""Optional embedding route (pip install "asked[embeddings]", [embeddings] enabled = true).

A local model (model2vec) turns a question into a vector; earlier questions with a close vector
match, also in another language. The vectors live in the match index, per laptop, never synced.

Loading the default model takes about 10 s (500 MB on disk, ~2 GB in memory), too slow for a hook,
so a small server keeps it in memory: started on demand, on a unix socket only you can reach,
gone after `idle_minutes` without questions. While it starts, the route is simply skipped.

The hooks and the server never use the network. `asked index` fetches the model, once.
"""
from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import store

MAX_REQUEST = 8_000_000
RETRY_AFTER = 3600   # seconds after a failed start


def enabled(cfg: dict) -> bool:
    return bool(cfg["embeddings"]["enabled"])


def load(cfg: dict, offline: bool = True):
    """-> encode(texts) -> list of normalised float32 vectors as bytes."""
    if offline:
        os.environ["HF_HUB_OFFLINE"] = "1"
    try:
        import numpy as np
        from model2vec import StaticModel
    except ImportError:
        raise ImportError('[embeddings] needs: pip install "asked[embeddings]"') from None
    model = StaticModel.from_pretrained(cfg["embeddings"]["model"])

    def encode(texts: list[str]) -> list[bytes]:
        v = np.asarray(model.encode(texts), dtype=np.float32)
        v /= np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)
        return [row.tobytes() for row in v]

    return encode


def socket_path(cfg: dict) -> Path:
    """In a directory only this user can use (the path of a unix socket must be short)."""
    base = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()) / f"asked-{os.getuid()}"
    base.mkdir(mode=0o700, exist_ok=True)
    st = base.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise RuntimeError(f"{base} is not a private directory of this user")
    key = f"{store.data_dir(cfg)}|{cfg['embeddings']['model']}"
    return base / f"embed-{hashlib.sha256(key.encode()).hexdigest()[:12]}.sock"


def _failed_marker(cfg: dict) -> Path:
    return store.state_dir(cfg) / "embed-failed"


def start_server(cfg: dict) -> None:
    marker = _failed_marker(cfg)
    if marker.exists() and time.time() - marker.stat().st_mtime < RETRY_AFTER:
        return
    subprocess.Popen([sys.executable, "-m", "asked.embeddings"], start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def encode(cfg: dict, texts: list[str], timeout: float = 0.5) -> list[bytes] | None:
    """Vectors from the server; None (and the server started) when it does not answer in time."""
    path = socket_path(cfg)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(str(path))
            s.sendall(json.dumps({"texts": texts}).encode() + b"\n")
            with s.makefile("rb") as f:
                return [base64.b64decode(v) for v in json.loads(f.readline())["vectors"]]
    except (FileNotFoundError, ConnectionRefusedError):
        start_server(cfg)
    except (OSError, ValueError, KeyError):   # busy or still loading
        pass
    return None


def serve(cfg: dict, encoder=None) -> None:
    """One server per model and data_dir; returns after idle_minutes without a question."""
    path = socket_path(cfg)
    with open(f"{path}.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return   # already running
        try:
            encoder = encoder or load(cfg)
        except Exception as e:  # noqa: BLE001
            marker = _failed_marker(cfg)
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(f"{e}\nRun `asked index` once: it fetches the model.\n")
            return
        _failed_marker(cfg).unlink(missing_ok=True)
        path.unlink(missing_ok=True)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            server.bind(str(path))
            server.listen(8)
            server.settimeout(cfg["embeddings"]["idle_minutes"] * 60)
            try:
                while True:
                    conn, _ = server.accept()
                    with conn:
                        conn.settimeout(10)
                        try:
                            with conn.makefile("rb") as f:
                                texts = json.loads(f.readline(MAX_REQUEST))["texts"]
                            vectors = [base64.b64encode(v).decode() for v in encoder(texts)]
                            conn.sendall(json.dumps({"vectors": vectors}).encode() + b"\n")
                        except (OSError, ValueError, KeyError, TypeError):
                            continue
            except TimeoutError:
                pass
            finally:
                path.unlink(missing_ok=True)


def backfill(index, encoder, batch: int = 500, batches: int | None = None) -> int:
    """Give entries without a vector one. `encoder` returns None to stop."""
    done = n = 0
    while batches is None or n < batches:
        missing = index.without_vector(batch)
        if not missing:
            break
        vectors = encoder([text for _, text in missing])
        if vectors is None:
            break
        index.set_vectors([(i, v) for (i, _), v in zip(missing, vectors)])
        done += len(missing)
        n += 1
    return done


if __name__ == "__main__":
    from . import config
    os.umask(0o077)
    serve(config.load())
