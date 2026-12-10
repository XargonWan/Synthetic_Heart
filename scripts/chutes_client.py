#!/usr/bin/env python3
r"""
Chutes client for the uncensored, vision-capable TEE model.

Setup (one time)
  1. Sign up at https://chutes.ai/auth/start  (/auth opens a support widget).
     Google/GitHub sign-in, or a username + fingerprint credential. Save the
     fingerprint: it is shown once. No wallet needed.
  2. Create an API key in the app. It starts with cpk_. Put it in the
     CHUTES_API_KEY environment variable, never in this file.
  3. Add balance in the app. There is no free tier. Stripe or crypto/TAO.
  4. Within 30 days of accepting the terms, email legal@chutes.ai FROM THE
     ADDRESS ON YOUR ACCOUNT saying you opt out of arbitration (Terms 21.6).

Run
  python chutes_client.py                       # plain text smoke test
  python chutes_client.py --image C:\path\to.png --prompt "What is in this?"
  python chutes_client.py --e2e                 # requires: pip install openai chutes-e2ee

Notes
  - MODEL is pinned on purpose. Never use "default" or a failover alias:
    Chutes may route those to a Standard Model served by a third party.
  - Do NOT use research-data-opt-in-proxy.chutes.ai. It is cheaper but
    records prompts and responses for research.
  - E2E on Chutes costs the same per token as the plain path. It only works
    with models where confidential_compute is true. This model qualifies.
  - The shipped E2E transport does not verify the TEE quote by default. If
    that matters, fetch evidence from
    GET https://api.chutes.ai/chutes/<CHUTE_ID>/evidence?nonce=<64 hex chars>
    with Bearer auth and run real DCAP validation. Parsed evidence is not
    the same thing as a passed verification.
  - Caching: check usage.prompt_tokens_details.cached_tokens on real calls.
    Under E2E the gateway cannot hash plaintext prefixes, so cache hit rates
    may differ from the plain path.
"""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

BASE_URL = "https://llm.chutes.ai/v1"
MANAGEMENT_URL = "https://api.chutes.ai"
MODEL = "dealignai/DeepSeek-V4.1-Flash-1017-UNCENSORED-TEE"
CHUTE_ID = "a32a5431-77d3-5cf2-96d6-0b30b48f9a40"


def get_key() -> str:
    key = os.environ.get("CHUTES_API_KEY", "").strip()
    if not key:
        raise SystemExit("Set CHUTES_API_KEY in your environment first.")
    if not key.startswith("cpk_"):
        raise SystemExit("Chutes keys start with cpk_. Check the variable.")
    return key


def image_message(
    text: str, image_path: str | Path, *, raw_base64: bool = False
) -> dict[str, Any]:
    """Build an OpenAI-style user message with text plus one image.

    raw_base64=False sends a data URI (the usual OpenAI shape).
    raw_base64=True sends the bare base64 string, which is what the model's
    own llms.txt describes for media fields. Try this if the first shape 400s.
    """
    path = Path(image_path)
    mime = mimetypes.guess_type(path.name)[0] or "image/png"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    url = encoded if raw_base64 else f"data:{mime};base64,{encoded}"
    return {
        "role": "user",
        "content": [
            {"type": "text", "text": text},
            {"type": "image_url", "image_url": {"url": url}},
        ],
    }


def plain_chat(
    messages: list[dict[str, Any]],
    *,
    key: str,
    max_tokens: int = 1024,
    temperature: float = 0.7,
) -> dict[str, Any]:
    """Call the OpenAI-compatible gateway with only the Python standard library."""
    payload = {
        "model": MODEL,
        "messages": messages,
        "stream": False,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    req = urllib.request.Request(
        BASE_URL + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise SystemExit(f"HTTP {exc.code} from Chutes: {detail}") from exc


def e2e_client(key: str):
    """OpenAI SDK wired through the Chutes E2E httpx transport."""
    try:
        import httpx
        from chutes_e2ee import ChutesE2EETransport
        from openai import OpenAI
    except ImportError as exc:
        raise SystemExit(
            "E2E needs: pip install openai chutes-e2ee"
        ) from exc
    return OpenAI(
        api_key=key,
        base_url=BASE_URL,
        http_client=httpx.Client(transport=ChutesE2EETransport(api_key=key)),
        timeout=120,
    )


def check_balance(key: str) -> dict[str, Any]:
    req = urllib.request.Request(
        MANAGEMENT_URL + "/users/me",
        headers={"Authorization": f"Bearer {key}"},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def show_result(body: dict[str, Any]) -> None:
    try:
        print(body["choices"][0]["message"]["content"])
    except (KeyError, IndexError):
        print(json.dumps(body, indent=2)[:2000])
    usage = body.get("usage") or {}
    details = usage.get("prompt_tokens_details") or {}
    print(
        "\n[usage] prompt=%s cached=%s completion=%s | model=%s provider=%s"
        % (
            usage.get("prompt_tokens"),
            details.get("cached_tokens"),
            usage.get("completion_tokens"),
            body.get("model"),
            body.get("provider") or body.get("x-chutes-chute-id"),
        ),
        file=sys.stderr,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--prompt", default="Say hello in one sentence.")
    parser.add_argument("--image", help="Path to an image to send with the prompt")
    parser.add_argument("--e2e", action="store_true", help="Use end-to-end encryption")
    parser.add_argument("--raw-base64", action="store_true")
    parser.add_argument("--balance", action="store_true")
    args = parser.parse_args()

    key = get_key()

    if args.balance:
        print(json.dumps(check_balance(key).get("balance"), indent=2))
        return

    messages = [
        {
            "role": "system",
            "content": "Keep answers short. You are a fictional character persona.",
        }
    ]
    if args.image:
        messages.append(
            image_message(args.prompt, args.image, raw_base64=args.raw_base64)
        )
    else:
        messages.append({"role": "user", "content": args.prompt})

    if args.e2e:
        body = e2e_client(key).chat.completions.create(
            model=MODEL, messages=messages, max_tokens=1024, temperature=0.7
        ).model_dump()
    else:
        body = plain_chat(messages, key=key)

    show_result(body)


if __name__ == "__main__":
    main()
