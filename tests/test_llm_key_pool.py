"""The NVIDIA key pool: which keys a call may use, and how calls spread over them."""

import threading

import pytest

from edrak.core import llm
from edrak.core.key_pool import KeyPool


@pytest.fixture
def nvidia_env(monkeypatch):
    for name in ("NVIDIA_API_KEY", "NVIDIA_API_KEY_POOL", "LLM_API_KEY", "NVIDIA_API_KEY_COMPETITOR",
                 "NVIDIA_API_KEY_COMPETITOR_BACKUP"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(llm.settings, "NVIDIA_API_KEY", None, raising=False)
    monkeypatch.setattr(llm.settings, "NVIDIA_API_KEY_POOL", None, raising=False)
    monkeypatch.setattr(llm.settings, "LLM_API_KEY", None, raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "nvidia")
    return monkeypatch


def test_pool_is_primary_plus_extra_keys_without_duplicates(nvidia_env):
    nvidia_env.setenv("NVIDIA_API_KEY", "k1")
    nvidia_env.setenv("NVIDIA_API_KEY_POOL", "k2, k3,k1,,k4")
    assert llm.provider_api_keys("nvidia", "market") == ["k1", "k2", "k3", "k4"]


def test_single_key_setup_is_unchanged(nvidia_env):
    nvidia_env.setenv("NVIDIA_API_KEY", "k1")
    assert llm.provider_api_keys("nvidia") == ["k1"]
    chat = llm.get_chat_model(agent="market")
    assert chat._edrak_pool is None


def test_agent_with_its_own_key_does_not_join_the_pool(nvidia_env):
    nvidia_env.setenv("NVIDIA_API_KEY", "k1")
    nvidia_env.setenv("NVIDIA_API_KEY_POOL", "k2,k3")
    nvidia_env.setenv("NVIDIA_API_KEY_COMPETITOR", "own")
    assert llm.provider_api_keys("nvidia", "competitor") == ["own"]


def test_chat_model_gets_a_shared_pool(nvidia_env):
    nvidia_env.setenv("NVIDIA_API_KEY", "k1")
    nvidia_env.setenv("NVIDIA_API_KEY_POOL", "k2,k3")
    a = llm.get_chat_model(agent="market")
    b = llm.get_chat_model(agent="cross_signal")
    assert a._edrak_pool is b._edrak_pool
    assert len(a._edrak_pool) == 3


def test_concurrent_leases_spread_over_every_key():
    pool = KeyPool(["a", "b", "c"])
    held, release = [], threading.Event()
    lock = threading.Lock()

    def call():
        with pool.lease() as (_index, key):
            with lock:
                held.append(key)
            release.wait(1)

    threads = [threading.Thread(target=call) for _ in range(6)]
    for t in threads:
        t.start()
    while len(held) < 6:
        pass
    release.set()
    for t in threads:
        t.join()
    assert sorted(held) == ["a", "a", "b", "b", "c", "c"]


def test_rate_limited_key_is_skipped_while_cooling_down():
    pool = KeyPool(["a", "b"])
    pool.cool_down(0, seconds=60)
    for _ in range(3):
        with pool.lease() as (_index, key):
            assert key == "b"


def test_a_429_retries_on_another_key(nvidia_env):
    nvidia_env.setenv("NVIDIA_API_KEY", "k1")
    nvidia_env.setenv("NVIDIA_API_KEY_POOL", "k2")
    chat = llm.get_chat_model(agent="market")
    chat._edrak_pool = KeyPool(["k1", "k2"])  # a fresh pool, unaffected by other tests
    used = []

    class RateLimited(Exception):
        status_code = 429

    class Fake:
        def __init__(self, key):
            self.key = key

        def invoke(self, value, cfg, **kwargs):
            used.append(self.key)
            if self.key == "k1":
                raise RateLimited()
            return "ok"

    chat._edrak_delegates = {"k1": Fake("k1"), "k2": Fake("k2")}
    assert chat._pooled_invoke("hi", None) == "ok"
    assert used == ["k1", "k2"]
