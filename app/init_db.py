"""Run once:  python -m app.init_db"""
from .db import get_engine, init_db

if __name__ == "__main__":
    init_db(get_engine())
    print("Tables created (or already present).")
