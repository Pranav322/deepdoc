"""Prompt selector functions and lookup dictionaries."""

import re

from .page_types import (
    OVERVIEW_V2,
    GUIDE_V2,
)
from .bucket_types import (
    SYSTEM_BUCKET_V2,
    FEATURE_BUCKET_V2,
    ENDPOINT_BUCKET_V2,
    INTEGRATION_BUCKET_V2,
    DATABASE_SYSTEM_V2,
    DATABASE_OVERVIEW_V2,
    DATABASE_GROUP_V2,
    RUNTIME_SYSTEM_V2,
    GRAPHQL_SYSTEM_V2,
    ENDPOINT_REF_V2,
    TRAINING_BUCKET_V2,
    ARCHITECTURE_COMPONENT_V2,
    DATA_PIPELINE_V2,
    RESEARCH_CONTEXT_V2,
    START_HERE_INDEX_V2,
    DOMAIN_GLOSSARY_V2,
    DEBUG_RUNBOOK_V2,
    START_HERE_SETUP_V2,
    COMMAND_LINE_V2,
    SUPPORTING_V2,
)

PROMPT_STYLE_TEMPLATES = {
    "system": SYSTEM_BUCKET_V2,
    "feature": FEATURE_BUCKET_V2,
    "endpoint": ENDPOINT_BUCKET_V2,
    "endpoint_ref": ENDPOINT_REF_V2,
    "integration": INTEGRATION_BUCKET_V2,
    "database": DATABASE_SYSTEM_V2,
    "database_overview": DATABASE_OVERVIEW_V2,
    "database_group": DATABASE_GROUP_V2,
    "runtime": RUNTIME_SYSTEM_V2,
    "runtime_overview": RUNTIME_SYSTEM_V2,
    "graphql": GRAPHQL_SYSTEM_V2,
    "training": TRAINING_BUCKET_V2,
    "architecture_component": ARCHITECTURE_COMPONENT_V2,
    "data_pipeline": DATA_PIPELINE_V2,
    "research_context": RESEARCH_CONTEXT_V2,
    "start_here_index": START_HERE_INDEX_V2,
    "domain_glossary": DOMAIN_GLOSSARY_V2,
    "debug_runbook": DEBUG_RUNBOOK_V2,
    "start_here_setup": START_HERE_SETUP_V2,
    "command_line": COMMAND_LINE_V2,
    "supporting": SUPPORTING_V2,
    "general": GUIDE_V2,
}

# Legacy alias for backward compatibility
BUCKET_TYPE_PROMPTS = PROMPT_STYLE_TEMPLATES


def _is_command_line(bucket) -> bool:
    text = " ".join(
        str(getattr(bucket, name, "") or "")
        for name in ("bucket_type", "title", "slug")
    ).lower()
    return bool(re.search(r"\bcli\b|command[ -]?lines?\b|\bcommands\b", text))


def _corrected_style(bucket, style: str) -> str:
    """Fix styles that models choose by association, such as training for setup."""
    kind = str(getattr(bucket, "bucket_type", "") or "").lower()
    name = (
        f"{kind} {getattr(bucket, 'slug', '')} {getattr(bucket, 'title', '')}".lower()
    )
    if "glossary" in name and style not in {"endpoint", "endpoint_ref"}:
        return "domain_glossary"
    if style in {"training", "general", "system", "feature"} and (
        kind in {"setup", "start_here_setup"} or "getting-started" in name
    ):
        return "start_here_setup"
    if style == "training" and "train" not in name:
        return "feature"
    return style


def page_style(bucket, *, has_endpoints: bool = True) -> str:
    """Name of the template a page really uses, after correcting the model's choice."""
    hints = getattr(bucket, "generation_hints", {}) or {}
    if hints.get("is_introduction_page"):
        return "introduction"
    style = _corrected_style(bucket, hints.get("prompt_style", "general"))
    if style in {"endpoint", "endpoint_ref"} and not has_endpoints:
        # Models pick this style for commands as well. Without routes, the template
        # makes them invent authentication and status codes.
        return "command_line" if _is_command_line(bucket) else "feature"
    if style in {"feature", "system", "general"} and _is_command_line(bucket):
        return "command_line"
    return style


def get_prompt_for_bucket(bucket, *, has_endpoints: bool = True) -> str:
    """Select writing-guidance template based on generation_hints.prompt_style.

    Works with DocBucket objects or anything with a generation_hints dict.
    """
    style = page_style(bucket, has_endpoints=has_endpoints)
    if style == "introduction":
        return OVERVIEW_V2
    return PROMPT_STYLE_TEMPLATES.get(style, PROMPT_STYLE_TEMPLATES["general"])
