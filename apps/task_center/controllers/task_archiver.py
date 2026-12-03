import django.db.transaction
import django.utils.timezone
import datetime

from apps.task_center.models import Task, TaskInstance, TaskExecution, HistoryTaskInstance, HistoryTaskExecution
from apps.task_center.services.streams import (
    redisClient, resolve_stream, resolve_dispatch_index_key, TASK_CONSUMER_GROUP)


ARCHIVABLE_TASK_INSTANCE_STATUSES = (
    TaskInstance.Status.SUCCEEDED,
    TaskInstance.Status.FAILED,
    TaskInstance.Status.CANCELED,
    TaskInstance.Status.TIMEOUT,
    TaskInstance.Status.PARTIALLY_FAILED,
)

ARCHIVABLE_TASK_EXECUTION_STATUSES = (
    TaskExecution.Status.SUCCEEDED,
    TaskExecution.Status.FAILED,
    TaskExecution.Status.CANCELED,
    TaskExecution.Status.TIMEOUT,
)


def _copy_model_instance(source, target_class):
    """
    Copy all concrete fields of the model, including the original primary key and foreign key IDs.
    Requires the source and target models to have identical field structures.
    """
    return target_class(**{
        field.attname: getattr(source, field.attname) for field in getattr(source, "_meta").concrete_fields})


def _is_archivable_task_instance(task_instance, executions) -> bool:
    """
    Check whether a TaskInstance meets the archival criteria.
    """
    if task_instance.status not in ARCHIVABLE_TASK_INSTANCE_STATUSES:
        return False

    if task_instance.ended_at is None:
        return False

    if any(
        execution.status not in ARCHIVABLE_TASK_EXECUTION_STATUSES or execution.fetched_at is None
        for execution in executions
    ):
        return False

    return True


def cleanup_dispatch_message(task_execution_id: int, group: str, dispatch_detail: dict | None = None) -> None:
    """
    Clean up Redis messages and indexes associated with an archived TaskExecution.
    """
    stream = resolve_stream(group)
    dispatch_index_key = resolve_dispatch_index_key(stream)

    message_id = redisClient.hget(dispatch_index_key, str(task_execution_id))

    if not message_id and isinstance(dispatch_detail, dict):
        message_id = dispatch_detail.get("message_id")

    if message_id:
        message_id = str(message_id)

        try:
            redisClient.xack(stream, TASK_CONSUMER_GROUP, message_id)
        except Exception as e:
            # If the Consumer Group does not exist, there is no corresponding PEL to acknowledge.
            if "NOGROUP" not in str(e).upper():
                raise

        redisClient.xdel(stream, message_id)

    # Clean up the new-version Hash index.
    redisClient.hdel(dispatch_index_key, str(task_execution_id))

    # Maintain compatibility with the legacy standalone String Key.
    redisClient.delete(f"{stream}:dispatch:{task_execution_id}")


def cleanup_pending_history_dispatches(max_items: int = 500) -> dict:
    """
    Retry Redis cleanup for TaskExecutions that were successfully archived previously but whose Redis cleanup failed.

    Use internal markers in dispatch_detail to track cleanup status,
     avoiding the need to create additional Redis Keys or database fields.
    """
    history_executions = list(HistoryTaskExecution.objects.filter(
        dispatch_detail__redis_cleanup_pending=True,
    ).order_by("ended_at", "id")[:max_items])

    cleaned = 0
    failed = 0

    for task_execution in history_executions:
        try:
            cleanup_dispatch_message(
                task_execution_id=task_execution.id,
                group=task_execution.group,
                dispatch_detail=task_execution.dispatch_detail,
            )

            dispatch_detail = task_execution.dispatch_detail or {}
            dispatch_detail = {**dispatch_detail, "redis_cleanup_pending": False}
            HistoryTaskExecution.objects.filter(id=task_execution.id).update(dispatch_detail=dispatch_detail)

            cleaned += 1

        except Exception as e:
            print(f'Failed to clean Redis dispatch data for archived TaskExecution {task_execution.id}: {e}')
            failed += 1

    return {"cleaned": cleaned, "failed": failed}


