import requests
import pytest
import os
from pathlib import Path
BASE = os.environ.get("API_BASE_URL", "http://127.0.0.1:8000").rstrip("/")

# The backend's API_TOKEN, from the real environment (os.environ) or from the
# .env file at the repo root.
TOKEN_NAME = "API_TOKEN"


def _load_dotenv():
    """Parse the nearest .env walking up from this file. Returns a dict.

    Deliberately dependency-free (no python-dotenv): handles KEY=VALUE lines,
    skips blanks/comments, strips surrounding quotes and an optional `export`.
    """
    values = {}
    for parent in Path(__file__).resolve().parents:
        env_path = parent / ".env"
        if env_path.is_file():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[len("export "):]
                key, _, val = line.partition("=")
                values[key.strip()] = val.strip().strip("'").strip('"')
            break
    return values


def _resolve_token():
    """Return the API token from os.environ first, then .env. None if absent."""
    return os.environ.get(TOKEN_NAME) or _load_dotenv().get(TOKEN_NAME) or None

def test_heatlh_returns_200():
    assert requests.get(f"{BASE}/health").status_code == 200
    
def test_requires_auth_returns_401():
    assert requests.get(f"{BASE}/api/applications").status_code == 401
    
TestAuthHead = {
    "Authorization": "Bearer definitely_not_valid"
}

def test_bad_token_returns_401():
    assert requests.get(f"{BASE}/api/applications", headers=TestAuthHead).status_code == 401
    
@pytest.fixture(scope="module")
def auth_headers():
    token = _resolve_token()
    if not token:
        pytest.skip("no API token in os.environ or .env (API_TOKEN)")
    return {"Authorization": f"Bearer {token}"}

def test_list_applications_returns_200(auth_headers):
    r = requests.get(f"{BASE}/api/applications/", headers=auth_headers)
    assert r.status_code == 200

def test_dashboard_stats_returns_200(auth_headers):
    assert requests.get(f"{BASE}/api/dashboard/stats", headers=auth_headers).status_code == 200
    
@pytest.fixture(scope="module")
def auth_session(auth_headers):
    s = requests.Session()
    s.headers.update(auth_headers)
    yield s
    s.close()
    
def test_session_lists_applications(auth_session):
    assert auth_session.get(f"{BASE}/api/applications/").status_code == 200
    
def test_session_resuses_auth_across_calls(auth_session):
    assert auth_session.get(f"{BASE}/api/applications/").status_code == 200
    assert auth_session.get(f"{BASE}/api/dashboard/stats").status_code == 200
    
@pytest.mark.parametrize("endpoints", ["/api/applications/", "/api/dashboard/stats", "/api/applications/openclaw-status"])
def test_protected_routes_require_401(endpoints):
    assert requests.get(f"{BASE}{endpoints}").status_code == 401
    
@pytest.mark.parametrize("endpoints", ["/api/applications/", "/api/dashboard/stats", "/api/applications/openclaw-status"])
def test_protected_routes_with_auth_200(auth_session, endpoints):
    assert auth_session.get(f"{BASE}{endpoints}").status_code == 200
    
def test_missing_application_returns_404(auth_session):
    assert auth_session.get(f"{BASE}/api/applications/whateverthisis").status_code == 404
    
def test_search_too_short_returns_422(auth_session):
    assert auth_session.get(f"{BASE}/api/applications/search?q=a").status_code == 422
    
def test_search_valid_query(auth_session):
    assert auth_session.get(f"{BASE}/api/applications/search?q=hello").status_code == 200
    
def test_list_returns_a_json_list(auth_session):
    data = auth_session.get(f"{BASE}/api/applications/")
    assert isinstance(data.json(), list)
    
def test_application_item_schema(auth_session):
    data = auth_session.get(f"{BASE}/api/applications/").json()
    if data:
        item = data[0]
        assert {"job_id", "company", "role", "status", "fit_score"} <= set(item)
        assert isinstance(item["job_id"], str)
        assert isinstance(item["status"], str)
        assert isinstance(item["starred"], bool)

def test_dashboard_stats_schema(auth_session):
    data = auth_session.get(f"{BASE}/api/dashboard/stats").json()
    if data:
        assert {"total", "status_counts", "response_rate", "interview_rate", "offer_rate", "response_count"} <= set(data)
        
def test_health_body_is_ok():
    assert requests.get(f"{BASE}/health").json() == {"status": "ok"}
