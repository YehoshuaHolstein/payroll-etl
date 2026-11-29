import os

from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "mssql+pymssql://sa:CHANGE_ME@localhost:1433/Payroll_API",
)
