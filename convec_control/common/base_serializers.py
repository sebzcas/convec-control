from rest_framework import serializers
from django.db import models
from drf_spectacular.utils import extend_schema_field


@extend_schema_field({"type": "object", "additionalProperties": True, "example": {}})
class JSONObjectField(serializers.JSONField):
    default_error_messages = {
        "not_object": 'Expected a JSON object, e.g. {{"key": "value"}}.',
    }

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if value and not isinstance(value, dict):
            self.fail("not_object")
        return value


@extend_schema_field({"type": "string", "format": "date-time", "nullable": True, "example": None})
class NullableDateTimeField(serializers.DateTimeField):
    pass


@extend_schema_field({"type": "string", "nullable": True, "example": None})
class NullableStringField(serializers.CharField):
    pass


@extend_schema_field({"type": "array", "items": {"type": "string"}, "example": []})
class NullableStringListField(serializers.ListField):
    child = serializers.CharField()
    default = list
    required = False
    allow_empty = True


@extend_schema_field({"type": "array", "items": {}, "example": []})
class NullableListField(serializers.ListField):
    default = list
    required = False
    allow_empty = True


class BaseModelSerializer(serializers.ModelSerializer):
    serializer_field_mapping = {
        **serializers.ModelSerializer.serializer_field_mapping,
        models.JSONField: JSONObjectField,
    }

    def get_fields(self):
        fields = super().get_fields()

        if "deleted_at" in fields:
            fields["deleted_at"] = NullableDateTimeField(required=False, allow_null=True)

        if "deleted_by" in fields:
            fields["deleted_by"] = NullableStringField(required=False, allow_null=True)

        return fields


class DeleteSerializer(serializers.Serializer):
    id = serializers.IntegerField(required=False)
    ids = serializers.ListField(
        child=serializers.IntegerField(),
        required=False,
        allow_empty=False,
    )
    soft_delete = serializers.BooleanField(default=True)

    def validate(self, attrs):
        if ("id" in attrs) == ("ids" in attrs):
            raise serializers.ValidationError("Provide either 'id' or 'ids', but not both.")
        return attrs
