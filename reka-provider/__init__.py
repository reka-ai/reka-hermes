"""Reka as a Hermes model provider: pick Reka in ``hermes model`` or pass ``--provider reka``.

* Models: Reka's ``/v1/models`` listing for your key (``GET {endpoint}/models`` with the key Hermes
  passes; the one request the plugin makes itself), narrowed to models that can run an agent
  turn: not unready, text output, function calling, at least 64K context. Context, tools,
  reasoning, image input and reasoning levels come from the listing too.
* The last good listing is kept in ``plugin-data/reka-provider/models.json`` (model IDs and
  capabilities, never a key) and read at start, so a session knows a model before it sends
  anything; refreshed whenever Hermes lists models and once a day. Until then, a bundled list.
* Reasoning effort goes out as Reka's top-level ``reasoning_effort``; unset sends nothing, off
  sends ``none``. A model that declares no levels gets none sent or offered.
* Images in tool results go as Hermes' text summary. Attached images go to models that accept
  them; for a text-only model, a Reka model that accepts images describes them.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.request
from pathlib import Path
from typing import Any

from providers import register_provider
from providers.base import ProviderProfile

API_KEY_ENV = "REKA_API_KEY"
BASE_URL_ENV = "REKA_BASE_URL"
BASE_URL = "https://api.reka.ai/v1"
PLUGIN_NAME = "reka-provider"

# Hermes' reasoning-effort levels, weakest first.
EFFORT_LADDER = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")

# Recognized request values; live acceptance and behavior remain model-specific.
REKA_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")

# Hermes will not run an agent on less context than this (MINIMUM_CONTEXT_LENGTH in
# agent/model_metadata.py).
HERMES_MINIMUM_CONTEXT = 64_000

# Picker order: these lead when the listing has them, the default first; every other model
# follows in the listing's own order. The first one that accepts images describes images for
# text-only models.
PREFERRED = ("qwen3.8-27b", "glm5.3-flash", "deepseek41-flash", "qwen3.6-27b")

# Reka's public agent models as /v1/models described them on 2026-12-02; each answered a chat and
# made a tool call on 2026-11-27. Used only until a listing has succeeded.
SNAPSHOT: tuple[dict[str, Any], ...] = (
    {"id": "qwen3.8-27b", "context_length": 262_144, "input_modalities": ["text", "image", "video"],
     "supported_features": ["tools", "reasoning"], "reasoning_efforts": list(REKA_EFFORTS)},
    {"id": "glm5.3-flash", "context_length": 1_048_576, "input_modalities": ["text", "image"],
     "supported_features": ["tools", "reasoning"], "reasoning_efforts": list(REKA_EFFORTS)},
    {"id": "deepseek41-flash", "context_length": 1_048_576, "input_modalities": ["text", "image"],
     "supported_features": ["tools", "reasoning"], "reasoning_efforts": list(REKA_EFFORTS)},
    {"id": "qwen3.6-27b", "context_length": 262_144, "input_modalities": ["text"],
     "supported_features": ["tools", "reasoning"], "reasoning_efforts": list(REKA_EFFORTS)},
)

# Picker builds within this many seconds reuse one listing; ``/model --refresh`` starts over.
LISTING_REUSE_SECONDS = 60
# A saved listing older than this is refreshed at the next session start.
SAVED_LISTING_MAX_AGE = 24 * 3600
MAX_LISTING_BYTES = 2_000_000
_MODEL_ID = re.compile(r"[\w.:-]{1,128}")
_SAVED_FIELDS = ("id", "context_length", "input_modalities", "output_modalities", "supported_features",
                 "reasoning_efforts", "is_ready")


def _strings(value: Any) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def agent_capable(row: Any) -> bool:
    """Whether a ``/v1/models`` row describes a model Hermes can run an agent turn on.

    The ID must be well formed and exact (no trimming or case folding: it is sent as listed). A
    field the listing leaves out counts as undeclared, never as support.
    """
    if not isinstance(row, dict):
        return False
    model_id, context = row.get("id"), row.get("context_length")
    if not (isinstance(model_id, str) and _MODEL_ID.fullmatch(model_id)):
        return False
    if row.get("is_ready") is False:
        return False
    outputs = _strings(row.get("output_modalities"))
    if outputs and "text" not in outputs:
        return False
    if isinstance(context, bool) or not isinstance(context, int) or context < HERMES_MINIMUM_CONTEXT:
        return False
    return "tools" in _strings(row.get("supported_features"))


def agent_models(rows: Any) -> dict[str, dict[str, Any]]:
    """The agent-capable rows as ``{model id: Hermes capabilities}``, in picker order.

    PREFERRED models lead; the rest keep the listing's order. A repeated ID keeps its first row.
    """
    found: dict[str, dict[str, Any]] = {}
    for row in rows if isinstance(rows, (list, tuple)) else ():
        if agent_capable(row) and row["id"] not in found:
            found[row["id"]] = {
                "context_window": row["context_length"],
                "supports_tools": True,
                "supports_reasoning": "reasoning" in _strings(row.get("supported_features")),
                "supports_vision": "image" in _strings(row.get("input_modalities")),
            }
    ordered = {model_id: found[model_id] for model_id in PREFERRED if model_id in found}
    ordered.update(found)
    return ordered


def reasoning_levels(rows: Any) -> dict[str, tuple[str, ...]]:
    """Declared reasoning levels by model, for the rows that declare a list (possibly empty).

    Only levels Reka recognizes are kept. A row without the field is left out, meaning unknown.
    """
    levels: dict[str, tuple[str, ...]] = {}
    for row in rows if isinstance(rows, (list, tuple)) else ():
        if agent_capable(row) and row["id"] not in levels and isinstance(row.get("reasoning_efforts"), list):
            declared = set(_strings(row["reasoning_efforts"]))
            levels[row["id"]] = tuple(level for level in REKA_EFFORTS if level in declared)
    return levels


def _hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home  # the active profile's home

        return Path(get_hermes_home())
    except Exception:  # an older Hermes, or loaded outside Hermes
        return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")


def saved_listing_path() -> Path:
    """Hermes' per-plugin data folder (``plugin_data_dir`` layout): it follows the active profile
    and survives ``hermes plugins update``."""
    return _hermes_home() / "plugin-data" / PLUGIN_NAME / "models.json"


def load_saved_listing(endpoint: str) -> tuple[list[Any], float] | None:
    """Rows and save time of the listing last saved for *endpoint*; None when there is none."""
    try:
        saved = json.loads(saved_listing_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(saved, dict) or saved.get("endpoint") != endpoint or not isinstance(saved.get("rows"), list):
        return None
    saved_at = saved.get("saved_at")
    return saved["rows"], float(saved_at) if isinstance(saved_at, (int, float)) else 0.0


def save_listing(endpoint: str, rows: list[Any]) -> None:
    """Keep the agent-capable rows of a good listing; a failed write only costs the next start the
    saved capabilities."""
    kept = [{field: row[field] for field in _SAVED_FIELDS if field in row} for row in rows if agent_capable(row)]
    path = saved_listing_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(path.name + ".tmp")
        partial.write_text(json.dumps({"endpoint": endpoint, "saved_at": int(time.time()), "rows": kept}),
                           encoding="utf-8")
        os.replace(partial, path)
    except OSError:
        pass


def _user_agent() -> str:
    try:
        from providers.base import _profile_user_agent  # the hermes-cli/<version> UA core sends

        return _profile_user_agent()
    except Exception:
        return "hermes-reka-provider"


def fetch_listing(endpoint: str, api_key: str | None, timeout: float) -> list[Any] | None:
    """``GET {endpoint}/models``: the listing's rows, or None on any failure."""
    request = urllib.request.Request(endpoint + "/models")
    request.add_header("Accept", "application/json")
    request.add_header("User-Agent", _user_agent())
    if api_key:  # unredirected: urllib never copies it onto a redirect
        request.add_unredirected_header("Authorization", f"Bearer {api_key}")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(MAX_LISTING_BYTES + 1)
        if len(body) > MAX_LISTING_BYTES:
            return None
        data = json.loads(body.decode("utf-8"))
    except Exception:
        return None
    rows = data.get("data") if isinstance(data, dict) else data
    return rows if isinstance(rows, list) else None


