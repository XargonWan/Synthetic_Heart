"""Regression tests for Gemini agent tool schemas (issue #437)."""

from __future__ import annotations

from types import SimpleNamespace

from core.external_endpoints.adapters.gemini_adapter import (
    _normalize_gemini_tools_for_sdk,
)
from core.live_tool_registry import ToolParameter
from core.tool_registry import SOURCE_INTERNAL, UnifiedToolManifest


def _diary_manifest() -> UnifiedToolManifest:
    return UnifiedToolManifest(
        name="create_personal_diary_entry",
        description="Write a diary entry",
        source=SOURCE_INTERNAL,
        parameters=[
            ToolParameter(
                name="interaction_summary",
                type="string",
                description="Short summary",
                required=True,
            ),
            ToolParameter(
                name="emotions",
                type="array",
                description="Emotions felt",
                required=False,
                schema={
                    "type": "array",
                    "description": "Emotions felt",
                    "items": {
                        "type": "object",
                        "properties": {
                            "type": {"type": "string", "example": "joy"},
                            "intensity": {
                                "type": "number",
                                "minimum": 1,
                                "maximum": 10,
                                "exclusiveMinimum": 0,
                            },
                        },
                        "required": ["type"],
                    },
                },
            ),
            ToolParameter(
                name="context_tags",
                type="array",
                description="Context tags",
                required=False,
                schema={
                    "type": "array",
                    "description": "Context tags",
                    "items": {"type": "string"},
                },
            ),
        ],
    )


def test_to_action_dict_preserves_array_items_and_nested_properties() -> None:
    action = _diary_manifest().to_action_dict()
    properties = action["schema"]["properties"]

    emotions = properties["emotions"]
    assert emotions["type"] == "array"
    assert emotions["items"]["type"] == "object"
    assert emotions["items"]["properties"]["type"]["type"] == "string"
    assert emotions["items"]["properties"]["intensity"]["maximum"] == 10
    assert properties["context_tags"]["items"] == {"type": "string"}
    assert action["schema"]["required"] == ["interaction_summary"]


def test_gemini_normalizer_fills_missing_items_and_strips_unsupported_keys() -> None:
    fake_types = SimpleNamespace(
        FunctionDeclaration=lambda **kwargs: SimpleNamespace(**kwargs),
        Tool=lambda **kwargs: SimpleNamespace(**kwargs),
    )
    raw_tools = [
        {
            "type": "function",
            "function": {
                "name": "create_personal_diary_entry",
                "description": "Write a diary entry",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "emotions": {
                            "type": "array",
                            "description": "Emotions felt",
                        },
                        "context_tags": {
                            "type": "array",
                            "description": "Context tags",
                            "items": {"type": "string"},
                        },
                        "nested": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "type": {
                                        "type": "string",
                                        "example": "joy",
                                    },
                                    "intensity": {
                                        "type": "number",
                                        "minimum": 1,
                                        "maximum": 10,
                                        "exclusiveMinimum": 0,
                                        "oneOf": [{"type": "number"}],
                                    },
                                },
                            },
                        },
                        "choice": {
                            "type": "string",
                            "enum": ["a", "b"],
                            "oneOf": [{"type": "string"}],
                        },
                    },
                    "required": ["emotions"],
                },
            },
        }
    ]

    sdk_tools = _normalize_gemini_tools_for_sdk(raw_tools, fake_types)

    assert sdk_tools is not None
    declaration = sdk_tools[0].function_declarations[0]
    assert declaration.name == "create_personal_diary_entry"
    parameters = declaration.parameters
    assert parameters["type"] == "OBJECT"
    assert parameters["required"] == ["emotions"]

    properties = parameters["properties"]
    assert properties["emotions"]["type"] == "ARRAY"
    assert properties["emotions"]["items"] == {"type": "STRING"}
    assert properties["context_tags"]["items"] == {"type": "STRING"}

    nested_items = properties["nested"]["items"]
    assert nested_items["type"] == "OBJECT"
    nested_properties = nested_items["properties"]
    assert nested_properties["type"]["type"] == "STRING"
    assert "example" not in nested_properties["type"]
    intensity = nested_properties["intensity"]
    assert intensity["type"] == "NUMBER"
    assert intensity["minimum"] == 1
    assert intensity["maximum"] == 10
    assert "exclusiveMinimum" not in intensity
    assert "oneOf" not in intensity

    assert properties["choice"]["enum"] == ["a", "b"]
    assert "oneOf" not in properties["choice"]
