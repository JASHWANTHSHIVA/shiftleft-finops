from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    mongo_uri: str = "mongodb://localhost:27017"
    aws_endpoint_url: str = "http://localhost:4566"
    aws_default_region: str = "us-east-1"
    s3_raw_bucket: str = "finops-focus-raw"
    sqs_ingest_queue: str = "finops-ingest-queue"
    duckdb_memory_limit: str = "256MB"
    duckdb_threads: int = 2
    llm_model: str = "google:gemini-4-hydrogen"
    agent_request_limit: int = 8


def get_settings() -> Settings:
    return Settings()
