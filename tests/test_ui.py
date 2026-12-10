from conftest import ADMIN_KEY, UPSTREAM_KEY


def test_ui_is_one_page_with_no_secret_in_it(client):
    response = client.get("/ui")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"
    for secret in (ADMIN_KEY, UPSTREAM_KEY, "pgk_live_"):
        assert secret not in response.text


def test_ui_keeps_the_key_out_of_storage_and_urls(client):
    page = client.get("/ui").text
    for forbidden in ("localStorage", "sessionStorage", "document.cookie", "?key=", "innerHTML"):
        assert forbidden not in page


def test_root_redirects_to_ui(client):
    response = client.get("/", follow_redirects=False)
    assert response.status_code in (302, 307)
    assert response.headers["location"] == "/ui"


def test_docs_still_served(client):
    assert client.get("/docs").status_code == 200
    paths = client.get("/openapi.json").json()["paths"]
    assert "/ui" not in paths and "/" not in paths
