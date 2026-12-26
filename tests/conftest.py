import pytest
import app.db as db

@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    db_file = tmp_path / "test_ndr.db"
    monkeypatch.setattr(db, "DB_PATH", db_file, raising=False)
    db.init_db()
