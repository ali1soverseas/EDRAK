"""Indexers and retrievers opened from parallel threads share one Chroma client per folder."""

from concurrent.futures import ThreadPoolExecutor

from edrak.rag.chroma_client import get_client
from edrak.rag.indexer import InternalIndexer
from edrak.rag.retriever import InternalRetriever


def test_parallel_opens_share_one_client_and_do_not_race(tmp_path):
    def open_and_write(i):
        indexer = InternalIndexer(persist_dir=tmp_path, collection_name="parallel")
        indexer.collection.upsert(ids=[f"c{i}"], documents=[f"chunk {i}"], metadatas=[{"workspace_id": "w"}])
        retriever = InternalRetriever(persist_dir=tmp_path, collection_name="parallel", min_score=0.0)
        return indexer._client, retriever._client

    with ThreadPoolExecutor(max_workers=8) as pool:
        clients = list(pool.map(open_and_write, range(16)))
    assert {id(c) for pair in clients for c in pair} == {id(get_client(tmp_path))}
    assert InternalIndexer(persist_dir=tmp_path, collection_name="parallel").collection.count() == 16


def test_reset_collection_empties_it(tmp_path):
    indexer = InternalIndexer(persist_dir=tmp_path, collection_name="reset")
    indexer.collection.upsert(ids=["a"], documents=["text"], metadatas=[{"workspace_id": "w"}])
    indexer.reset_collection()
    assert indexer.collection.count() == 0
    assert InternalRetriever(persist_dir=tmp_path, collection_name="reset").collection.count() == 0
