"""One Chroma client per vector-store folder, shared by the whole process.

Opening a PersistentClient sets up Chroma's shared system for that folder. Two threads doing it at
the same moment race inside Chroma ("Could not connect to tenant default_tenant", "'RustBindingsAPI'
object has no attribute 'bindings'"), which failed uploads and silently emptied a run's internal
evidence. Every indexer and retriever takes its client and collections from here instead.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import chromadb
from chromadb.config import Settings as ChromaSettings

_clients: dict[str, Any] = {}
_lock = threading.RLock()


def get_client(persist_dir: Path) -> Any:
    """The process's client for `persist_dir`, opened once."""
    key = str(Path(persist_dir).resolve())
    with _lock:
        client = _clients.get(key)
        if client is None:
            Path(key).mkdir(parents=True, exist_ok=True)
            client = chromadb.PersistentClient(path=key, settings=ChromaSettings(anonymized_telemetry=False))
            _clients[key] = client
        return client


def get_collection(persist_dir: Path, name: str, **kwargs: Any) -> Any:
    """`get_or_create_collection` on the shared client, one caller at a time."""
    with _lock:
        return get_client(persist_dir).get_or_create_collection(name=name, **kwargs)


def reset_collection(persist_dir: Path, name: str, **kwargs: Any) -> Any:
    """Delete the collection if it exists and create it again, one caller at a time."""
    with _lock:
        client = get_client(persist_dir)
        try:
            client.delete_collection(name)
        except Exception:  # noqa: BLE001 - it did not exist
            pass
        return client.get_or_create_collection(name=name, **kwargs)
