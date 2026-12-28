"""Gemini transport for structured query plans."""

import json
import os
import re
from http.client import HTTPException, HTTPSConnection
from time import monotonic, sleep

from .query_plan import NoEvidence

HOST = "generativelanguage.googleapis.com"


class ModelUnavailable(NoEvidence):
    """Only a status code is retained, so provider errors cannot leak input."""


def generate(model, system, request, schema, deadline):
    key = os.environ.get("GEMINI_API_KEY")
    if not key or not re.fullmatch(r"gemini-[a-z0-9.-]+", model):
        raise ModelUnavailable("missing key or invalid model")
    budget = deadline - monotonic()
    if budget < 1:
        raise ModelUnavailable("time budget")
    config = {
        "temperature": 0,
        "maxOutputTokens": 768,
        "responseMimeType": "application/json",
        "responseJsonSchema": schema,
    }
    if model.startswith("gemini-3"):
        config["thinkingConfig"] = {"thinkingLevel": "low"}
    elif model.startswith("gemini-2.5-flash"):
        config["thinkingConfig"] = {"thinkingBudget": 0}
    payload = json.dumps({
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"parts": [{"text": json.dumps(request, ensure_ascii=False)}]}],
        "generationConfig": config,
    }).encode()
    if len(payload) > 32000:
        raise ModelUnavailable("request size")
    error = ModelUnavailable("time budget")
    for attempt in range(2):
        remaining = deadline - monotonic()
        if remaining < 2:
            break
        try:
            return request_plan(model, key, payload, min(remaining - 1, 12))
        except (OSError, HTTPException) as exc:
            error = ModelUnavailable(type(exc).__name__)
        except ModelUnavailable as exc:
            error = exc
            if str(exc) not in {"HTTP 429", "HTTP 500", "HTTP 502", "HTTP 503", "HTTP 504"}:
                break
        if attempt == 0 and deadline - monotonic() > 3:
            sleep(0.5)
    raise error


def request_plan(model, key, payload, timeout):
    conn = HTTPSConnection(HOST, timeout=timeout)
    try:
        conn.request("POST", f"/v1beta/models/{model}:generateContent", body=payload,
                     headers={"Content-Type": "application/json", "x-goog-api-key": key})
        response = conn.getresponse()
        if response.status != 200:
            raise ModelUnavailable(f"HTTP {response.status}")
        try:
            candidate = json.loads(response.read(65536))["candidates"][0]
            if candidate["finishReason"] != "STOP":
                raise ModelUnavailable("incomplete response")
            output = "".join(part.get("text", "") for part in candidate["content"]["parts"]
                             if not part.get("thought"))
            return json.loads(output)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            if isinstance(exc, ModelUnavailable):
                raise
            raise ModelUnavailable("invalid provider response") from None
    finally:
        conn.close()
