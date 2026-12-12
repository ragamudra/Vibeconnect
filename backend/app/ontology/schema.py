"""Pydantic models for extraction output, generated from ``ontology.yaml``.

One definition, two uses:
* ``extraction_json_schema()`` is sent to Claude as a structured-output schema, so replies
  always parse and only use ontology types (every field required, no extra keys).
* ``validate_items()`` checks each returned item against the same models. Invalid items are
  dropped and counted individually, so one bad item never discards a whole page.
Changing the ontology regenerates both; nothing here names a specific type by hand except
the fixed claim kinds and identity verdicts.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from . import (claim_topics, extractable_entity_types, relationship_types, resolve_entity_type,
               resolve_rel_type, view_kinds, view_stances)


def _lit(values):
    return Literal[tuple(values)]  # type: ignore[valid-type]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


@lru_cache(maxsize=1)
def models() -> dict[str, type[BaseModel]]:
    Entity = create_model(
        "ExtractedEntity", __base__=_Strict,
        ref=(str, ...), type=(_lit(extractable_entity_types()), ...), name=(str, Field(..., min_length=1)),
        description=(str, ""))
    Rel = create_model(
        "ExtractedRelationship", __base__=_Strict,
        type=(_lit(relationship_types()), ...), source=(Optional[str], None), target=(str, ...),
        label=(str, ""), start_date=(Optional[str], None), end_date=(Optional[str], None),
        quote=(str, ...), confidence=(float, 0.6))
    Claim = create_model(
        "ExtractedClaim", __base__=_Strict,
        kind=(Literal["documented_fact", "reported_claim"], "reported_claim"),
        topic=(_lit(claim_topics()), "other"), text=(str, Field(..., min_length=1)),
        fact_key=(Optional[str], None), qualifier=(Optional[Literal["exact", "at_least", "approx"]], None),
        about=(Optional[str], None), stated_date=(Optional[str], None), quote=(str, ...),
        confidence=(float, 0.6))
    View = create_model(
        "ExtractedView", __base__=_Strict,
        kind=(_lit(view_kinds()), "opinion"), topic=(str, Field(..., min_length=1)), summary=(str, ""),
        quote=(str, ...), stance=(_lit(view_stances()), "none"), context=(Optional[str], None),
        stated_date=(Optional[str], None), confidence=(float, 0.6))
    Out = create_model(
        "ExtractionResult", __base__=_Strict,
        about_person=(Literal["yes", "no", "unsure"], ...), identity_reason=(str, ""),
        entities=(list[Entity], ...), relationships=(list[Rel], ...), claims=(list[Claim], ...),
        views=(list[View], ...))
    return {"entity": Entity, "relationship": Rel, "claim": Claim, "view": View, "result": Out}


# Keywords structured outputs does not accept (still enforced locally by validate_items).
_UNSUPPORTED = {"title", "default", "minLength", "maxLength", "minimum", "maximum", "exclusiveMinimum",
                "exclusiveMaximum", "multipleOf", "minItems", "maxItems", "pattern"}


def _api_schema(node):
    """Adapt Pydantic's JSON schema to structured outputs: every property required,
    no titles/defaults, additionalProperties false on every object."""
    if isinstance(node, dict):
        node = {k: _api_schema(v) for k, v in node.items() if k not in _UNSUPPORTED}
        if node.get("type") == "object" and "properties" in node:
            node["required"] = list(node["properties"])
            node["additionalProperties"] = False
        return node
    if isinstance(node, list):
        return [_api_schema(v) for v in node]
    return node


@lru_cache(maxsize=1)
def extraction_json_schema() -> dict:
    return _api_schema(models()["result"].model_json_schema())


def _prepare(kind: str, item: dict) -> dict:
    """Map older/looser spellings onto ontology names before validation."""
    item = dict(item)
    if kind == "entity" and "type" in item:
        item["type"] = resolve_entity_type(str(item["type"]), str(item.get("name", ""))) or item["type"]
    elif kind == "relationship" and "type" in item:
        item["type"] = resolve_rel_type(str(item["type"])) or item["type"]
    elif kind == "claim" and "topic" in item:
        from . import normalize_claim_topic
        item["topic"] = normalize_claim_topic(str(item["topic"]))
        if item.get("kind") not in ("documented_fact", "reported_claim"):
            item["kind"] = "reported_claim"
    elif kind == "view":
        if item.get("kind") not in view_kinds():
            item["kind"] = "opinion"
        if item.get("stance") not in view_stances():
            item["stance"] = "none"
    for k in ("confidence",):
        if k in item:
            try:
                item[k] = float(item[k])
            except (TypeError, ValueError):
                item.pop(k)
    return item


def validate_items(kind: str, items) -> tuple[list[dict], int]:
    """Return (valid items as dicts, number of invalid items)."""
    model = models()[kind]
    good, bad = [], 0
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            bad += 1
            continue
        try:
            good.append(model.model_validate(_prepare(kind, it)).model_dump())
        except ValidationError:
            bad += 1
    return good, bad
