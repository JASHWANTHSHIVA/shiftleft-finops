from typing import Any

import boto3

from apps.api.core.config import Settings


def get_s3_client(settings: Settings) -> Any:
    return boto3.client(
        "s3",
        endpoint_url=settings.aws_endpoint_url,
        region_name=settings.aws_default_region,
    )


def get_sqs_client(settings: Settings) -> Any:
    return boto3.client(
        "sqs",
        endpoint_url=settings.aws_endpoint_url,
        region_name=settings.aws_default_region,
    )


def get_queue_url(sqs_client: Any, queue_name: str) -> str:
    response: dict[str, Any] = sqs_client.get_queue_url(QueueName=queue_name)
    return str(response["QueueUrl"])
