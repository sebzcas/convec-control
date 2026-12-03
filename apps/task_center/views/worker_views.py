from rest_framework.exceptions import ValidationError
from drf_spectacular.utils import extend_schema
import django.db.transaction
import django.utils.timezone

from apps.task_center.models import Worker, TaskDefinition, Task, Schedule, TaskInstance
from apps.task_center.serializers import WorkerSerializer, TaskDefinitionSerializer
from apps.task_center.services.policy import validate_policies
from convec_control.common.base_views import BaseViews, RequestUtils
from convec_control.common.exceptions import ConflictError


class WorkerViews(BaseViews):
    model_class = Worker
    serializer_class = WorkerSerializer

    exclude_filter_fields = {}

    # @extend_schema(summary="", responses=WorkerSerializer(many=True))
    # def get(self, request, *args, **kwargs):
    #     if kwargs.get("pk") is not None:
    #         return super().get(request, *args, **kwargs)
    #
    #     queryset = self.get_queryset()
    #     queryset = self.filter_queryset(queryset)
    #     queryset = self.apply_ordering(queryset)
    #     paginator = self.pagination_class()
    #     page = paginator.paginate_queryset(queryset, request, view=self)
    #
    #     workers = queryset if page is None else page
    #
    #     results = self.get_serializer(workers, many=True).data
    #
    #     pagination_data = paginator.get_paginated_response(results) if page is not None else {"items": results}
    #     return self.success(data=pagination_data)

    @extend_schema(description="")
    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        validated_data = serializer.validated_data

        RequestUtils.validate_required_fields(validated_data, ("name", "type", "config"))

        name = validated_data["name"]
        if Worker.objects.filter(name=name, deleted_at__isnull=True).exists():
            raise ValidationError({"name": f'"{name}" has already existed'})

        if isinstance(config := validated_data["config"], dict):
            RequestUtils.validate_required_fields(config, ("base_url",), 'This field is required in field `config`.')

        # resp = validate_worker_connectivity(worker_type, extra)
        # if resp["code"] >= 400:
        #     return ErrorResponse(code=resp["code"], msg=f"worker init failed with `worker_type` \"{worker_type}\""
        #                                                 f" and config {extra} -> %s" % resp["message"])

        with django.db.transaction.atomic():
            worker = serializer.save(
                name=name, type=validated_data["type"], groups=validated_data.get("groups"),
                config=config, enabled=True,
                status=Worker.Status.OFFLINE, heartbeat_at=None
            )

        output = self.get_serializer(worker)

        return self.success(data=output.data, message="created", status_code=201)

    @extend_schema(description="")
    def patch(self, request, *args, **kwargs):
        worker = self.get_object()

        serializer = self.get_serializer(worker, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)

        validated_data = serializer.validated_data

        if name := validated_data.get("name"):
            if Worker.objects.filter(name=name, deleted_at__isnull=True).exists():
                raise ValidationError({"name": f'"{name}" has already existed'})

        if "type" in validated_data and "config" not in validated_data:
            raise ValidationError({"config": "`config` is required when trying to modify `type`"})
        if "type" in validated_data or "config" in validated_data:
            worker_type = validated_data.get("type", worker.type)
            config = validated_data.get("config", worker.config)
            if isinstance(config, dict):
                RequestUtils.validate_required_fields(
                    config, ("base_url",), "This field is required in field `config`.")

            # resp = validate_worker_connectivity(worker_type, extra)
            # if resp["code"] >= 400:
            #     return ErrorResponse(code=resp["code"], msg=f"worker init failed with `worker_type` \"{worker_type}\""
            #                                                 f" and config {extra} -> %s" % resp["message"])

        with django.db.transaction.atomic():
            worker = serializer.save(
                updated_by=request.user.id,
                updated_at=django.utils.timezone.now(),
            )

        output = self.get_serializer(worker)

        return self.success(data=output.data, message="updated")

    @extend_schema(description="")
    def delete(self, request, *args, **kwargs):
        return super().delete(request, *args, **kwargs)


class TaskDefinitionViews(BaseViews):
    model_class = TaskDefinition
    serializer_class = TaskDefinitionSerializer

    exclude_filter_fields = {}

    @extend_schema(summary="", responses=TaskDefinitionSerializer(many=True))
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    @extend_schema(description="")
    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        validated_data = serializer.validated_data

        RequestUtils.validate_required_fields(validated_data, ("definition_key",))

        if config := (validated_data.get("config") or dict()):
            validate_policies(config)

        with django.db.transaction.atomic():
            task_definition = serializer.save()

        output = self.get_serializer(task_definition)

        return self.success(data=output.data, message="created", status_code=201)

    @extend_schema(description="")
    def patch(self, request, *args, **kwargs):
        task_definition = self.get_object()

        serializer = self.get_serializer(task_definition, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)

        validated_data = serializer.validated_data

        if validated_data.get("handler_key") != task_definition.handler_key:
            # restrict modify `TaskInstance` that in active status
            if TaskInstance.objects.filter(
                    task_definition_id=task_definition.id, status__in=TaskInstance.Status.active_statuses(),
                    deleted_at__isnull=True
            ).exists():
                raise ConflictError("Cannot modify TaskDefinition.handler_key while TaskInstances are active.")

        with django.db.transaction.atomic():
            task_definition = serializer.save(
                updated_by=request.user.id,
                updated_at=django.utils.timezone.now(),
            )

        output = self.get_serializer(task_definition)

        return self.success(data=output.data, message="updated")

    @extend_schema(description="")
    def delete(self, request, *args, **kwargs):
        task_definition = self.get_object()

        soft_delete = request.query_params.get("soft_delete", "true").lower()
        if soft_delete not in ("true", "false"):
            raise ValidationError({"soft_delete": "Must be 'true' or 'false'."})

        # restrict delete `Task` that includes all type in "TASK" and "BATCH"
        if Task.objects.filter(
                type__in=(Task.Type.TASK, Task.Type.BATCH), definition_id=task_definition.id,
                deleted_at__isnull=True
        ).exists():
            raise ConflictError(f'Cannot delete TaskDefinition while related Tasks exist.')

        # restrict delete `TaskInstance` that in active status
        if TaskInstance.objects.filter(
                task_definition_id=task_definition.id, status__in=TaskInstance.Status.active_statuses(),
                deleted_at__isnull=True
        ).exists():
            raise ConflictError("Cannot delete TaskDefinition while TaskInstances are active.")

        with django.db.transaction.atomic():
            if soft_delete == "true":
                task_definition.deleted_at = django.utils.timezone.now()
                task_definition.deleted_by = request.user.id
                task_definition.save(update_fields=["deleted_at", "deleted_by"])
            else:
                task_definition.delete()

        return self.success(data={"id": task_definition.pk}, message="deleted")
