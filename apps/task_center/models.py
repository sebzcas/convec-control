from __future__ import annotations
import enum

from django.db import models
from django.contrib.postgres.fields import ArrayField
import django.utils.timezone
import datetime

from convec_control.common.base_models import BaseModel, BaseModelWithUUIDPrimaryKey


class Worker(BaseModel):
    class Meta:
        db_table = "worker"
        verbose_name = "worker"
        verbose_name_plural = verbose_name

    name = models.CharField(max_length=100, blank=False, null=False)
    type = models.CharField(max_length=24, blank=True, null=True)
    groups = ArrayField(models.CharField(max_length=24), default=list, blank=True)
    config = models.JSONField(blank=True, null=True)

    status = models.CharField(max_length=24, blank=True, null=True)
    enabled = models.BooleanField(null=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)

    class Type(enum.StrEnum):
        DEFAULT = "DEFAULT"

        @classmethod
        def _missing_(cls, value):
            return cls.DEFAULT

    class Status(enum.StrEnum):
        ONLINE = "ONLINE"
        OFFLINE = "OFFLINE"

    class Operation(enum.StrEnum):
        InstantiateTask = "instantiate_task"
        RetryTaskInstance = "retry_task_instance"


class TaskDefinition(BaseModel):
    class Meta:
        db_table = "task_definition"
        verbose_name = "task_definition"
        verbose_name_plural = verbose_name

    definition_key = models.CharField(max_length=100, blank=False, null=False)
    handler_key = models.CharField(max_length=100, blank=True, null=True)
    name = models.CharField(max_length=100, blank=True, null=True)
    parameters = models.JSONField(blank=True, null=True)
    config = models.JSONField(blank=True, null=True)


class Task(BaseModel):
    class Meta:
        db_table = "task"
        verbose_name = "task"
        verbose_name_plural = verbose_name

    name = models.CharField(max_length=100, blank=True, null=True)
    type = models.CharField(max_length=24, blank=True, null=True)
    definition_id = models.BigIntegerField(null=True)
    parameters = models.JSONField(blank=True, null=True)
    config = models.JSONField(blank=True, null=True)

    class Type(enum.StrEnum):
        TASK = "TASK"
        BATCH = "BATCH"
        WORKFLOW = "WORKFLOW"

        @classmethod
        def _missing_(cls, value):
            return cls.TASK

    class BatchExecutionMode(enum.StrEnum):
        Sequential = "SEQUENTIAL"
        Parallel = "PARALLEL"

        @classmethod
        def _missing_(cls, value):
            return cls.Sequential


class Schedule(BaseModel):
    class Meta:
        db_table = "schedule"
        verbose_name = "schedule"
        verbose_name_plural = verbose_name

    task_id = models.BigIntegerField(null=True)

    trigger_type = models.CharField(max_length=24, blank=True, null=True)
    trigger_kwargs = models.JSONField(blank=True, null=True)
    name = models.CharField(max_length=100, blank=True, null=True)

    enabled = models.BooleanField(null=True)

    status = models.CharField(max_length=24, blank=True, null=True)
    next_run_time = models.DateTimeField(null=True, blank=True)
    last_run_time = models.DateTimeField(null=True, blank=True)

    class TriggerType(enum.StrEnum):
        INTERVAL = "interval"
        DATE = "date"
        CRON = "cron"

    class Status(enum.StrEnum):
        RUNNING = "running"
        PAUSED = "paused"
        STOPPED = "stopped"
        ERROR = "error"

    @property
    def job_id(self) -> str:
        return f"Schedule-{self.id}"

    def get_job_next_run_time(self) -> datetime.datetime | None:
        with django.db.connection.cursor() as cursor:
            cursor.execute(f"SELECT next_run_time FROM apscheduler_jobs WHERE id = '{self.job_id}'")
            row = cursor.fetchone()
        if row is None or row[0] is None:
            return None
        return datetime.datetime.fromtimestamp(row[0], tz=django.utils.timezone.get_current_timezone())


class TaskInstance(BaseModelWithUUIDPrimaryKey):
    class Meta:
        db_table = "task_instance"
        verbose_name = "task_instance"
        verbose_name_plural = verbose_name
        ordering = ("-created_at",)

    type = models.CharField(max_length=24, blank=True, null=True)
    parent_id = models.UUIDField(null=True)
    zindex = models.IntegerField(null=True)
    name = models.CharField(max_length=100, blank=True, null=True)
    parameters = models.JSONField(blank=True, null=True)
    config = models.JSONField(blank=True, null=True)
    task_definition_id = models.BigIntegerField(null=True)
    task_id = models.BigIntegerField(null=True)
    schedule_id = models.BigIntegerField(null=True)
    status = models.CharField(max_length=24, blank=True, null=True)
    result = models.JSONField(blank=True, null=True)
    error = models.JSONField(blank=True, null=True)
    extinfo = models.JSONField(blank=True, null=True)

    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    canceled_at = models.DateTimeField(null=True, blank=True)

    interrupt = models.IntegerField(default=0)
    progress = models.IntegerField(default=0)
    source = models.CharField(max_length=24, blank=True, null=True)
    group = models.CharField(max_length=24, blank=True, null=True)
    idem_key = models.CharField(max_length=100, blank=True, null=True)

    class Status(enum.StrEnum):
        PENDING = "PENDING"
        RUNNING = "RUNNING"
        RETRYING = "RETRYING"
        SUCCEEDED = "SUCCEEDED"
        FAILED = "FAILED"
        CANCELING = "CANCELING"
        CANCELED = "CANCELED"
        TIMEOUT = "TIMEOUT"
        NEEDS_RECONCILIATION = "NEEDS_RECONCILIATION"
        PARTIALLY_FAILED = "PARTIALLY_FAILED"

        @classmethod
        def _missing_(cls, value):
            return cls.PENDING

        @staticmethod
        def active_statuses() -> tuple[str | "TaskInstance.Status", ...]:
            return (
                TaskInstance.Status.PENDING,
                TaskInstance.Status.RUNNING,
                TaskInstance.Status.RETRYING,
                TaskInstance.Status.CANCELING
            )


