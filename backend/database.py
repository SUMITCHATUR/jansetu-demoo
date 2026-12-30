import os

from sqlalchemy import create_engine, URL
from sqlalchemy.orm import sessionmaker, DeclarativeBase

from environment import load_application_environment
from execution_modes import JUDGING_DB_NAME, JUDGING_MODE, execution_mode


DEMO_MODE = load_application_environment()


# Read database credentials
DB_USER = os.getenv("DB_USER")
DB_PASSWORD = os.getenv("DB_PASSWORD")
DB_HOST = os.getenv("DB_HOST", "localhost")
DB_PORT = os.getenv("DB_PORT", "5432")
DB_NAME = os.getenv("DB_NAME")

if execution_mode() == JUDGING_MODE:
    if DB_NAME != JUDGING_DB_NAME:
        raise RuntimeError(
            "Judging database guard rejected a non-judging target; expected DB_NAME=jansetu_judging."
        )
elif DEMO_MODE and DB_NAME != "jansetu_demo":
    raise RuntimeError(
        "Demo database guard rejected a non-demo target; expected DB_NAME=jansetu_demo."
    )


# Validate environment variables
required = {
    "DB_USER": DB_USER,
    "DB_PASSWORD": DB_PASSWORD,
    "DB_NAME": DB_NAME
}

missing = [key for key, value in required.items() if not value]

if missing:
    raise RuntimeError(
        f"Missing database settings in .env: {', '.join(missing)}"
    )


# Safely create PostgreSQL connection URL
DATABASE_URL = URL.create(
    drivername="postgresql+psycopg",
    username=DB_USER,
    password=DB_PASSWORD,
    host=DB_HOST,
    port=int(DB_PORT),
    database=DB_NAME
)


# Create database engine
engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True
)


# Create database session
SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine
)


# Base class for database models
class Base(DeclarativeBase):
    pass


# Database dependency
def get_db():
    db = SessionLocal()

    try:
        yield db
    finally:
        db.close()