def reasoning_effort_for(reasoning_config: Any) -> str | None:
    """The ``reasoning_effort`` value to send, or None to leave the field out.

    Unset sends nothing. Turning reasoning off sends ``none``. A Hermes level Reka does not have
    (``ultra``) becomes the strongest one it does (``max``). A name that is not a Hermes level is
    never guessed onto the wire.
    """
    if not isinstance(reasoning_config, dict):
        return None
    requested = str(reasoning_config.get("effort") or "").strip().lower()
    if reasoning_config.get("enabled") is False or requested == "none":
        return "none"
    if requested in REKA_EFFORTS:
        return requested
    if requested in EFFORT_LADDER:
        rank = EFFORT_LADDER.index(requested)
        return [level for level in REKA_EFFORTS if EFFORT_LADDER.index(level) < rank][-1]
    return None


# Recent listings by (endpoint, key digest): (monotonic time, rows).
_recent: dict[tuple[str, str], tuple[float, list[Any]]] = {}
# Declared reasoning levels by model, from the bundled, saved or live listing.
_levels: dict[str, tuple[str, ...]] = {}
# When the listing behind the current capabilities was saved (0 = never), and whether this process
# has already tried a listing for a session start (at most once, so a dead network costs one try).
_listing_state = {"saved_at": 0.0, "tried": False}