class TaskExecution(BaseModelWithUUIDPrimaryKey):
    class Meta:
        db_table = "task_execution"
        verbose_name = "task_execution"
        verbose_name_plural = verbose_name
        ordering = ("-created_at",)

    task_instance_id = models.UUIDField(null=True)

    status = models.CharField(max_length=24, blank=True, null=True)
    result = models.JSONField(blank=True, null=True)
    error = models.JSONField(blank=True, null=True)

    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    canceled_at = models.DateTimeField(null=True, blank=True)

    interrupt = models.IntegerField(default=0)
    progress = models.IntegerField(default=0)
    consumer = models.CharField(max_length=100, blank=True, null=True)
    group = models.CharField(max_length=24, blank=True, null=True)

    exec_index = models.IntegerField(default=1)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    lease_owner = models.CharField(max_length=128, blank=True, null=True)
    fencing_token = models.IntegerField(default=0)

    dispatch_status = models.CharField(max_length=24, blank=True, null=True)
    dispatch_detail = models.JSONField(blank=True, null=True)
    dispatched_at = models.DateTimeField(null=True, blank=True)
    dispatching_at = models.DateTimeField(null=True, blank=True)
    dispatch_token = models.UUIDField(null=True, blank=True)

    fetched_at = models.DateTimeField(null=True, blank=True)

    class Status(enum.StrEnum):
        PENDING = "PENDING"
        RUNNING = "RUNNING"
        SUCCEEDED = "SUCCEEDED"
        FAILED = "FAILED"
        CANCELING = "CANCELING"
        CANCELED = "CANCELED"
        TIMEOUT = "TIMEOUT"
        NEEDS_RECONCILIATION = "NEEDS_RECONCILIATION"

        @classmethod
        def _missing_(cls, value):
            return cls.PENDING

        @staticmethod
        def active_statuses() -> tuple["TaskExecution.Status", ...]:
            return (
                TaskExecution.Status.PENDING,
                TaskExecution.Status.RUNNING,
                TaskExecution.Status.CANCELING
            )

    class DispatchStatus(enum.StrEnum):
        BLOCKED = "BLOCKED"
        PENDING = "PENDING"
        DISPATCHING = "DISPATCHING"
        PUBLISHED = "PUBLISHED"
        FAILED = "FAILED"
        UNKNOWN = "UNKNOWN"

        @classmethod
        def _missing_(cls, value):
            return cls.UNKNOWN


class HistoryTaskInstance(BaseModelWithUUIDPrimaryKey):
    class Meta:
        db_table = "history_task_instance"
        verbose_name = "history_task_instance"
        verbose_name_plural = verbose_name
        ordering = ("-created_at",)

    type = models.CharField(max_length=24, blank=True, null=True)
    parent_id = models.UUIDField(null=True)
    zindex = models.IntegerField(null=True)
    name = models.CharField(max_length=100, blank=True, null=True)
    parameters = models.JSONField(blank=True, null=True)
    config = models.JSONField(blank=True, null=True)
    task_definition_id = models.BigIntegerField(null=True)
    task_id = models.BigIntegerField(null=True)
    schedule_id = models.BigIntegerField(null=True)
    status = models.CharField(max_length=24, blank=True, null=True)
    result = models.JSONField(blank=True, null=True)
    error = models.JSONField(blank=True, null=True)
    extinfo = models.JSONField(blank=True, null=True)

    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    canceled_at = models.DateTimeField(null=True, blank=True)

    interrupt = models.IntegerField(default=0)
    progress = models.IntegerField(default=0)
    source = models.CharField(max_length=24, blank=True, null=True)
    group = models.CharField(max_length=24, blank=True, null=True)
    idem_key = models.CharField(max_length=100, blank=True, null=True)


class HistoryTaskExecution(BaseModelWithUUIDPrimaryKey):
    class Meta:
        db_table = "history_task_execution"
        verbose_name = "history_task_execution"
        verbose_name_plural = verbose_name
        ordering = ("-created_at",)

    task_instance_id = models.UUIDField(null=True)

    status = models.CharField(max_length=24, blank=True, null=True)
    result = models.JSONField(blank=True, null=True)
    error = models.JSONField(blank=True, null=True)

    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    canceled_at = models.DateTimeField(null=True, blank=True)

    interrupt = models.IntegerField(default=0)
    progress = models.IntegerField(default=0)
    consumer = models.CharField(max_length=100, blank=True, null=True)

    exec_index = models.IntegerField(default=1)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    lease_owner = models.CharField(max_length=128, blank=True, null=True)
    fencing_token = models.IntegerField(default=0)

    dispatch_status = models.CharField(max_length=24, blank=True, null=True)
    dispatch_detail = models.JSONField(blank=True, null=True)
    dispatched_at = models.DateTimeField(null=True, blank=True)

    fetched_at = models.DateTimeField(null=True, blank=True)
