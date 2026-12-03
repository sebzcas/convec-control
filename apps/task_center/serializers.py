from rest_framework import serializers

from convec_control.common.base_serializers import (
    BaseModelSerializer, NullableDateTimeField, NullableStringListField, NullableListField)
from apps.task_center.models import (
    Worker, TaskDefinition, Task, Schedule, TaskInstance, TaskExecution, HistoryTaskInstance, HistoryTaskExecution
)


class WorkerSerializer(BaseModelSerializer):
    def get_fields(self):
        fields = super().get_fields()

        if (key := "groups") in fields:
            fields[key] = NullableStringListField(required=False, allow_null=True)

        if (key := "heartbeat_at") in fields:
            fields[key] = NullableDateTimeField(required=False, allow_null=True)

        return fields

    class Meta:
        model = Worker
        fields = "__all__"
        read_only_fields = ["status", "heartbeat_at"]  # forbidden


class TaskDefinitionSerializer(BaseModelSerializer):
    class Meta:
        model = TaskDefinition
        fields = "__all__"
        read_only_fields = []


class TaskSerializer(BaseModelSerializer):
    class Meta:
        model = Task
        fields = "__all__"
        read_only_fields = []


class ScheduleSerializer(BaseModelSerializer):
    def get_fields(self):
        fields = super().get_fields()

        if (key := "next_run_time") in fields:
            fields[key] = NullableDateTimeField(required=False, allow_null=True)

        if (key := "last_run_time") in fields:
            fields[key] = NullableDateTimeField(required=False, allow_null=True)

        return fields

    class Meta:
        model = Schedule
        fields = "__all__"
        read_only_fields = ["next_run_time", "last_run_time"]

    task = serializers.SerializerMethodField()

    def get_task(self, obj):
        task = self.context.get("task_map", {}).get(obj.task_id)
        return TaskSerializer(task).data if task else None


class TaskInstanceSerializer(BaseModelSerializer):
    class Meta:
        model = TaskInstance
        fields = "__all__"
        read_only_fields = []


class TaskExecutionSerializer(BaseModelSerializer):
    class Meta:
        model = TaskExecution
        fields = "__all__"
        read_only_fields = []


class HistoryTaskInstanceSerializer(BaseModelSerializer):
    class Meta:
        model = HistoryTaskInstance
        fields = "__all__"


class HistoryTaskExecutionSerializer(BaseModelSerializer):
    class Meta:
        model = HistoryTaskExecution
        fields = "__all__"


class RunTaskSerializer(serializers.Serializer):
    task_definition_id = serializers.IntegerField(required=True)
    group = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    parameters = serializers.DictField(required=False, allow_null=True)
    config = serializers.DictField(required=False, allow_null=True)
    name = serializers.CharField(required=False, allow_null=True, allow_blank=True)


class RunBatchSerializer(serializers.Serializer):
    task_definition_id = serializers.IntegerField(required=True)
    group = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    parameters_list = NullableListField(required=False, allow_null=True)
    config = serializers.DictField(required=False, allow_null=True)
    name = serializers.CharField(required=False, allow_null=True, allow_blank=True)


class RetryTaskSerializer(serializers.Serializer):
    task_instance_id = serializers.UUIDField(required=True)
    parameters = serializers.DictField(required=False, allow_null=True)


class CancelTaskSerializer(serializers.Serializer):
    task_instance_id = serializers.UUIDField(required=True)