def archive_tasks(retention_days: int = 30, max_live_items: int = 10000, max_items: int = 500) -> dict:
    """
    Move TaskInstances that have completed Control processing and exceeded the retention period,
     along with their associated TaskExecutions, to the History tables.

    Start archiving only when the total number of active TaskInstances exceeds this value.
    Maximum number of TaskInstances to archive in a single batch.
    Batch Parents and Children must be archived as a single unit, so the actual number may slightly exceed max_items.
    """
    now = django.utils.timezone.now()
    cutoff = now - datetime.timedelta(days=retention_days)

    archived_instance_ids = []
    archived_execution_refs = []

    # ---------------------------------------------------------
    # Step 1: Complete the archival process within a database transaction.
    # ---------------------------------------------------------
    with django.db.transaction.atomic():
        live_count = TaskInstance.objects.filter(deleted_at__isnull=True).count()

        if live_count <= max_live_items:
            archived_instance_ids = []
        else:
            # Select root Instances only:
            # 1. Regular TaskInstances (parent_id=None)
            # 2. Batch Parent (parent_id=None)
            root_instances = list(
                TaskInstance.objects.select_for_update().filter(
                    parent_id__isnull=True,
                    status__in=ARCHIVABLE_TASK_INSTANCE_STATUSES,
                    ended_at__isnull=False,
                    ended_at__lte=cutoff,
                    deleted_at__isnull=True,
                ).order_by("ended_at", "created_at", "id")[:max_items]
            )

            selected_instances = []
            selected_root_ids = []

            for root in root_instances:
                if root.type == Task.Type.BATCH:
                    children = list(
                        TaskInstance.objects.select_for_update().filter(
                            parent_id=root.id,
                            deleted_at__isnull=True,
                        ).order_by("zindex", "created_at", "id")
                    )

                    unit = [root, *children]
                else:
                    unit = [root]

                # The entire Batch must meet the archival criteria.
                if any(
                    instance.status not in ARCHIVABLE_TASK_INSTANCE_STATUSES
                    or instance.ended_at is None or instance.ended_at > cutoff
                    for instance in unit
                ):
                    continue

                instance_ids = [instance.id for instance in unit]

                executions = list(
                    TaskExecution.objects.select_for_update().filter(
                        task_instance_id__in=instance_ids,
                        deleted_at__isnull=True,
                    ).order_by("task_instance_id", "exec_index", "id")
                )

                executions_by_instance = {}

                for execution in executions:
                    executions_by_instance.setdefault(execution.task_instance_id, []).append(execution)

                if any(
                    not _is_archivable_task_instance(instance, executions_by_instance.get(instance.id, []))
                    for instance in unit
                ):
                    continue

                # Archive the entire Batch as a single unit. Do not separate the Parent and Children.
                if selected_instances and (len(selected_instances) + len(unit) > max_items):
                    break

                selected_instances.extend(unit)
                selected_root_ids.append(root.id)

            if selected_instances:
                selected_instance_ids = [instance.id for instance in selected_instances]

                selected_executions = list(
                    TaskExecution.objects.select_for_update().filter(
                        task_instance_id__in=selected_instance_ids,
                        deleted_at__isnull=True,
                    ).order_by("task_instance_id", "exec_index", "id")
                )

                # Archive TaskInstances first.
                # Archive the Parent before its Children to preserve parent_id relationships in the History tables.
                history_instances = [
                    _copy_model_instance(instance, HistoryTaskInstance)
                    for instance in selected_instances
                ]

                HistoryTaskInstance.objects.bulk_create(
                    history_instances,
                    batch_size=500,
                )

                # Archive all Executions, including those generated by historical retries.
                history_executions = []

                for execution in selected_executions:
                    history_execution = _copy_model_instance(execution, HistoryTaskExecution,)

                    dispatch_detail = execution.dispatch_detail
                    if not isinstance(dispatch_detail, dict):
                        dispatch_detail = {}

                    # Perform Redis cleanup after the database transaction.
                    # Use this marker to support retries in case of failure.
                    history_execution.dispatch_detail = {**dispatch_detail, "redis_cleanup_pending": True}

                    history_executions.append(history_execution)

                    archived_execution_refs.append({
                        "id": execution.id, "group": execution.group, "dispatch_detail": execution.dispatch_detail,
                    })

                HistoryTaskExecution.objects.bulk_create(history_executions, batch_size=500)

                # Delete records from the active tables.
                # Delete Executions first, then Children, and finally the Parent.
                TaskExecution.objects.filter(id__in=[execution.id for execution in selected_executions]).delete()

                child_ids = [instance.id for instance in selected_instances if instance.parent_id is not None]

                if child_ids:
                    TaskInstance.objects.filter(id__in=child_ids).delete()

                TaskInstance.objects.filter(id__in=selected_root_ids).delete()

                archived_instance_ids = selected_instance_ids

    # ---------------------------------------------------------
    # Step 2: Clean up Redis after the database transaction succeeds.
    # ---------------------------------------------------------
    redis_cleaned = 0
    redis_failed = 0

    for ref in archived_execution_refs:
        try:
            cleanup_dispatch_message(
                task_execution_id=ref["id"],
                group=ref["group"],
                dispatch_detail=ref["dispatch_detail"],
            )

            dispatch_detail = ref["dispatch_detail"]
            if not isinstance(dispatch_detail, dict):
                dispatch_detail = {}

            HistoryTaskExecution.objects.filter(
                id=ref["id"],
            ).update(
                dispatch_detail={**dispatch_detail, "redis_cleanup_pending": False},
            )

            redis_cleaned += 1

        except Exception as e:
            print(f'Failed to clean Redis dispatch data for archived TaskExecution {ref["id"]}: {e}')
            redis_failed += 1

    # ---------------------------------------------------------
    # Step 3: Retry Redis cleanup for previously failed archival operations.
    # ---------------------------------------------------------
    retry_result = cleanup_pending_history_dispatches(max_items=max_items,)

    return {
        "code": 200,
        "data": {
            "archived_task_instance_count": len(archived_instance_ids),
            "archived_task_execution_count": len(archived_execution_refs),
            "redis_cleaned": redis_cleaned + retry_result["cleaned"],
            "redis_failed": redis_failed + retry_result["failed"],
        },
    }
