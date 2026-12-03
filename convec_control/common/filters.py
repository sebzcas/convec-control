from django.contrib.postgres.fields import ArrayField
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import models
from django.db.models import functions
from rest_framework.exceptions import ValidationError as DRFValidationError
import django_filters
import json


DEFAULT_EXCLUDE_FIELDS = {
    "password",
    "secret",
    "token",
}


def _parse_json(value):
    """Parse JSON values provided in URL parameters."""
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        raise DRFValidationError("Invalid JSON filter value. Please provide valid JSON.")


def _parse_array_value(field, value):
    """Convert comma-separated URL parameters into PostgreSQL array lookup values."""
    base_field = field.base_field

    try:
        return [base_field.to_python(item) for item in value.split(",")]
    except (TypeError, ValueError, DjangoValidationError):
        raise DRFValidationError(f"Invalid value for array field '{field.name}'.")


def _make_json_filter(field_name, lookup):
    def filter_json(queryset, name, value):
        if lookup == "like":
            queryset = queryset.annotate(_json_text=functions.Cast(field_name, output_field=models.TextField()))
            return queryset.filter(_json_text__icontains=value)

        if lookup == "has_key":
            return queryset.filter(**{f"{field_name}__has_key": value})

        if lookup in {"has_keys", "has_any_keys"}:
            keys = [key.strip() for key in value.split(",") if key.strip()]
            if not keys:
                raise DRFValidationError("At least one JSON key must be provided.")

            if lookup == "has_keys":
                # all keys exist
                query = models.Q()
                for key in keys:
                    query &= models.Q(**{f"{field_name}__has_key": key})
                return queryset.filter(query)

            # at least one key exists
            query = models.Q()
            for key in keys:
                query |= models.Q(**{f"{field_name}__has_key": key})
            return queryset.filter(query)

        if lookup == "contains":
            parsed = _parse_json(value)
            return queryset.filter(**{f"{field_name}__contains": parsed})

        raise DRFValidationError(f"Unsupported JSON lookup: {lookup}")

    return django_filters.CharFilter(method=filter_json)


def _make_array_filter(field, lookup):
    field_name = field.name

    def filter_array(queryset, name, value):
        values = _parse_array_value(field, value)
        if lookup == "contains":
            return queryset.filter(**{f"{field_name}__contains": values})
        return queryset.filter(**{f"{field_name}__overlap": values})

    return django_filters.CharFilter(method=filter_array)


def build_filterset(model, exclude_fields=None):
    """
    Automatically generate a FilterSet for a Django Model.
    Regular fields: exact
    Date and numeric fields: exact, gte, lte
    JSONField: exact match for the entire JSON object/value.
    PostgreSQL ArrayField：contains、overlap
    """
    excluded = DEFAULT_EXCLUDE_FIELDS | set(exclude_fields or ())
    declared_filters = {}
    meta_fields = {}

    range_field_types = (
        models.DateField,
        models.DateTimeField,
        models.IntegerField,
        models.FloatField,
        models.DecimalField,
        models.DurationField,
    )

    for field in model._meta.get_fields():
        # Process only concrete database fields directly owned by the current model.
        if not getattr(field, "concrete", False):
            continue
        if getattr(field, "auto_created", False):
            continue
        if getattr(field, "many_to_many", False):
            continue
        if getattr(field, "is_relation", False):
            continue
        if field.name in excluded:
            continue

        if isinstance(field, models.JSONField):
            for lookup in ("like", "has_key", "has_keys", "has_any_keys", "contains"):
                filter_name = field.name if lookup == "contains" else f"{field.name}__{lookup}"
                declared_filters[filter_name] = _make_json_filter(field.name, lookup)
            continue
        
        if isinstance(field, ArrayField):
            declared_filters[f"{field.name}__contains"] = _make_array_filter(field, "contains")
            declared_filters[f"{field.name}__overlap"] = _make_array_filter(field, "overlap")
            continue

        lookups = ["exact"]
        if isinstance(field, range_field_types):
            lookups.extend(["gte", "lte"])

        meta_fields[field.name] = lookups

    meta = type("Meta", (), {"model": model, "fields": meta_fields})
    return type(f"{model.__name__}AutoFilter", (django_filters.FilterSet,), {**declared_filters, "Meta": meta})


class AutoFilterBackend(django_filters.rest_framework.DjangoFilterBackend):
    def get_filterset_class(self, view, queryset=None):
        # An explicitly specified FilterSet takes precedence, allowing individual APIs to customize their behavior.
        if getattr(view, "filterset_class", None) is not None:
            return super().get_filterset_class(view, queryset)

        if getattr(view, "filterset_fields", None) is not None:
            return super().get_filterset_class(view, queryset)

        if queryset is None:
            queryset = self.get_queryset(view)

        if queryset is None:
            return None

        return build_filterset(queryset.model, exclude_fields=getattr(view, "filter_exclude_fields", None))
