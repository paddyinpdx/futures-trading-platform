"""
Tests that all response model examples conform to their schemas.

These tests ensure that the example responses shown in OpenAPI docs
are valid according to the model's schema definition. This prevents
documentation drift where examples become stale after schema changes.

Run with: pytest tests/unit/schemas/test_response_examples.py -v
"""

import inspect

import pytest
from pydantic import BaseModel, ValidationError

# Import all response models
from schemas import responses, backtest


def get_models_with_examples(module) -> list[tuple[str, type[BaseModel], dict]]:
    """Find all Pydantic models in a module that have json_schema_extra examples."""
    models = []

    for name, obj in inspect.getmembers(module):
        if not inspect.isclass(obj):
            continue
        if not issubclass(obj, BaseModel):
            continue
        if obj is BaseModel:
            continue

        # Check for json_schema_extra with example
        config = getattr(obj, "model_config", {})
        if not config:
            # Try legacy Config class
            legacy_config = getattr(obj, "Config", None)
            if legacy_config:
                config = getattr(legacy_config, "json_schema_extra", {})

        if isinstance(config, dict):
            example = config.get("json_schema_extra", {}).get("example")
        else:
            example = None

        # Also check legacy Config.json_schema_extra
        if not example:
            legacy_config = getattr(obj, "Config", None)
            if legacy_config:
                schema_extra = getattr(legacy_config, "json_schema_extra", {})
                if isinstance(schema_extra, dict):
                    example = schema_extra.get("example")

        if example:
            models.append((name, obj, example))

    return models


# Collect all models with examples from response modules
RESPONSE_MODELS = get_models_with_examples(responses)
BACKTEST_MODELS = get_models_with_examples(backtest)
ALL_MODELS = RESPONSE_MODELS + BACKTEST_MODELS


class TestResponseExamplesConformToSchema:
    """Verify all response examples are valid according to their schemas."""

    @pytest.mark.parametrize(
        "model_name,model_class,example",
        ALL_MODELS,
        ids=[m[0] for m in ALL_MODELS],
    )
    def test_example_validates_against_schema(
        self, model_name: str, model_class: type[BaseModel], example: dict
    ):
        """
        Each model's example should successfully validate against the model.

        This catches:
        - Missing required fields in examples
        - Wrong field types in examples
        - Extra fields not in schema (if model is strict)
        - Renamed/removed fields that examples still reference
        """
        try:
            # Attempt to create an instance from the example
            instance = model_class.model_validate(example)

            # Verify round-trip: model -> dict -> model
            as_dict = instance.model_dump()
            model_class.model_validate(as_dict)

        except ValidationError as e:
            pytest.fail(
                f"{model_name} example does not conform to schema:\n"
                f"Example: {example}\n"
                f"Validation errors:\n{e}"
            )

    @pytest.mark.parametrize(
        "model_name,model_class,example",
        ALL_MODELS,
        ids=[m[0] for m in ALL_MODELS],
    )
    def test_example_has_all_required_fields(
        self, model_name: str, model_class: type[BaseModel], example: dict
    ):
        """Verify examples include all required (non-optional) fields."""
        required_fields = set()

        for field_name, field_info in model_class.model_fields.items():
            # Field is required if it has no default and isn't Optional
            if field_info.is_required():
                required_fields.add(field_name)

        example_fields = set(example.keys())
        missing = required_fields - example_fields

        if missing:
            pytest.fail(
                f"{model_name} example is missing required fields: {missing}\n"
                f"Example has: {example_fields}\n"
                f"Required: {required_fields}"
            )


class TestOpenAPISpecValidity:
    """Verify the OpenAPI spec itself is valid."""

    def test_openapi_spec_is_valid_json(self):
        """The generated OpenAPI spec should be valid JSON."""
        from main import app

        openapi = app.openapi()

        assert isinstance(openapi, dict)
        assert "openapi" in openapi
        assert "paths" in openapi
        assert "components" in openapi

    def test_openapi_spec_has_info(self):
        """OpenAPI spec should have required info section."""
        from main import app

        openapi = app.openapi()

        assert "info" in openapi
        assert "title" in openapi["info"]
        assert "version" in openapi["info"]

    def test_all_paths_have_responses(self):
        """Every endpoint should have at least one response defined."""
        from main import app

        openapi = app.openapi()

        for path, methods in openapi["paths"].items():
            for method, details in methods.items():
                if method in ("get", "post", "put", "patch", "delete"):
                    assert "responses" in details, (
                        f"{method.upper()} {path} has no responses defined"
                    )
                    assert len(details["responses"]) > 0, (
                        f"{method.upper()} {path} has empty responses"
                    )

    def test_response_schemas_reference_valid_components(self):
        """All $ref in responses should point to existing components."""
        from main import app

        openapi = app.openapi()
        components = openapi.get("components", {}).get("schemas", {})

        for path, methods in openapi["paths"].items():
            for method, details in methods.items():
                if method not in ("get", "post", "put", "patch", "delete"):
                    continue

                for _status_code, response in details.get("responses", {}).items():
                    content = response.get("content", {})
                    for _media_type, media_details in content.items():
                        schema = media_details.get("schema", {})
                        ref = schema.get("$ref")

                        if ref and ref.startswith("#/components/schemas/"):
                            schema_name = ref.split("/")[-1]
                            assert schema_name in components, (
                                f"{method.upper()} {path} references unknown schema: {schema_name}"
                            )
