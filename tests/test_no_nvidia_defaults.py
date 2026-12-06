"""Any company, not only NVIDIA: the NVIDIA demo sources stay with the NVIDIA workspace."""

import json
from pathlib import Path

import pytest

from edrak.api import analysis_service
from edrak.api.schemas import AnalysisForm
from edrak.connectors import tri_modal_retriever as trm
from edrak.contracts.request import RESTAPIConfig
from edrak.core.profiles import get_company_profile

MOCK_SPEC = Path(__file__).resolve().parents[1] / "mock_services" / "nvidia" / "nvidia_openapi_spec.json"


def company(name):
    return {
        "name": name, "aliases": [], "industries": [], "industry": None, "industry_other": None, "description": "",
        "offerings": [], "target_customer_groups": [], "target_customers": "", "goals": [], "markets": [],
        "website": "", "links": [], "competitors": [],
    }


def request_for(name, goal="Where should we grow next year?"):
    request, _ = analysis_service.build_request(
        request_id="r1", form=AnalysisForm(goal=goal), company=company(name), workspace_id="ws-1",
    )
    return request.company_profile


@pytest.mark.parametrize("name,goal", [
    ("Nile Harvest Foods", "Where should we grow next year?"),
    ("", "Where should we grow next year?"),  # an unnamed company used to get NVIDIA's data
    ("Nile Harvest Foods", "How does the Blackwell launch affect us?"),  # a goal naming an NVIDIA product too
])
def test_another_company_never_gets_nvidias_mock_database_or_api(name, goal):
    profile = request_for(name, goal)
    assert profile.db_config is None and profile.api_config is None


def test_the_nvidia_workspace_keeps_its_demo_sources():
    if not (MOCK_SPEC.parent / "nvidia_enterprise.db").exists():
        pytest.skip("the NVIDIA mock database is not in this checkout")
    profile = request_for("NVIDIA")
    assert profile.db_config.db_id == "nvidia_enterprise_db"


def test_an_unknown_company_gets_a_profile_of_its_own_not_nvidias():
    profile = get_company_profile("Nile Harvest Foods")
    assert profile.name == "Nile Harvest Foods" and not profile.products and profile.db_config is None


def test_a_failing_api_of_another_company_gives_no_evidence_instead_of_nvidias(monkeypatch):
    if not MOCK_SPEC.exists():
        pytest.skip("the NVIDIA mock spec is not in this checkout")
    spec = json.loads(MOCK_SPEC.read_text(encoding="utf-8"))
    used_mock = []

    class Executor:
        def __init__(self, base_url, auth_headers=None, app=None):
            self.app = app

        def execute_endpoint_sync(self, **_k):
            if self.app is not None:
                used_mock.append(True)
                return {"from": "nvidia mock"}
            raise ConnectionError("their API is down")

    monkeypatch.setattr(trm, "SecureAPIExecutor", Executor)
    config = RESTAPIConfig(api_id="acme_ops_api", base_url="http://127.0.0.1:9", openapi_spec_inline=spec)
    evidence = trm.run_dynamic_api_pipeline(config, ["deals pricing"], "pricing of deals")
    assert evidence == [] and used_mock == []
