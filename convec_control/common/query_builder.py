import json
from collections.abc import Mapping

from django.contrib.postgres.fields import ArrayField
from django.core.exceptions import FieldDoesNotExist, ValidationError as DjangoValidationError
from django.db import models
from django.db.models import F, TextField
from django.db.models.functions import Cast
from rest_framework.exceptions import ValidationError

# Query Parameter                                     ORM Lookup Semantics
# ?status=OFFLINE                                     Exact match on status.
# ?created_at__gte=2026-10-01T00:00:00Z               Creation time greater than or equal to the specified timestamp.
# ?created_at__lte=2026-10-15T23:59:59Z               Creation time less than or equal to the specified timestamp.
# ?retry_count__gte=2                                 Retry count greater than or equal to 2.
# ?groups__contains=worker-a                          Array contains worker-a.
# ?groups__overlap=worker-a,worker-b                  Array contains at least one of the specified elements.
# ?parameters__like=openstack                         Case-insensitive search for openstack in the serialized JSON text.
# ?parameters__has_key=region                         Check whether the region key exists.
# ?parameters__has_any_keys=region,provider           Check whether at least one of the region or provider keys exists.
# ?parameters__has_keys=region,provider               Check whether both the region and provider keys exist.
# ?parameters__contains=%7B%22A%22%3A%22x%22%7D       JSON contains {"A":"x"}.
# ?parameters__contains=%7B%22B%22%3A%5B%22x%22%5D%7D JSON contains {"B":["x"]}.

# Lookup operators allowed for regular fields.
SCALAR_OPERATORS = {"exact", "gte", "lte"}

# Lookup operators allowed for PostgreSQL ArrayField.
ARRAY_OPERATORS = {"exact", "contains", "overlap"}

# Lookup operators allowed for Django JSONField.
JSON_OPERATORS = {
    "exact",
    "contains",
    "has_key",
    "has_any_keys",
    "has_keys",
    "like",
}

# Limit input length to prevent excessively long parameters from affecting query performance.
MAX_QUERY_VALUE_LENGTH = 4096
MAX_ARRAY_ITEMS = 100
MAX_JSON_DEPTH = 20


def _bad_request(message: str, field: str | None = None):
    """Generate a unified DRF 400 validation error."""
    detail = {field: [message]} if field else {"query": [message]}
    raise ValidationError(detail)


def _get_model_field(model_class, field_name: str):
    """Allow only direct model fields; do not automatically expose arbitrary deep lookups through related objects."""
    if "__" in field_name or field_name.startswith("_"):
        _bad_request("Unsupported query field.", field_name)

    try:
        field = model_class._meta.get_field(field_name)
    except FieldDoesNotExist:
        _bad_request("Unknown query field.", field_name)

    # Do not expose arbitrary traversal of reverse relations or related fields.
    if field.is_relation and not field.many_to_one and not field.one_to_one:
        _bad_request("Unsupported relational query field.", field_name)

    return field


def _split_csv(value: str, field_name: str) -> list[str]:
    """Parse comma-separated query parameters."""
    values = [item.strip() for item in value.split(",")]

    if not values or any(not item for item in values):
        _bad_request("Expected a comma-separated list of non-empty values.", field_name)

    if len(values) > MAX_ARRAY_ITEMS:
        _bad_request(
            f"At most {MAX_ARRAY_ITEMS} values are allowed.",
            field_name,
        )

    return values


def _parse_json(value: str, field_name: str):
    """Parse JSON query parameters while limiting their size and nesting depth."""
    if len(value) > MAX_QUERY_VALUE_LENGTH:
        _bad_request("Query value is too long.", field_name)

    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        _bad_request("Expected valid JSON.", field_name)

    def check_depth(item, depth=0):
        if depth > MAX_JSON_DEPTH:
            _bad_request("JSON nesting is too deep.", field_name)

        if isinstance(item, dict):
            for key, child in item.items():
                if not isinstance(key, str):
                    _bad_request("JSON object keys must be strings.", field_name)
                check_depth(child, depth + 1)
        elif isinstance(item, list):
            if len(item) > MAX_ARRAY_ITEMS:
                _bad_request("JSON array contains too many items.", field_name)
            for child in item:
                check_depth(child, depth + 1)

    check_depth(parsed)
    return parsed


def _convert_scalar(field, value: str, field_name: str):
    """Use Django model fields for basic type conversion and validation."""
    if value == "":
        _bad_request("Empty values are not allowed.", field_name)

    if len(value) > MAX_QUERY_VALUE_LENGTH:
        _bad_request("Query value is too long.", field_name)

    # The string "null" is not automatically converted to SQL NULL.
    # If querying NULL is needed in the future, design a dedicated isnull parameter.
    try:
        converted = field.to_python(value)
        field.run_validators(converted)
        return converted
    except (DjangoValidationError, TypeError, ValueError, OverflowError):
        _bad_request("Invalid value for this field.", field_name)


