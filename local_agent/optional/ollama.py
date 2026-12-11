"""Optional loopback-only client. No SDK, proxies, redirects, model pulls or telemetry."""
import http.client
import json
import base64
from io import BytesIO
from urllib.parse import urlsplit

from ..errors import AgentError, SafetyViolation


class OllamaClient:
    def __init__(self, settings, policy):
        policy.validate_endpoint(settings.endpoint)
        if not settings.local_only_attested:
            raise SafetyViolation("Confirm the separately managed Ollama server is local-only in configuration")
        if not settings.model or "cloud" in settings.model.casefold() or "://" in settings.model:
            raise SafetyViolation("A locally installed non-cloud model is required")
        self.settings, self.policy = settings, policy
        self.checked_model = False

    def request(self, path, body=None, guard=None):
        self.policy.validate_endpoint(self.settings.endpoint)
        if path not in ("/api/tags", "/api/show", "/api/chat"):
            raise SafetyViolation("Unsupported Ollama API route")
        timeout = self.settings.timeout
        if guard is not None:
            from time import monotonic
            guard.check()
            timeout = min(timeout, max(.01, min(guard.deadline, guard.action_deadline) - monotonic()))
        endpoint = urlsplit(self.settings.endpoint)
        # http.client never reads proxy environment variables or follows redirects.
        connection = http.client.HTTPConnection(endpoint.hostname, endpoint.port, timeout=timeout)
        try:
            payload = None if body is None else json.dumps(body).encode("utf-8")
            connection.request("GET" if body is None else "POST", path, body=payload,
                               headers={"Content-Type": "application/json", "Connection": "close"})
            response = connection.getresponse()
            if 300 <= response.status < 400:
                raise SafetyViolation("HTTP redirects are forbidden")
            if response.status != 200:
                raise AgentError("Local model service returned an error")
            data = response.read(2_000_001)
            if len(data) > 2_000_000:
                raise AgentError("Local model response exceeded its limit")
            if guard is not None:
                guard.check()
            return json.loads(data)
        finally:
            connection.close()

    @staticmethod
    def _reject_remote(metadata):
        if isinstance(metadata, dict):
            for key, value in metadata.items():
                if key in ("remote_host", "remote_model", "cloud") and value:
                    raise SafetyViolation("Remote/cloud-backed models are forbidden")
                OllamaClient._reject_remote(value)
        elif isinstance(metadata, list):
            for item in metadata:
                OllamaClient._reject_remote(item)

    def ensure_model(self, guard=None):
        if self.checked_model:
            return
        tags = self.request("/api/tags", guard=guard)
        model_name = self.settings.model
        candidates = [item for item in tags.get("models", []) if item.get("name") in (model_name, model_name + ":latest")]
        if len(candidates) != 1 or candidates[0].get("size", 0) <= 0:
            raise AgentError("The requested model is not installed locally; no model will be downloaded")
        self._reject_remote(candidates[0])
        details = self.request("/api/show", {"model": model_name}, guard)
        self._reject_remote(details)
        if not details.get("model_info"):
            raise SafetyViolation("The model lacks local model metadata")
        self.checked_model = True

    def decide(self, messages, schema, guard=None, max_tokens=1024, think=None):
        self.ensure_model(guard)
        body = {"model": self.settings.model, "messages": messages,
            "stream": False, "format": schema, "options": {"temperature": 0, "num_predict": max_tokens}}
        if think is not None:
            body['think'] = think
        data = self.request("/api/chat", body, guard)
        content = data.get("message", {}).get("content")
        if not isinstance(content, str):
            raise AgentError("Missing structured local model response")
        return json.loads(content)

    def analyze_image(self, image, question, guard=None):
        """One bounded local vision request; release model memory after inference."""
        self.ensure_model(guard)
        if image.width > 1280:
            image = image.resize((1280, max(1, round(image.height * 1280 / image.width))))
        buffer = BytesIO()
        image.convert('RGB').save(buffer, format='JPEG', quality=65)
        data = self.request('/api/chat', {
            'model': self.settings.model, 'stream': False, 'keep_alive': 0,
            'think': False,
            'options': {'temperature': 0, 'num_predict': 256},
            'messages': [{'role': 'user', 'content': question,
                          'images': [base64.b64encode(buffer.getvalue()).decode('ascii')]}],
        }, guard)
        content = data.get('message', {}).get('content')
        if not isinstance(content, str) or not content.strip():
            raise AgentError('Missing local vision response')
        return content[:2000]
