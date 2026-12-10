import os

from pymongo import MongoClient
from redis import Redis
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

engine = create_engine(os.environ["DEMO_DATABASE_URL"], pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine)

cache = Redis.from_url(os.environ.get("DEMO_REDIS_URL", "redis://localhost:6379/0"))

mongo = MongoClient(os.environ["DEMO_MONGO_URL"])
events_db = mongo.get_database("demo_shop")
activity = events_db["activity_events"]


def get_session():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
