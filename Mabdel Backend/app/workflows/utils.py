from __future__ import annotations
import os
from openai import APIError, AsyncOpenAI
from app.core.config import settings
from app.core.exceptions import AppException
from app.services.openai_errors import openai_error

def get_llm_client() -> AsyncOpenAI:
    return AsyncOpenAI(api_key=settings.OPENAI_API_KEY, timeout=20.0, max_retries=0)

def read_prompt(filename: str) -> str:
    prompt_path = os.path.join(os.path.dirname(__file__), "prompts", filename)
    with open(prompt_path, "r", encoding="utf-8") as f:
        return f.read()

async def call_llm(prompt: str, model: str | None = None) -> str:
    if not settings.OPENAI_API_KEY:
        raise AppException(503, "AI_NOT_CONFIGURED", "OpenAI is not configured on this server.")
    model = model or settings.OPENAI_MODEL
    extra_kwargs = {}
    if model.startswith("gpt-5"):
        extra_kwargs = {"reasoning_effort": "low", "verbosity": "low"}
    try:
        async with get_llm_client() as client:
            response = await client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": prompt}],
                **extra_kwargs,
            )
        return response.choices[0].message.content.strip()
    except APIError as exc:
        raise openai_error(exc) from exc
