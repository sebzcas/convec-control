from rest_framework.exceptions import ValidationError, NotFound
from drf_spectacular.utils import extend_schema
import django.db.transaction
import django.utils.timezone

from apps.task_center.services.policy import validate_policies
from apps.task_center.models import (
    TaskDefinition,
    Task, Schedule, TaskInstance, TaskExecution,
    HistoryTaskInstance, HistoryTaskExecution)
from apps.task_center.serializers import (
    TaskSerializer, TaskInstanceSerializer, TaskExecutionSerializer,
    HistoryTaskInstanceSerializer, HistoryTaskExecutionSerializer)
from convec_control.common.base_views import BaseViews, RequestUtils
from convec_control.common.exceptions import ConflictError


class TaskViews(BaseViews):
    model_class = Task
    serializer_class = TaskSerializer

    @extend_schema(description="")
    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        validated_data = serializer.validated_data

        RequestUtils.validate_required_fields(validated_data, ("definition_id", "type"))
        definition_id = validated_data["definition_id"]
        task_type = validated_data["type"]

        if config := (validated_data.get("config") or dict()):
            validate_policies(config)

        if task_type in (Task.Type.TASK, Task.Type.BATCH) and not TaskDefinition.objects.filter(
                id=definition_id, deleted_at__isnull=True
        ).exists():
            raise NotFound(f'TaskDefinition {definition_id} does not exist or has been deleted.')

        with django.db.transaction.atomic():
            instance = serializer.save()

        output = self.get_serializer(instance)

        return self.success(data=output.data, message="created", status_code=201)

    @extend_schema(description="")
    def patch(self, request, *args, **kwargs):
        task = self.get_object()

        serializer = self.get_serializer(task, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)

        validated_data = serializer.validated_data

        if (definition_id := validated_data.get("definition_id")) != task.definition_id:
            if task.type in (Task.Type.TASK, Task.Type.BATCH) and not TaskDefinition.objects.filter(
                    id=definition_id, deleted_at__isnull=True
            ).exists():
                raise NotFound(f'TaskDefinition {definition_id} does not exist or has been deleted.')

            # restrict modify `TaskInstance` that in active status
            if TaskInstance.objects.filter(
                    task_definition_id=task.definition_id, status__in=TaskInstance.Status.active_statuses(),
                    deleted_at__isnull=True
            ).exists():
                raise ConflictError("Cannot modify Task.definition_id while TaskInstances are active.")

        with django.db.transaction.atomic():
            task = serializer.save(
                updated_by=request.user.id,
                updated_at=django.utils.timezone.now(),
            )

        output = self.get_serializer(task)

        return self.success(data=output.data, message="updated")

    @extend_schema(description="")
    def delete(self, request, *args, **kwargs):
        task = self.get_object()

        soft_delete = request.query_params.get("soft_delete", "true").lower()
        if soft_delete not in ("true", "false"):
            raise ValidationError({"soft_delete": "Must be 'true' or 'false'."})

        # restrict delete `Schedule`
        if Schedule.objects.filter(task_id=task.id, deleted_at__isnull=True).exists():
            raise ConflictError(f'Cannot delete Task while related Schedules exist.')

        # restrict delete `TaskInstance` that in active status
        if TaskInstance.objects.filter(
                task_id=task.id, status__in=TaskInstance.Status.active_statuses(),
                deleted_at__isnull=True
        ).exists():
            raise ConflictError("Cannot delete Task while TaskInstances are active.")

        with django.db.transaction.atomic():
            if soft_delete == "true":
                task.deleted_at = django.utils.timezone.now()
                task.deleted_by = request.user.id
                task.save(update_fields=["deleted_at", "deleted_by"])
            else:
                task.delete()

        return self.success(data={"id": task.pk}, message="deleted")


class TaskInstanceViews(BaseViews):
    model_class = TaskInstance
    serializer_class = TaskInstanceSerializer


class TaskExecutionViews(BaseViews):
    model_class = TaskExecution
    serializer_class = TaskExecutionSerializer


class HistoryTaskInstanceViews(BaseViews):
    model_class = HistoryTaskInstance
    serializer_class = HistoryTaskInstanceSerializer


class HistoryTaskExecutionViews(BaseViews):
    model_class = HistoryTaskExecution
    serializer_class = HistoryTaskExecutionSerializer
