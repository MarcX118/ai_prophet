import os
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

temp_dir = tempfile.mkdtemp(prefix="ai-prophet-role-test-")
os.environ["DATA_DIR"] = temp_dir
os.environ["DATABASE_URL"] = f"sqlite:///{temp_dir}/test.db"

import database
from fastapi.testclient import TestClient
from main import app


def main():
    database.init_database()
    individual = database.register_user("test_individual", "password123", "individual")
    reviewer = database.register_user("test_reviewer", "password123", "reviewer")
    admin = database.authenticate_user("admin", "admin123")
    assert individual and reviewer and admin

    with TestClient(app) as client:
        for user in (individual, reviewer):
            token = database.create_session(user["id"])
            response = client.get("/api/dashboard/stats", cookies={"session_token": token})
            assert response.status_code == 403
        token = database.create_session(admin["id"])
        response = client.get("/api/dashboard/stats", cookies={"session_token": token})
        assert response.status_code == 200
    print("dashboard permission tests passed")


if __name__ == "__main__":
    main()
