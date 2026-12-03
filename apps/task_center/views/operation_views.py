from rest_framework.exceptions import ValidationError, NotFound
from drf_spectacular.utils import extend_schema, OpenApiParameter
import django.forms.models
import django.db.transaction
import django.utils.timezone

from apps.task_center.controllers.scheduler import globalScheduler
from apps.task_center.models import (
    TaskDefinition,
    Task, Schedule, TaskInstance, TaskExecution)
from apps.task_center.serializers import (
    ScheduleSerializer, RunTaskSerializer, RunBatchSerializer, RetryTaskSerializer, CancelTaskSerializer)
from apps.task_center.controllers import task_orchestrator
from apps.task_center.services.policy import validate_policies
from convec_control.common.base_views import BaseViews, RequestUtils
from convec_control.common.base_response import SuccessResponse, ErrorResponse
from convec_control.common.exceptions import ConflictError


class ScheduleViews(BaseViews):
    model_class = Schedule
    serializer_class = ScheduleSerializer

    @extend_schema(
        summary="List or retrieve schedules",
        parameters=[
            OpenApiParameter(
                name="task_id", type=int, location=OpenApiParameter.QUERY,
                description="Filter schedules by task ID"),
            OpenApiParameter(
                name="task_type", type=str, location=OpenApiParameter.QUERY,
                description="Filter schedules by task type"),
        ],
        responses=ScheduleSerializer(many=True),
    )
    def get(self, request, *args, **kwargs):
        # Retrieve a single Schedule.
        if kwargs.get("pk") is not None:
            return super().get(request, *args, **kwargs)

        queryset = self.get_queryset()
        queryset = self.filter_queryset(queryset)

        # Filter by Task fields without an ORM relationship.
        task_id = request.query_params.get("task_id")
        task_type = request.query_params.get("task_type")

        if task_id is not None:
            queryset = queryset.filter(task_id=task_id)

        if task_type is not None:
            task_ids = Task.objects.filter(type=task_type, deleted_at__isnull=True).values_list("id", flat=True)
            queryset = queryset.filter(task_id__in=task_ids)

        queryset = self.apply_ordering(queryset)

        paginator = self.pagination_class()
        page = paginator.paginate_queryset(queryset, request, view=self)
        schedules = queryset if page is None else page

        # Fetch related Tasks in a single query.
        task_ids = {schedule.task_id for schedule in schedules if schedule.task_id is not None}
        tasks = Task.objects.filter(id__in=task_ids)
        task_map = {task.id: task for task in tasks}

        # Serialize schedules with their associated Task data.
        serializer = self.get_serializer(schedules, many=True, context={"task_map": task_map})
        results = serializer.data

        pagination_data = paginator.get_paginated_response(results) if page is not None else {"items": results}
        return self.success(data=pagination_data)

    @extend_schema(description="")
    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        validated_data = serializer.validated_data

        RequestUtils.validate_required_fields(validated_data, ("task_id", "trigger_type", "trigger_kwargs"))

        trigger_type = validated_data["trigger_type"]
        trigger_kwargs = validated_data["trigger_kwargs"]
        # resp = validate_trigger(trigger_type, trigger_kwargs)
        # if resp["code"] >= 400:
        #     raise ValidationError({"trigger_kwargs": ""})

        task_id = validated_data["task_id"]
        if not Task.objects.filter(id=task_id, deleted_at__isnull=True).exists():
            raise NotFound(f'Task {task_id} does not exist or has been deleted.')

        with django.db.transaction.atomic():
            schedule = serializer.save(
                name=validated_data.get("name"), task_id=task_id,
                trigger_type=trigger_type, trigger_kwargs=trigger_kwargs, enabled=True)
        if (resp := globalScheduler.run_schedule(schedule, run_once=False))["code"] >= 400:
            return ErrorResponse(code=resp["code"], message=resp["message"])

        enabled = validated_data.get("enabled", True)
        if not enabled:
            if (resp := globalScheduler.pause_schedule(schedule))["code"] >= 400:
                return ErrorResponse(code=resp["code"], message=resp["message"])

        output = self.get_serializer(schedule)

        return self.success(data=output.data, message="created", status_code=201)

    @extend_schema(description="")
    def patch(self, request, *args, **kwargs):
        schedule = self.get_object()

        serializer = self.get_serializer(schedule, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)

        validated_data = serializer.validated_data

        RequestUtils.validate_excluded_fields(validated_data, ("task_id",))

        # 1. check and modify contexts firstly

        # 2. then try to operate scheduler
        # modifiable config: trigger_type, trigger_kwargs, enabled
        trigger_type = schedule.trigger_type
        trigger_kwargs = schedule.trigger_kwargs
        if "trigger_type" in validated_data and "trigger_kwargs" not in validated_data:
            raise ValidationError({
                "trigger_kwargs": "`trigger_kwargs` is required when trying to modify `trigger_type`"})
        if "trigger_type" in validated_data or "trigger_kwargs" in validated_data:
            trigger_type = validated_data.get("trigger_type", trigger_type)
            trigger_kwargs = validated_data.get("trigger_kwargs", trigger_kwargs)
            if (resp := globalScheduler.modify_schedule(schedule, trigger_type, trigger_kwargs))["code"] >= 400:
                return ErrorResponse(code=resp["code"], message=resp["message"])
        # `enabled` here means whether to pause or resume the current schedule task
        enabled = validated_data.get("enabled", schedule.enabled)
        if enabled != schedule.enabled:
            if enabled:
                resp = globalScheduler.resume_schedule(schedule)
            else:
                resp = globalScheduler.pause_schedule(schedule)
            if resp["code"] >= 400:
                return ErrorResponse(code=resp["code"], message=resp["message"])

        # 3. finally modify this `Schedule`
        with django.db.transaction.atomic():
            schedule = serializer.save(
                updated_by=request.user.id,
                updated_at=django.utils.timezone.now(),
            )

        output = self.get_serializer(schedule)

        return self.success(data=output.data, message="updated")

    @extend_schema(description="")
    def delete(self, request, *args, **kwargs):
        schedule = self.get_object()

        soft_delete = request.query_params.get("soft_delete", "true").lower()
        if soft_delete not in ("true", "false"):
            raise ValidationError({"soft_delete": "Must be 'true' or 'false'."})

        task = Task.objects.filter(id=schedule.task_id, deleted_at__isnull=True).first()
        if not task:
            raise NotFound(f'Task {task.id} does not exist or has been deleted.')

        # 1. firstly, try to operate scheduler to remove job
        if (resp := globalScheduler.remove_schedule(schedule))["code"] >= 400:
            return ErrorResponse(code=resp["code"], message=resp["message"])

        # 2. then try to cascade delete `Task`
        # restrict delete `TaskInstance` that in active status
        if TaskInstance.objects.filter(
                task_id=task.id, status__in=TaskInstance.Status.active_statuses(),
                deleted_at__isnull=True
        ).exists():
            raise ConflictError("Cannot delete Task while TaskInstances are active.")

        # 3. finally delete this `Schedule` (actually it's already been deleted in globalScheduler.remove_schedule)
        with django.db.transaction.atomic():
            if soft_delete == "true":
                schedule.deleted_at = django.utils.timezone.now()
                schedule.deleted_by = request.user.id
                schedule.save(update_fields=["deleted_at", "deleted_by"])
            else:
                schedule.delete()

        return self.success(data={"id": schedule.pk}, message="deleted")


