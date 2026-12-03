from django.db import models
from rest_framework.views import APIView
from rest_framework.exceptions import NotFound, ValidationError
import django.db.transaction
import django.contrib.postgres.fields
import django.utils.timezone

from convec_control.common.base_serializers import DeleteSerializer
from convec_control.common.base_response import SuccessResponse
from convec_control.common.pagination import BasePagination
from convec_control.common.query_builder import apply_query_filters


class BaseViews(APIView):
    model_class = None
    serializer_class = None

    # Allowed fields and lookup operators.
    filter_fields = {}

    # Fields allowed for sorting.
    ordering_fields = ()

    # Default ordering. Stable ordering is recommended, e.g. ("-created_at", "-id").
    default_ordering = ("-created_at", "-id")

    pagination_class = BasePagination

    # The primary key is passed through the pk parameter in the URL by default.
    lookup_url_kwarg = "pk"

    # Allow querying all supported fields by default.
    exclude_filter_fields = {"password", "secret", "token"}

    # Override the default rules only when necessary.
    custom_filter_fields = {}

    def get_filter_fields(self):
        """
        Automatically generate query fields and lookup operators based on Model field types.
        custom_filter_fields is used to override the default rules.
        """

        filter_fields = {}

        for field in self.model_class._meta.get_fields():
            # Exclude reverse relations, relationship fields, and other fields unsuitable for direct querying.
            if not isinstance(field, models.Field):
                continue

            name = field.name

            if name in self.exclude_filter_fields:
                continue

            # Support only explicitly handled field types by default.
            if isinstance(field, django.contrib.postgres.fields.ArrayField):
                filter_fields[name] = {"exact", "contains", "overlap"}

            elif isinstance(field, models.JSONField):
                filter_fields[name] = {"exact", "contains", "has_key", "has_any_keys", "has_keys", "like"}

            elif isinstance(field, (models.CharField, models.TextField)):
                filter_fields[name] = {"exact", "contains", "like"}

            elif isinstance(field, (
                    models.DateField, models.DateTimeField,
                    models.IntegerField, models.FloatField, models.DecimalField)):
                filter_fields[name] = {"exact", "gte", "lte"}

            elif isinstance(field, (models.BooleanField, models.UUIDField)):
                filter_fields[name] = {"exact"}

        # Custom configurations take precedence over automatically generated rules.
        filter_fields.update(self.custom_filter_fields)

        return filter_fields

    def get_queryset(self):
        if self.model_class is None:
            raise NotImplementedError("model_class is required.")

        return self.model_class.objects.all()

    def get_serializer(self, *args, **kwargs):
        if self.serializer_class is None:
            raise NotImplementedError("serializer_class is required.")

        return self.serializer_class(*args, **kwargs)

    def success(self, data=None, message="success", status_code=200):
        return SuccessResponse(data=data, message=message, status_code=status_code)

    def filter_queryset(self, queryset):
        return apply_query_filters(
            queryset=queryset,
            params=self.request.query_params,
            filter_fields=self.get_filter_fields(),
        )

    def apply_ordering(self, queryset):
        if not (ordering := self.request.query_params.get("ordering")):
            return queryset.order_by(*self.default_ordering)

        allowed_fields = set(self.ordering_fields or ())
        fields = [field.strip() for field in ordering.split(",")]

        if len(fields) > 5:
            raise ValidationError({"ordering": "At most 5 ordering fields are allowed."})

        for field in fields:
            if (field_name := field.lstrip("-")) not in allowed_fields:
                raise ValidationError({"ordering": f"Ordering by '{field_name}' is not allowed."})

        return queryset.order_by(*fields)

    def get_object(self):
        pk = self.kwargs.get(self.lookup_url_kwarg) or self.request.data.get("id")
        if pk is None:
            raise NotFound("Resource identifier is required.")

        queryset = self.get_queryset()

        try:
            instance = queryset.get(pk=pk)
        except self.model_class.DoesNotExist:
            raise NotFound("Resource not found.")

        self.check_object_permissions(self.request, instance)
        return instance

    # -------------------------
    # GET: List / Retrieve
    # -------------------------
    def get(self, request, *args, **kwargs):
        if self.lookup_url_kwarg in kwargs:
            instance = self.get_object()
            serializer = self.get_serializer(instance)
            return self.success(data=serializer.data)

        queryset = self.get_queryset()
        queryset = self.filter_queryset(queryset)
        queryset = self.apply_ordering(queryset)

        paginator = self.pagination_class()
        page = paginator.paginate_queryset(queryset, request, view=self)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            pagination_data = paginator.get_paginated_response(serializer.data)
            return self.success(data=pagination_data)

        serializer = self.get_serializer(queryset, many=True)
        return self.success(data={"items": serializer.data})

    # -------------------------
    # POST: Create
    # -------------------------
    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        with django.db.transaction.atomic():
            instance = serializer.save()

        output = self.get_serializer(instance)

        return self.success(data=output.data, message="created", status_code=201)

    # -------------------------
    # PUT: Full Update
    # -------------------------
    def put(self, request, *args, **kwargs):
        instance = self.get_object()

        serializer = self.get_serializer(instance, data=request.data, partial=False)
        serializer.is_valid(raise_exception=True)

        with django.db.transaction.atomic():
            instance = serializer.save()

        output = self.get_serializer(instance)

        return self.success(data=output.data, message="updated")

    # -------------------------
    # PATCH: Partial Update
    # -------------------------
    def patch(self, request, *args, **kwargs):
        instance = self.get_object()

        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)

        with django.db.transaction.atomic():
            instance = serializer.save()

        output = self.get_serializer(instance)

        return self.success(data=output.data, message="updated")

    # -------------------------
    # DELETE: Delete
    # -------------------------
    def delete(self, request, *args, **kwargs):
        instance = self.get_object()

        soft_delete = request.query_params.get("soft_delete", "true").lower()
        if soft_delete not in ("true", "false"):
            raise ValidationError({"soft_delete": "Must be 'true' or 'false'."})

        with django.db.transaction.atomic():
            if soft_delete == "true":
                instance.deleted_at = django.utils.timezone.now()
                instance.deleted_by = request.user.id
                instance.save(update_fields=["deleted_at", "deleted_by"])
            else:
                instance.delete()

        return self.success(data={"id": instance.pk}, message="deleted")

    # -------------------------
    # DELETE: Bulk Delete
    # -------------------------
    def bulk_delete(self, request, *args, **kwargs):
        serializer = DeleteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        ids = [data["id"]] if "id" in data else data["ids"]
        soft_delete = data["soft_delete"]

        with django.db.transaction.atomic():
            queryset = self.model_class.objects.filter(id__in=ids, deleted_at__isnull=True)

            missing_ids = set(ids) - {x.pk for x in list(queryset)}
            if missing_ids:
                raise ValidationError({"ids": f"Workers not found: {sorted(missing_ids)}"})

            if soft_delete:
                queryset.update(deleted_at=django.utils.timezone.now(), deleted_by=request.user.id)
            else:
                queryset.delete()

        return self.success(data={"ids": ids}, message="deleted")


class RequestUtils:
    @staticmethod
    def get_request_data(request, *, allow_list=False):
        data = request.data
        valid_types = (dict, list) if allow_list else (dict,)

        if not isinstance(data, valid_types):
            expected = "a JSON object or array" if allow_list else "a JSON object"
            raise ValidationError({"detail": f"Request body must be {expected}."})

        return data

    @staticmethod
    def get_query_params(request) -> dict:
        return {key: value for key, value in request.query_params.items() if value}

    @staticmethod
    def validate_required_fields(
            request_data: dict | str, required_fields: list | tuple | str,
            error_message: str = "This field is required."):
        required_fields = [required_fields] if isinstance(required_fields, str) else required_fields
        for field in required_fields:
            if field not in request_data:
                raise ValidationError({field: error_message})

    @staticmethod
    def validate_excluded_fields(
            request_data: dict | str, excluded_fields:  list | tuple | str,
            error_message: str = "This field is forbidden."):
        excluded_fields = [excluded_fields] if isinstance(excluded_fields, str) else excluded_fields
        for field in excluded_fields:
            if field in request_data:
                raise ValidationError({field: error_message})
