"""Asks the AI explorer for pages that links alone do not show.

The AI explorer runs in a sandbox, see gateway.py. It returns only addresses, and they are not
trusted: the basic explorer checks and opens them. If the AI explorer fails, is too slow or finds
nothing new, the basic explorer does the whole work.
"""

import asyncio
import http.client
import json
import logging
from typing import Annotated, Any

from pydantic import Field, ValidationError

from core.config import Settings
from core.explorer import explore, origin, page_key, risky_address
from core.gateway import MAX_SECONDS, post_json
from core.models import Model, SiteMap

logger = logging.getLogger(__name__)

# All providers also offer the interface of OpenAI, which is the one that the sandbox uses.
OPENROUTER_URL = "https://openrouter.ai/api/v1"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai"


class AiExplorerError(Exception):
    """The AI explorer gave nothing useful. The message says why."""


class FoundPages(Model):
    urls: Annotated[list[str], Field(max_length=50)]


async def explore_site(
    start_url: str, settings: Settings, *, limit: float = MAX_SECONDS
) -> SiteMap:
    """Explore with the AI explorer if possible, and otherwise with the basic one alone."""
    try:
        async with asyncio.timeout(limit):
            urls = await find_pages(start_url, settings, limit)
    except AiExplorerError as e:
        note = str(e)
    except TimeoutError:
        note = f"The AI explorer took more than {limit:g} seconds"
    else:
        site_map = await explore(start_url, settings, extra=urls)
        return site_map.model_copy(update={"explorer": "browser-use"})
    logger.info("the basic explorer takes over: %s", note)
    site_map = await explore(start_url, settings)
    return site_map.model_copy(update={"explorer_note": note})


async def find_pages(start_url: str, settings: Settings, limit: float) -> list[str]:
    """Return the pages that the AI explorer found on this site, without the start page."""
    if settings.gateway_url is None or settings.gateway_token is None:
        raise AiExplorerError("The AI explorer is not set up")
    url = f"{settings.gateway_url.rstrip('/')}/explore"
    token = settings.gateway_token.get_secret_value()
    try:
        status, body = await asyncio.to_thread(
            post_json, url, make_job(start_url, settings, limit), token, limit
        )
    except TimeoutError:
        raise
    except (OSError, http.client.HTTPException) as e:
        raise AiExplorerError(f"The AI explorer could not be reached: {e!r}") from e
    if status != 200:
        raise AiExplorerError(f"The AI explorer failed: {read_error(body)}")
    try:
        found = FoundPages.model_validate_json(body)
    except ValidationError as e:
        raise AiExplorerError("The answer of the AI explorer is not valid") from e
    site, start = origin(start_url), page_key(start_url).rstrip("/")
    urls = [
        url
        for url in dict.fromkeys(page_key(url) for url in found.urls)
        if origin(url) == site and url.rstrip("/") != start and risky_address(url) is None
    ]
    if not urls:
        raise AiExplorerError("The AI explorer found only the start page")
    return urls


def make_job(start_url: str, settings: Settings, limit: float) -> dict[str, Any]:
    llm_url, key = {
        "openrouter": (OPENROUTER_URL, settings.openrouter_api_key),
        "gemini": (GEMINI_URL, settings.gemini_api_key),
        "ollama": (settings.ollama_base_url, None),
        None: (None, None),
    }[settings.llm_provider]
    if llm_url is None or settings.llm_model is None:
        raise AiExplorerError("The AI explorer needs LLM_PROVIDER and LLM_MODEL")
    place = origin(start_url)
    return {
        "url": start_url,
        "allow_private": place is not None and place[1:] in settings.allowed_private_origins,
        "seconds": limit,
        "llm_url": llm_url,
        "llm_key": key.get_secret_value() if key else "ollama",
        "llm_model": settings.llm_model,
        "llm_thinking": settings.llm_thinking,
    }


def read_error(body: bytes) -> str:
    try:
        return str(json.loads(body)["error"])[:300]
    except (ValueError, KeyError, TypeError):
        return "it gave no reason"
