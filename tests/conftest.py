import pytest

from app.bulk import get_bulk_loader
from app.main import app, get_inserter


@pytest.fixture(autouse=True)
def _default_loader_for_tests():
    """A LOAD_METHOD in your .env must not make the tests touch SQL Server."""
    app.dependency_overrides[get_bulk_loader] = lambda: None
    app.dependency_overrides[get_inserter] = lambda: None
    yield
    app.dependency_overrides.clear()
