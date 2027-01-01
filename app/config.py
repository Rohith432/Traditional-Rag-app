"""Settings, read once from environment variables. See .env.example."""
from __future__ import annotations

import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class ModelConfig:
    provider: str
    model: str
    api_key: str = field(default="", repr=False)
    base_url: str = ""
    options: tuple[tuple[str, str], ...] = ()

    def option(self, name: str, default: str = "") -> str:
        return dict(self.options).get(name, default)


@dataclass(frozen=True)
class Settings:
    llm: ModelConfig | None = None
    embedding: ModelConfig | None = None
    rerank: ModelConfig | None = None
    users: dict[str, str] = field(default_factory=dict, repr=False)  # key -> user
    auth: bool = True
    data_dir: Path = Path("data")
    max_upload_mb: int = 25
    max_pages: int = 1000
    chunk_tokens: int = 512
    chunk_overlap: int = 64
    chunk_strategy: str = "recursive"  # recursive | fixed | semantic | parent_child
    parent_tokens: int = 1536
    semantic_percentile: int = 90
    fusion: str = "rrf"  # rrf | weighted
    rrf_k: int = 60  # lower values favour the top of each list
    fusion_weight: float = 0.5  # share given to vector search when weighted
    parse_timeout: int = 120  # seconds
    parse_memory_mb: int = 2048
    ocr_languages: str = "eng"  # Tesseract codes joined with +, such as eng+hin
    malware_scan_command: str = ""  # run with the file path added; exit code 1 means infected
    candidates: int = 30
    top_k: int = 6
    context_tokens: int = 4000
    wide_context_tokens: int = 12000  # for lists, comparisons and summaries
    min_similarity: float = 0.0
    requests_per_minute: int = 60
    rewrite: ModelConfig | None = None  # small model for follow-ups; the answer model is used when empty
    followups: str = "auto"  # auto | rules | off: whether a follow-up may use a model to complete it
    history_turns: int = 3
    conversation_days: int = 90  # saved conversations are deleted after this; 0 keeps them
    cache: bool = True  # exact repeats of a question, per user
    cache_hours: int = 24