class RunTaskViews(BaseViews):
    serializer_class = RunTaskSerializer
    http_method_names = ["post"]

    @extend_schema(
        request=RunTaskSerializer,
        responses={200: ...},
    )
    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validated_data = serializer.validated_data

        task_definition_id = validated_data["task_definition_id"]

        if config := (validated_data.get("config") or dict()):
            validate_policies(config)

        if not TaskDefinition.objects.filter(id=task_definition_id, deleted_at__isnull=True).exists():
            raise NotFound(f'TaskDefinition {task_definition_id} does not exist or has been deleted.')

        resp = task_orchestrator.run_task(
            task_definition_id=task_definition_id,
            group=validated_data.get("group"),
            parameters=validated_data.get("parameters"),
            config=config,
            name=validated_data.get("name"),
        )
        if resp["code"] >= 400:
            return ErrorResponse(code=resp["code"], message=resp["message"])

        task_instance: TaskInstance = resp["data"]
        return self.success(data=django.forms.models.model_to_dict(task_instance))


class RunBatchTaskViews(BaseViews):
    serializer_class = RunBatchSerializer
    http_method_names = ["post"]

    @extend_schema(request=RunBatchSerializer, responses={200: ...})
    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validated_data = serializer.validated_data

        task_definition_id = validated_data["task_definition_id"]

        if config := (validated_data.get("config") or dict()):
            validate_policies(config)

        if not TaskDefinition.objects.filter(id=task_definition_id, deleted_at__isnull=True).exists():
            raise NotFound(f'TaskDefinition {task_definition_id} does not exist or has been deleted.')

        resp = task_orchestrator.run_batch(
            task_definition_id=task_definition_id,
            group=validated_data.get("group"),
            parameters_list=validated_data.get("parameters_list") or [],
            config=config,
            name=validated_data.get("name"),
        )
        if resp["code"] >= 400:
            return ErrorResponse(code=resp["code"], message=resp["message"])

        task_instance: TaskInstance = resp["data"]
        return self.success(data=django.forms.models.model_to_dict(task_instance))


class RetryTaskViews(BaseViews):
    serializer_class = RetryTaskSerializer
    http_method_names = ["post"]

    @extend_schema(request=RetryTaskSerializer, responses={200: ...})
    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validated_data = serializer.validated_data

        task_instance_id = validated_data["task_instance_id"]

        task_instance = TaskInstance.objects.filter(id=task_instance_id, deleted_at__isnull=True).first()
        if not task_instance:
            raise NotFound(f'TaskInstance {task_instance_id} does not exist or has been deleted.')

        resp = task_orchestrator.retry_task_instance(task_instance_id=task_instance_id)
        if resp["code"] >= 400:
            return ErrorResponse(code=resp["code"], message=resp["message"])

        task_instance: TaskInstance = resp["data"]
        return self.success(data=django.forms.models.model_to_dict(task_instance))


class CancelTaskViews(BaseViews):
    serializer_class = CancelTaskSerializer
    http_method_names = ["post"]

    @extend_schema(request=CancelTaskSerializer, responses={200: ...})
    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validated_data = serializer.validated_data

        task_instance_id = validated_data["task_instance_id"]

        task_instance: TaskInstance = TaskInstance.objects.filter(id=task_instance_id, deleted_at__isnull=True).first()
        if not task_instance:
            raise NotFound(f'TaskInstance {task_instance_id} does not exist or has been deleted.')

        resp = task_orchestrator.cancel_task_instance(task_instance_id=task_instance_id)
        if resp["code"] >= 400:
            return ErrorResponse(code=resp["code"], message=resp["message"])

        task_instance: TaskInstance = resp["data"]
        return self.success(data=django.forms.models.model_to_dict(task_instance))
