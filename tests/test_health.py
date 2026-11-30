def test_health_reports_ok(client):
    body = client.get("/api/health").json()
    assert body["status"] == "ok" and body["database"] == "ok"


def test_docs_are_served(client):
    assert client.get("/api/docs").status_code == 200