class RekaProfile(ProviderProfile):
    """Reka's OpenAI-compatible endpoint with a top-level reasoning_effort and a live model list."""

    def build_api_kwargs_extras(
        self, *, reasoning_config: dict | None = None, **context: Any
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if _levels.get(context.get("model")) == ():
            return {}, {}  # the model declares no reasoning levels: nothing to send
        effort = reasoning_effort_for(reasoning_config)
        return {}, ({"reasoning_effort": effort} if effort else {})

    def fetch_models(
        self, *, api_key: str | None = None, base_url: str | None = None, timeout: float = 8.0
    ) -> list[str] | None:
        """Reka's agent-capable models for this key in picker order; None when the listing fails.

        A good listing also becomes the profile's fallback list, capabilities and reasoning levels,
        and is saved. Hermes merges the fallback list into the picker, so adopting the listing is
        what keeps a model Reka stopped listing from coming back.
        """
        endpoint = (base_url or self.base_url or BASE_URL).rstrip("/")
        key = (endpoint, hashlib.sha256((api_key or "").encode()).hexdigest())
        recent = _recent.get(key)
        if recent and time.monotonic() - recent[0] < LISTING_REUSE_SECONDS:
            rows = recent[1]
        else:
            rows = fetch_listing(endpoint, api_key, timeout)
            if rows is None:
                return None
            _recent[key] = (time.monotonic(), rows)
        models = agent_models(rows)
        if models:
            self.model_capabilities.update(models)
            _levels.update(reasoning_levels(rows))
            object.__setattr__(self, "fallback_models", tuple(models))
            save_listing(endpoint, rows)
            _listing_state["saved_at"] = time.time()
        return list(models)

    def live_context_length(self, model: str, *, api_key: str = "", base_url: str = "") -> int | None:
        """Context window from the listing. Hermes asks once per session, so this is also where a
        model not seen yet, or a saved listing over a day old, gets one fresh listing."""
        capabilities = self.model_capabilities.get(model)
        stale = time.time() - _listing_state["saved_at"] > SAVED_LISTING_MAX_AGE
        if api_key and not _listing_state["tried"] and (capabilities is None or stale):
            _listing_state["tried"] = True
            self.fetch_models(api_key=api_key, base_url=base_url or None, timeout=5.0)
            capabilities = self.model_capabilities.get(model)
        return capabilities.get("context_window") if capabilities else None

    def default_vision_model(self) -> str | None:
        """The model Hermes has describe images for a text-only model: the first listed model that
        accepts images, in picker order."""
        return next((model for model in self.fallback_models
                     if self.model_capabilities.get(model, {}).get("supports_vision")), None)

    def invalidate_catalog_cache(self) -> None:
        _recent.clear()


def setup_reasoning_efforts(model: str) -> tuple[str, ...] | None:
    """Levels ``hermes model`` offers for *model*: the listing's, ``()`` for none, None if unknown."""
    return _levels.get(model)


def _starting_listing() -> tuple[list[Any], float]:
    """The listing saved for the configured endpoint, else the bundled snapshot (never saved)."""
    endpoint = (os.environ.get(BASE_URL_ENV) or BASE_URL).rstrip("/")
    saved = load_saved_listing(endpoint)
    if saved and agent_models(saved[0]):
        return saved
    return list(SNAPSHOT), 0.0


_BUNDLED = agent_models(SNAPSHOT)
_rows, _listing_state["saved_at"] = _starting_listing()
_STARTING = agent_models(_rows)
_levels.update(reasoning_levels(SNAPSHOT))
_levels.update(reasoning_levels(_rows))

reka = RekaProfile(
    name="reka",
    aliases=("reka-ai",),
    display_name="Reka",
    description="Reka - OpenAI-compatible API for open-weight models",
    signup_url="https://developer.reka.ai",
    env_vars=(API_KEY_ENV, BASE_URL_ENV),
    base_url=BASE_URL,
    auth_type="api_key",
    default_aux_model="qwen3.8-27b",
    fallback_models=tuple(_STARTING),
    supports_vision_tool_messages=False,
    # Bundled capabilities stay known even when the saved listing leaves a model out, so an
    # explicitly chosen model still resolves its context window.
    model_capabilities={**_BUNDLED, **_STARTING},
)
# A keyword field added in newer Hermes; an older Hermes simply never reads it.
object.__setattr__(reka, "setup_reasoning_efforts", setup_reasoning_efforts)

register_provider(reka)