def _convert_array_item(array_field: ArrayField, value: str, field_name: str):
    """Convert array elements according to the ArrayField's base_field."""
    return _convert_scalar(array_field.base_field, value, field_name)


def _allowed_operators(field) -> set[str]:
    """Restrict lookup operators according to the field type."""
    if isinstance(field, ArrayField):
        return ARRAY_OPERATORS

    if isinstance(field, models.JSONField):
        return JSON_OPERATORS

    return SCALAR_OPERATORS


def _build_filter(field, field_name: str, operator: str, raw_value: str):
    """
    Returns:
      - Regular ORM lookup conditions; or
      - Special information required for fuzzy text searches on JSON fields.
    """
    if isinstance(field, ArrayField):
        if operator == "contains":
            # For PostgreSQL arrays, contains requires the right-hand value to be an array.
            value = [_convert_array_item(field, raw_value, field_name)]
            return {f"{field_name}__contains": value}

        if operator == "overlap":
            values = _split_csv(raw_value, field_name)
            converted = [
                _convert_array_item(field, item, field_name)
                for item in values
            ]
            return {f"{field_name}__overlap": converted}

        if operator == "exact":
            values = _split_csv(raw_value, field_name)
            converted = [
                _convert_array_item(field, item, field_name)
                for item in values
            ]
            return {f"{field_name}__exact": converted}

    if isinstance(field, models.JSONField):
        if operator == "like":
            if not raw_value:
                _bad_request("Search text cannot be empty.", field_name)
            if len(raw_value) > MAX_QUERY_VALUE_LENGTH:
                _bad_request("Query value is too long.", field_name)

            # Use a unique alias to avoid conflicts when performing LIKE queries on multiple JSON fields.
            alias = f"_query_json_text_{field_name}"
            return "json_like", alias, field_name, raw_value

        if operator in {"has_key", "has_any_keys", "has_keys"}:
            if operator == "has_key":
                if not raw_value:
                    _bad_request("JSON key cannot be empty.", field_name)
                return {f"{field_name}__has_key": raw_value}

            keys = _split_csv(raw_value, field_name)
            if operator == "has_any_keys":
                return {f"{field_name}__has_any_keys": keys}
            return {f"{field_name}__has_keys": keys}

        if operator in {"contains", "exact"}:
            value = _parse_json(raw_value, field_name)
            if operator == "contains" and not isinstance(value, (dict, list)):
                _bad_request(
                    "JSON contains expects an object or array.",
                    field_name,
                )
            return {f"{field_name}__{operator}": value}

    # Regular fields: exact match, lower bound, and upper bound.
    value = _convert_scalar(field, raw_value, field_name)
    lookup = "exact" if operator == "exact" else operator
    return {f"{field_name}__{lookup}": value}


def apply_query_filters(
    queryset,
    params,
    *,
    filter_fields: Mapping[str, set[str]],
):
    """
    Filter a QuerySet using the filter_fields whitelist.

    Example:
        filter_fields = {
            "status": {"exact"},
            "created_at": {"gte", "lte"},
            "retry_count": {"gte", "lte", "exact"},
            "groups": {"contains", "overlap"},
            "parameters": {
                "like", "has_key", "has_any_keys", "has_keys", "contains"
            },
        }
    """
    model_class = queryset.model
    allowed_fields = set(filter_fields)
    json_like_filters = []

    for param_name, raw_value in params.items():
        # Pagination, sorting, and other parameters are handled by their respective components.
        if param_name in {"page", "page_size", "ordering"}:
            continue

        if param_name not in allowed_fields:
            # Support the field__operator format, but accept only explicitly configured fields.
            if "__" not in param_name:
                _bad_request("Filtering by this field is not allowed.", param_name)

            field_name, operator = param_name.rsplit("__", 1)
        else:
            field_name, operator = param_name, "exact"

        if field_name not in allowed_fields:
            _bad_request("Filtering by this field is not allowed.", field_name)

        permitted = filter_fields[field_name]
        if operator not in permitted:
            _bad_request("This operator is not allowed for the field.", param_name)

        field = _get_model_field(model_class, field_name)

        # The whitelist configuration must also comply with field-type restrictions;
        # do not rely solely on correct configuration by the developer.
        if operator not in _allowed_operators(field):
            _bad_request("This operator is incompatible with the field type.", param_name)

        condition = _build_filter(field, field_name, operator, raw_value)

        if isinstance(condition, tuple) and condition[0] == "json_like":
            json_like_filters.append(condition)
        else:
            queryset = queryset.filter(**condition)

    # Perform text-based fuzzy matching on JSONFields.
    # Use a separate alias for each field to allow simultaneous queries across multiple JSONFields.
    for _, alias, field_name, value in json_like_filters:
        queryset = queryset.annotate(
            **{alias: Cast(F(field_name), output_field=TextField())}
        ).filter(**{f"{alias}__icontains": value})

    return queryset
