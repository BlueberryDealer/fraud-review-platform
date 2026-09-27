"""Claude on Amazon Bedrock behind the agent's complete(body) interface.

Requests are signed with the task's IAM role; no API key exists. The request body
is the agent's Messages API body, adapted for Bedrock: the model is chosen by the
model or inference profile ID rather than a body field, and Bedrock's Anthropic
version replaces the HTTP header used by the direct API.
"""

import json

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from investigation_tools import require

BEDROCK_VERSION = "bedrock-2023-05-31"
FAMILY = "anthropic.claude-sonnet-5"
MAX_RESPONSE_BYTES = 2_000_000


class BedrockClient:
    route = "amazon_bedrock"

    def __init__(self, model_id, region, timeout=90, beta=(), runtime=None):
        require(isinstance(model_id, str) and FAMILY in model_id,
                "BEDROCK_MODEL_ID must name Claude Sonnet 5 or an inference profile for it.")
        require(isinstance(region, str) and region, "A Bedrock region is required.")
        require(type(timeout) is int and 10 <= timeout <= 300, "Bedrock timeout must be 10 to 300 seconds.")
        self.model_id, self.beta = model_id, tuple(beta)
        self.runtime = runtime or boto3.client(
            "bedrock-runtime", region_name=region,
            config=Config(connect_timeout=10, read_timeout=timeout,
                          retries={"total_max_attempts": 1, "mode": "standard"}))

    def complete(self, body):
        requested = body.get("model")
        payload = {key: value for key, value in body.items() if key not in ("model", "stream")}
        payload["anthropic_version"] = BEDROCK_VERSION
        if self.beta:
            payload["anthropic_beta"] = list(self.beta)
        try:
            response = self.runtime.invoke_model(modelId=self.model_id, body=json.dumps(payload),
                                                 contentType="application/json", accept="application/json")
            raw = response["body"].read(MAX_RESPONSE_BYTES + 1)
        except ClientError as failure:
            detail = failure.response.get("Error", {})
            raise RuntimeError(f"Bedrock {detail.get('Code', 'error')}: {str(detail.get('Message', ''))[:300]}; "
                               "no automatic retry.") from None
        except BotoCoreError as failure:
            raise RuntimeError(f"Bedrock request failed ({type(failure).__name__}); no automatic retry.") from None
        require(len(raw) <= MAX_RESPONSE_BYTES, "Bedrock response exceeds the size limit.")
        result = json.loads(raw.decode("utf-8"))
        require(isinstance(result, dict), "Expected a JSON object from Bedrock.")
        returned = result.get("model")
        require(returned is None or "claude-sonnet-5" in str(returned), "Bedrock reported a different model.")
        # The agent compares the returned model with the one requested. Bedrock routes by
        # the ID above and may report a dated name or none, so the reported value is kept
        # for the trace and the requested name is restored only after the check above.
        result["bedrock_model_id"] = self.model_id
        result["bedrock_reported_model"] = returned
        result["model"] = requested
        return result