def _model(env: Mapping[str, str], role: str, options: tuple[str, ...]) -> ModelConfig | None:
    from app.providers import PROVIDERS
    name, model = env.get(f"{role}_PROVIDER", "").strip().lower(), env.get(f"{role}_MODEL", "").strip()
    if not name and not model:
        return None
    if not name or not model:
        raise ConfigError(f"Set both {role}_PROVIDER and {role}_MODEL, or neither")
    if name not in PROVIDERS:
        raise ConfigError(f"Unknown {role}_PROVIDER '{name}'. Choose from: {', '.join(PROVIDERS)}")
    p = PROVIDERS[name]
    base = (env.get(f"{role}_BASE_URL") or p.base_url).rstrip("/")
    key = env.get(f"{role}_API_KEY") or env.get(p.key_env, "")
    if not base:
        raise ConfigError(f"{role}_BASE_URL is required for provider '{name}'")
    if p.key_required and not key:
        raise ConfigError(f"Set {p.key_env} (or {role}_API_KEY) to use '{name}'")
    if ("llm" if role == "REWRITE" else role.lower()) not in p.roles:
        raise ConfigError(f"'{name}' cannot be used for {role}. It supports: {', '.join(p.roles)}")
    for o, kind in (("TEMPERATURE", float), ("MAX_TOKENS", int), ("DIMENSIONS", int), ("BATCH_SIZE", int)):
        if o in options and (raw := env.get(f"{role}_{o}")):
            try:
                value = kind(raw)
            except ValueError:
                value = -1
            if not math.isfinite(value) or value < (0 if kind is float else 1):
                raise ConfigError(f"{role}_{o} must be a {'number of 0 or more' if kind is float else 'whole number above 0'}")
    opts = tuple((o.lower(), env[f"{role}_{o}"]) for o in options if env.get(f"{role}_{o}"))
    return ModelConfig(name, model, key, base, opts)


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if env is None else env
    try:
        ints = {k: int(env[k.upper()]) for k in
                ("max_upload_mb", "max_pages", "chunk_tokens", "chunk_overlap", "candidates", "top_k",
                 "context_tokens", "requests_per_minute", "parent_tokens", "semantic_percentile", "parse_timeout",
                 "parse_memory_mb", "rrf_k", "history_turns", "conversation_days", "cache_hours", "wide_context_tokens") if env.get(k.upper())}
        if "context_tokens" in ints and "wide_context_tokens" not in ints:
            ints["wide_context_tokens"] = ints["context_tokens"]  # a limit chosen for a small model holds for every question
        similarity = float(env.get("MIN_SIMILARITY") or 0)
        weight = float(env.get("FUSION_WEIGHT") or 0.5)
    except ValueError as e:
        raise ConfigError(f"A numeric setting is invalid: {e}") from None
    if any(v < (0 if k in ("chunk_overlap", "history_turns", "conversation_days") else 1) for k, v in ints.items()):
        raise ConfigError("Numeric settings must be positive")
    limits = {"candidates": (1, 1000), "top_k": (1, 30), "context_tokens": (200, 10**6), "chunk_tokens": (32, 8000),
              "max_upload_mb": (1, 2000), "rrf_k": (1, 1000), "parse_memory_mb": (256, 10**6)}
    for name, (low, high) in limits.items():
        if not low <= ints.get(name, low) <= high:
            raise ConfigError(f"{name.upper()} must be from {low} to {high}")
    if not -1 <= similarity <= 1:  # also refuses nan
        raise ConfigError("MIN_SIMILARITY must be from -1 to 1")
    auth = env.get("RAG_AUTH", "on").lower() != "off"
    users: dict[str, str] = {}
    for pair in filter(None, (p.strip() for p in env.get("RAG_API_KEYS", "").split(","))):
        user, sep, key = (x.strip() for x in pair.partition(":"))
        if not sep or not user or len(key) < 16:
            raise ConfigError("RAG_API_KEYS must be user:key pairs, with keys of at least 16 characters")
        if key in users:
            raise ConfigError("Two users in RAG_API_KEYS share the same key")
        users[key] = user
    if auth and not users:
        raise ConfigError("Set RAG_API_KEYS (user:key,user2:key2), or RAG_AUTH=off for a private machine")
    s = Settings(
        llm=_model(env, "LLM", ("TEMPERATURE", "MAX_TOKENS")),
        embedding=_model(env, "EMBEDDING", ("DIMENSIONS", "QUERY_PREFIX", "DOCUMENT_PREFIX", "BATCH_SIZE")),
        rerank=_model(env, "RERANK", ()), rewrite=_model(env, "REWRITE", ("TEMPERATURE", "MAX_TOKENS")),
        followups=env.get("FOLLOWUPS", "auto"), cache=env.get("CACHE", "on").lower() != "off",
        users=users, auth=auth, data_dir=Path(env.get("DATA_DIR", "data")),
        chunk_strategy=env.get("CHUNK_STRATEGY", "recursive"), min_similarity=similarity,
        fusion=env.get("FUSION", "rrf"), fusion_weight=weight,
        ocr_languages=env.get("OCR_LANGUAGES") or "eng", malware_scan_command=env.get("MALWARE_SCAN_COMMAND", ""), **ints)
    if s.chunk_overlap >= s.chunk_tokens // 2:
        raise ConfigError("CHUNK_OVERLAP must be less than half of CHUNK_TOKENS")
    if s.chunk_strategy not in ("recursive", "fixed", "semantic", "parent_child"):
        raise ConfigError("CHUNK_STRATEGY must be recursive, fixed, semantic or parent_child")
    if s.chunk_strategy == "semantic" and not s.embedding:
        raise ConfigError("CHUNK_STRATEGY=semantic needs an embedding model")
    if not re.fullmatch(r"\w+(\+\w+)*", s.ocr_languages):
        raise ConfigError("OCR_LANGUAGES must be Tesseract codes joined with +, such as eng+hin")
    if s.followups not in ("auto", "rules", "off"):
        raise ConfigError("FOLLOWUPS must be auto, rules or off")
    if s.fusion not in ("rrf", "weighted") or not 0 <= s.fusion_weight <= 1:
        raise ConfigError("FUSION must be rrf or weighted, with FUSION_WEIGHT from 0 to 1")
    if not 1 <= s.semantic_percentile <= 99 or s.parent_tokens <= s.chunk_tokens:
        raise ConfigError("SEMANTIC_PERCENTILE must be 1 to 99 and PARENT_TOKENS larger than CHUNK_TOKENS")
    return s
