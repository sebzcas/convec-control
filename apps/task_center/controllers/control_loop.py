import django.db.transaction
import django.db.models
import django.utils.timezone
import datetime

from django.conf import settings

from apps.task_center.controllers.task_orchestrator import create_next_execution
from apps.task_center.controllers.task_archiver import archive_tasks
from apps.task_center.services.streams import dispatch, inspect_dispatch_message
from apps.task_center.services.policy import RetryPolicy, DispatchPolicy, BatchPolicy
from apps.task_center.models import TaskInstance, TaskExecution

CONTROL_CONFIG = settings.CONTROL_CONFIG
RETENTION_DAYS = CONTROL_CONFIG["archive"]["retention_days"]
MAX_LIVE_ITEMS = CONTROL_CONFIG["archive"]["max_live_items"]
MAX_ITEMS = CONTROL_CONFIG["loop"]["max_items"]
DISPATCHING_TIMEOUT = CONTROL_CONFIG["loop"]["dispatching_timeout"]


# intf.run_task {
#   [control]
#   create_inst() { inst.status = PENDING } => inst
#   create_exec() { exec.status = PENDING; exec.dispatch_status = PENDING } => exec
#   publish() { redis.xadd(exec.id); exec.dispatch_status = PUBLISHED | FAILED | UNKNOWN; }
#
#   [runtime]
#   loop:consume() { redis.xreadgroup(exec.id); }
#   loop:recover_pel() { redis.xautoclaim(); }
#   execute() {
#     acquire_lease();
#     redis.xack(exec.id);
#     loop(renew_lease()); exec.status = RUNNING;
#     handler.execute(exec);
#     exec.status = SUCCEED | FAILED | CANCELED | TIMEOUT | NEEDS_RECON;
#     release_lease();
#   };
#   loop:renew_lease() { exec.lease_expires_at = ... }
#
#   [control]
#   loop:manage_dispatches() { (exec.dispatch_status = UNKNOWN && exec.status = PENDING) ? publish(exec) }
#   loop:manage_leases() { (exec.lease_expires_at < now) ? exec.status = NEEDS_RECON, inst.status = NEEDS_RECON, ... }
#   loop:manage_tasks() { inst.status = ...; (exec.status = FAILED | TIMEOUT) ? retry_task(); }
# }

def run_loop_once():
    updating_batch_task_instance_ids = set()

    this_resp = manage_tasks(max_items=MAX_ITEMS)
    if this_resp["code"] < 400:
        updating_batch_task_instance_ids.update(this_resp["data"]["updating_batch_task_instance_ids"])

    this_resp = manage_leases(max_items=MAX_ITEMS)
    if this_resp["code"] < 400:
        updating_batch_task_instance_ids.update(this_resp["data"]["updating_batch_task_instance_ids"])

    # [p_inst.update(), ...];  // for all parent instances in batches
    for parent_task_instance_id in updating_batch_task_instance_ids:
        update_batch_parent_task_instance(parent_task_instance_id=parent_task_instance_id)

    manage_dispatches(max_items=MAX_ITEMS, dispatching_timeout=DISPATCHING_TIMEOUT)

    archive_tasks(retention_days=RETENTION_DAYS, max_live_items=MAX_LIVE_ITEMS, max_items=MAX_ITEMS)
    return {"code": 200, "data": None}


def manage_tasks(max_items: int = 500) -> dict[str, int | str | dict]:
    """
    [exec, ...]:N => [c_inst, ...]:N => [p_inst, ...]:M;
    [c_inst.update(), ...];  // for all children instances in batches and single task instances
    [c_inst.retry(), ...];   // for all children instances in batches and single task instances
    [c_inst[zindex++].publish(), ...];  // for following children instances in sequential batches
    [p_inst.update(), ...];  // for all parent instances in batches

    :return:
    """

    now = django.utils.timezone.now()

    # Synchronize running task instances.
    latest_task_execution_status = TaskExecution.objects.filter(
        task_instance_id=django.db.models.OuterRef("pk"),
        deleted_at__isnull=True,
    ).order_by(
        "-exec_index", "-created_at", "-id"
    ).values("status")[:1]

    running_task_instance_ids = list(
        TaskInstance.objects.filter(
            status__in=(
                TaskInstance.Status.PENDING,
                TaskInstance.Status.RETRYING,
            ),
            deleted_at__isnull=True,
        ).annotate(
            latest_execution_status=django.db.models.Subquery(latest_task_execution_status),
        ).filter(
            latest_execution_status=TaskExecution.Status.RUNNING,
        ).order_by(
            "created_at", "id"
        ).values_list("id", flat=True)[:max_items]
    )

    parent_task_instance_ids = set()

    for task_instance_id in running_task_instance_ids:
        this_resp = sync_running_task_instance(task_instance_id, now=now)
        if this_resp["code"] >= 400:
            continue

        if parent_task_instance_id := this_resp["data"]["parent_task_instance_id"]:
            parent_task_instance_ids.add(parent_task_instance_id)

    # Synchronize terminal task instances.
    # [exec, ...]:N => [c_inst, ...]:N => [p_inst, ...]:M;
    terminal_task_execution_refs = list(TaskExecution.objects.filter(
        status__in=(
            TaskExecution.Status.SUCCEEDED,
            TaskExecution.Status.FAILED,
            TaskExecution.Status.TIMEOUT,
            TaskExecution.Status.CANCELED,
            TaskExecution.Status.NEEDS_RECONCILIATION,
        ), fetched_at__isnull=True,
        task_instance_id__isnull=False, deleted_at__isnull=True,
    ).values("id", "task_instance_id")[:max_items])
    if not terminal_task_execution_refs:
        return {"code": 204, "message": "no terminal task execution found", "data": {
            "updating_batch_task_instance_ids": []
        }}

    processing_task_instance_ids = list(TaskInstance.objects.filter(
        id__in={ref["task_instance_id"] for ref in terminal_task_execution_refs},
        deleted_at__isnull=True,
    ).order_by("created_at", "id").values_list("id", flat=True))

    next_task_executions = []

    # [c_inst.update(), ...];  // for all children instances in batches and single task instances
    for task_instance_id in processing_task_instance_ids:
        this_resp = sync_terminal_task_instance(task_instance_id, now=now)
        if this_resp["code"] >= 400:
            continue

        if next_task_execution := this_resp["data"]["next_task_execution"]:
            next_task_executions.append(next_task_execution)

        if parent_task_instance_id := this_resp["data"]["parent_task_instance_id"]:
            parent_task_instance_ids.add(parent_task_instance_id)

    # [c_inst.retry(), ...];   // for all children instances in batches and single task instances
    for next_task_execution in next_task_executions:
        dispatch(next_task_execution.id)

    # [c_inst[zindex++].publish(), ...];  // for following children instances in sequential batches
    for parent_task_instance_id in parent_task_instance_ids:
        run_next_sequential_task_instance(parent_task_instance_id, now=now)

    return {"code": 200, "data": {
        "updating_batch_task_instance_ids": parent_task_instance_ids
    }}


def sync_terminal_task_instance(
        task_instance_id: str, now: datetime.datetime | None = None) -> dict[str, int | str | dict]:
    now = now or django.utils.timezone.now()

    result = {
        "next_task_execution": None,
        "parent_task_instance_id": None
    }

    with django.db.transaction.atomic():
        task_instance = TaskInstance.objects.select_for_update().filter(id=task_instance_id).first()
        if not task_instance:
            return {"code": 404, "message": f"task instance {task_instance_id} does not exist"}

        terminal_task_executions = list(TaskExecution.objects.select_for_update().filter(
            task_instance_id=task_instance.id,
            status__in=(
                TaskExecution.Status.SUCCEEDED,
                TaskExecution.Status.FAILED,
                TaskExecution.Status.TIMEOUT,
                TaskExecution.Status.CANCELED,
                TaskExecution.Status.NEEDS_RECONCILIATION,
            ),
            fetched_at__isnull=True,
            deleted_at__isnull=True))
        if not terminal_task_executions:
            return {"code": 200, "data": result}

        latest_task_execution = TaskExecution.objects.filter(
            task_instance_id=task_instance.id, deleted_at__isnull=True,
        ).order_by("-exec_index").first()
        if not latest_task_execution:
            return {"code": 404, "message": f"task instance {task_instance_id} has no execution"}

        terminal_task_execution_ids = [task_execution.id for task_execution in terminal_task_executions]
        if latest_task_execution.id not in terminal_task_execution_ids:
            TaskExecution.objects.filter(id__in=terminal_task_execution_ids).update(fetched_at=now)
            return {"code": 200, "data": result}

        task_execution = latest_task_execution

        task_instance.result = task_execution.result
        task_instance.error = task_execution.error
        task_instance.ended_at = task_execution.ended_at or now

        if task_execution.status == TaskExecution.Status.SUCCEEDED:
            task_instance.status = TaskInstance.Status.SUCCEEDED

        elif task_execution.status in (TaskExecution.Status.FAILED, TaskExecution.Status.TIMEOUT):
            retry_policy = RetryPolicy.parse((task_instance.config or dict()).get("retry_policy") or dict())
            if RetryPolicy.can_retry(task_execution, retry_policy, now):
                result["next_task_execution"] = create_next_execution(
                    task_instance=task_instance,
                    latest_task_execution=task_execution,
                    username=task_instance.updated_by,
                    now=now,
                )
                task_instance.status = TaskInstance.Status.RETRYING
                task_instance.ended_at = None
            else:
                last_ended_at = latest_task_execution.ended_at
                if last_ended_at and (now - last_ended_at).total_seconds() < retry_policy["retry_interval"]:
                    return {"code": 302, "message": "waiting for retrying", "data": result}

                if task_execution.status == TaskExecution.Status.FAILED:
                    task_instance.status = TaskInstance.Status.FAILED
                else:
                    task_instance.status = TaskInstance.Status.TIMEOUT

        elif task_execution.status == TaskExecution.Status.CANCELED:
            task_instance.status = TaskInstance.Status.CANCELED
            if task_execution.canceled_at:
                task_instance.canceled_at = task_execution.canceled_at

        elif task_execution.status == TaskExecution.Status.NEEDS_RECONCILIATION:
            task_instance.status = TaskInstance.Status.NEEDS_RECONCILIATION

        task_instance.updated_at = now
        task_instance.save(update_fields=[
            "status", "result", "error", "started_at", "ended_at", "canceled_at", "updated_at",
        ])

        TaskExecution.objects.filter(id__in=terminal_task_execution_ids).update(fetched_at=now)

        if task_instance.parent_id:
            result["parent_task_instance_id"] = task_instance.parent_id

    return {"code": 200, "data": result}


def sync_running_task_instance(task_instance_id: str, now: datetime.datetime | None = None) -> dict:
    now = now or django.utils.timezone.now()

    with django.db.transaction.atomic():
        task_instance = TaskInstance.objects.select_for_update().filter(
            id=task_instance_id,
            deleted_at__isnull=True,
        ).first()

        if not task_instance:
            return {"code": 404, "message": f"task instance {task_instance_id} does not exist"}

        if task_instance.status not in (
            TaskInstance.Status.PENDING,
            TaskInstance.Status.RETRYING,
        ):
            return {"code": 200, "data": {"updated": False, "parent_task_instance_id": None}}

        latest_task_execution = TaskExecution.objects.select_for_update().filter(
            task_instance_id=task_instance.id,
            deleted_at__isnull=True,
        ).order_by("-exec_index", "-created_at", "-id").first()

        if not latest_task_execution or latest_task_execution.status != TaskExecution.Status.RUNNING:
            return {"code": 200, "data": {"updated": False, "parent_task_instance_id": None}}

        task_instance.status = TaskInstance.Status.RUNNING

        # started_at represents the first actual start time of the logical TaskInstance.
        # Preserve the original started_at when retrying.
        if not task_instance.started_at:
            task_instance.started_at = latest_task_execution.started_at or now

        task_instance.updated_at = now
        task_instance.save(update_fields=["status", "started_at", "updated_at"])

        return {
            "code": 200,
            "data": {
                "updated": True,
                "parent_task_instance_id": task_instance.parent_id,
            },
        }


def run_next_sequential_task_instance(
        parent_task_instance_id: str, now: datetime.datetime = None
) -> dict[str, int | str | TaskExecution | None]:
    now = now or django.utils.timezone.now()

    with django.db.transaction.atomic():
        parent_task_instance = TaskInstance.objects.select_for_update().filter(id=parent_task_instance_id).first()
        if not parent_task_instance:
            return {"code": 404, "message": f'no parent task instance {parent_task_instance_id} found'}

        # batch_policy = BatchPolicy.parse(parent_task_instance.config or dict(), warnings := [])
        # if warnings:
        #     return {"code": 500, "message": f'batch_policy is invalid, since: {"; ".join(warnings)}'}
        # run_interval = batch_policy["run_interval"]

        if parent_task_instance.status in (TaskInstance.Status.CANCELED, TaskInstance.Status.NEEDS_RECONCILIATION):
            return {"code": 401, "message": f'parent task instance has been in {parent_task_instance.status}'}

        next_child_task_instance = TaskInstance.objects.filter(
            parent_id=parent_task_instance.id, status=TaskInstance.Status.PENDING,
            deleted_at__isnull=True,
        ).order_by("zindex", "created_at", "id").first()
        if not next_child_task_instance:
            return {"code": 404, "message": f'no next child task instance found'}

        next_task_execution = TaskExecution.objects.select_for_update().filter(
            task_instance_id=next_child_task_instance.id,
            deleted_at__isnull=True,
        ).order_by("-exec_index").first()
        if not next_task_execution:
            return {"code": 404, "message": f'no next task execution found'}

        if next_task_execution.status != TaskExecution.Status.PENDING:
            return {"code": 401, "message": f'next task execution is not in status PENDING'}

        if next_task_execution.dispatch_status != TaskExecution.DispatchStatus.BLOCKED:
            return {"code": 401, "message": f'next task execution is not in dispatch status BLOCKED'}

        next_task_execution.dispatch_status = TaskExecution.DispatchStatus.PENDING
        next_task_execution.dispatch_detail = None
        next_task_execution.updated_at = now
        next_task_execution.save(update_fields=["dispatch_status", "dispatch_detail", "updated_at",])

    dispatch(next_task_execution.id)

    return {"code": 200, "data": next_task_execution}


def manage_leases(max_items: int = 500) -> dict[str, int | str | dict]:
    """
    Handle expired TaskExecution Leases.

    1. Find RUNNING Executions with expired Leases.
    2. Lock each TaskInstance within an individual transaction.
    3. Recheck the Lease to avoid processing Executions that have been successfully renewed since the initial query.
    4. Invalidate the old fencing_token.
    5. Mark the Execution and its corresponding latest TaskInstance as NEEDS_RECONCILIATION.
    6. Update the affected parent Batch.

    Return the number of Executions actually transitioned to NEEDS_RECONCILIATION in this cycle.
    """

    expired_task_execution_refs = list(TaskExecution.objects.filter(
        status=TaskExecution.Status.RUNNING,
        lease_expires_at__isnull=False, lease_expires_at__lte=django.utils.timezone.now(),
        task_instance_id__isnull=False, deleted_at__isnull=True,
    ).order_by("lease_expires_at", "id").values("id", "task_instance_id")[:max_items])
    if not expired_task_execution_refs:
        return {"code": 204, "message": "no expired task execution found", "data": {
            "updating_batch_task_instance_ids": set(),
            "reconciled_count": 0
        }}

    updating_batch_task_instance_ids = set()
    reconciled_count = 0

    for ref in expired_task_execution_refs:
        task_instance_id = ref["task_instance_id"]

        with django.db.transaction.atomic():
            task_instance = TaskInstance.objects.select_for_update().filter(id=task_instance_id).first()
            if not task_instance:
                continue

            task_executions = list(TaskExecution.objects.select_for_update().filter(
                task_instance_id=task_instance.id,
                status=TaskExecution.Status.RUNNING,
                lease_expires_at__isnull=False, lease_expires_at__lte=django.utils.timezone.now(),
                deleted_at__isnull=True,
            ))
            if not task_executions:
                continue

            latest_task_execution_id = TaskExecution.objects.filter(
                task_instance_id=task_instance.id, deleted_at__isnull=True,
            ).order_by("-exec_index").values_list("id", flat=True).first()

            instance_needs_reconciliation = False

            now = django.utils.timezone.now()
            for task_execution in task_executions:
                # Invalidate the fencing_token currently held by the Runtime.
                task_execution.fencing_token = (task_execution.fencing_token or 0) + 1
                task_execution.status = TaskExecution.Status.NEEDS_RECONCILIATION
                task_execution.error = {
                    "type": "LeaseExpiredError",
                    "message": "Execution lease expired before a terminal result was reported.",
                }
                task_execution.lease_owner = None
                task_execution.lease_expires_at = None
                task_execution.ended_at = now
                task_execution.updated_at = now
                task_execution.save(update_fields=[
                    "fencing_token", "status", "error", "lease_owner", "lease_expires_at", "ended_at", "updated_at",
                ])

                reconciled_count += 1

                if task_execution.id == latest_task_execution_id:
                    instance_needs_reconciliation = True

            if instance_needs_reconciliation:
                task_instance.status = TaskInstance.Status.NEEDS_RECONCILIATION
                task_instance.ended_at = now
                task_instance.updated_at = now
                task_instance.save(update_fields=["status", "ended_at", "updated_at"])

                if task_instance.parent_id:
                    updating_batch_task_instance_ids.add(task_instance.parent_id)

    return {"code": 200, "data": {
        "updating_batch_task_instance_ids": updating_batch_task_instance_ids,
        "reconciled_count": reconciled_count
    }}


def manage_dispatches(max_items: int = 500, dispatching_timeout: int = 30) -> dict[str, str | int | dict]:
    """
    Recover incomplete TaskExecution message dispatches.

    Handle:
    1. Timed-out DISPATCHING: revert to UNKNOWN.
    2. PENDING: handle missed initial dispatches.
    3. FAILED / UNKNOWN: check Redis and decide whether to redispatch according to DispatchPolicy.
    4. PUBLISHED: check Redis; if the message still exists, do not redispatch;
       if the message is missing and has timed out, redispatch it.
    Skip recovery dispatches when Redis is unavailable.
    Do not dispatch Executions that are already RUNNING or have reached a terminal state.
    """
    if isinstance(max_items, bool) or not isinstance(max_items, int) or max_items <= 0:
        raise ValueError("max_items must be a positive integer")

    now = django.utils.timezone.now()
    dispatching_cutoff = now - datetime.timedelta(seconds=dispatching_timeout)

    recovered_count = 0
    inspected_count = 0
    redis_found_count = 0
    redis_unavailable_count = 0
    attempted_count = 0
    published_count = 0
    xadd_count = 0

    # Step 1: Recover timed-out DISPATCHING states.
    stale_dispatching_ids = list(TaskExecution.objects.filter(
        status=TaskExecution.Status.PENDING,
        dispatch_status=TaskExecution.DispatchStatus.DISPATCHING,
        dispatching_at__lte=dispatching_cutoff,
        deleted_at__isnull=True,
    ).order_by("dispatching_at", "id").values_list("id", flat=True)[:max_items])

    for task_execution_id in stale_dispatching_ids:
        with django.db.transaction.atomic():
            task_execution = TaskExecution.objects.select_for_update().filter(
                id=task_execution_id,
                status=TaskExecution.Status.PENDING,
                dispatch_status=TaskExecution.DispatchStatus.DISPATCHING,
                dispatching_at__lte=dispatching_cutoff,
                deleted_at__isnull=True,
            ).first()

            if task_execution is None:
                continue

            now = django.utils.timezone.now()
            dispatch_detail = task_execution.dispatch_detail
            if not isinstance(dispatch_detail, dict):
                dispatch_detail = {}

            task_execution.dispatch_status = TaskExecution.DispatchStatus.UNKNOWN
            task_execution.dispatching_at = None
            task_execution.dispatch_token = None
            task_execution.dispatch_detail = {
                **dispatch_detail,
                "unknown_at": now.isoformat(),
                "unknown_reason": "DISPATCHING_TIMEOUT",
            }

            task_execution.save(update_fields=[
                "dispatch_status",
                "dispatching_at",
                "dispatch_token",
                "dispatch_detail",
                "updated_at",
            ])

            recovered_count += 1

    # Step 2: Retrieve Executions awaiting their initial dispatch or redispatch.
    pending_task_execution_refs = list(TaskExecution.objects.filter(
        status=TaskExecution.Status.PENDING,
        dispatch_status__in=(
            TaskExecution.DispatchStatus.PENDING,
            TaskExecution.DispatchStatus.FAILED,
            TaskExecution.DispatchStatus.UNKNOWN,
            TaskExecution.DispatchStatus.PUBLISHED,
        ),
        deleted_at__isnull=True,
    ).order_by("updated_at", "id").values(
        "id",
        "task_instance_id",
        "group",
        "dispatched_at",
        "dispatch_status",
        "dispatch_detail",
    )[:max_items])

    if not pending_task_execution_refs:
        return {
            "code": 200,
            "data": {
                "recovered_count": recovered_count,
                "inspected_count": 0,
                "redis_found_count": 0,
                "redis_unavailable_count": 0,
                "attempted_count": 0,
                "published_count": 0,
                "xadd_count": 0,
            },
        }

    # Step 3: Batch-fetch the DispatchPolicy for each TaskInstance.
    task_instance_ids = {
        ref["task_instance_id"]
        for ref in pending_task_execution_refs
        if ref["task_instance_id"] is not None
    }

    inst2config_map = dict(TaskInstance.objects.filter(
        id__in=task_instance_ids,
        deleted_at__isnull=True,
    ).values_list("id", "config"))

    ex2policy_map = {
        ref["id"]: ((inst2config_map.get(ref["task_instance_id"]) or {}).get("dispatch_policy"))
        for ref in pending_task_execution_refs
    }

    # Step 4: Check Redis and prepare the Executions that need dispatching.
    ready_execution_ids = []

    for ref in pending_task_execution_refs:
        task_execution_id = ref["id"]
        original_dispatch_status = ref["dispatch_status"]

        # PENDING: initial dispatch or a previous recovery attempt that has not yet called dispatch().
        # The Lua script inside dispatch() handles idempotency checks.
        if original_dispatch_status == TaskExecution.DispatchStatus.PENDING:
            ready_execution_ids.append(task_execution_id)
            continue

        # Check Redis for other states outside the database transaction.
        redis_check = inspect_dispatch_message(
            task_execution_id=task_execution_id,
            group=ref["group"],
            dispatch_detail=ref["dispatch_detail"],
        )
        inspected_count += 1

        if redis_check["status"] == "UNAVAILABLE":
            redis_unavailable_count += 1
            continue

        if redis_check["status"] == "FOUND":
            redis_found_count += 1

        # Lock the database records and revalidate their states after the Redis query.
        with django.db.transaction.atomic():
            task_execution = TaskExecution.objects.select_for_update().filter(
                id=task_execution_id,
                status=TaskExecution.Status.PENDING,
                deleted_at__isnull=True,
            ).first()

            if task_execution is None:
                continue

            # The state has been changed by another Control process; ignore the stale snapshot.
            if task_execution.dispatch_status != original_dispatch_status:
                continue

            now = django.utils.timezone.now()

            # Message already exists in Redis; do not dispatch it again.
            if redis_check["status"] == "FOUND":
                if original_dispatch_status != TaskExecution.DispatchStatus.PUBLISHED:
                    dispatch_detail = task_execution.dispatch_detail
                    if not isinstance(dispatch_detail, dict):
                        dispatch_detail = {}

                    task_execution.dispatch_status = TaskExecution.DispatchStatus.PUBLISHED
                    task_execution.dispatched_at = now
                    task_execution.dispatch_detail = {
                        **dispatch_detail,
                        "message_id": redis_check["message_id"],
                        "redis_confirmed_at": now.isoformat(),
                        "redis_confirmation": True,
                    }

                    task_execution.save(update_fields=[
                        "dispatch_status",
                        "dispatched_at",
                        "dispatch_detail",
                        "updated_at",
                    ])

                continue

            # Redis confirms that the message is missing; determine whether redispatch is allowed by DispatchPolicy.
            current_ref = {
                "id": task_execution.id,
                "task_instance_id": task_execution.task_instance_id,
                "dispatched_at": task_execution.dispatched_at,
                "dispatch_status": task_execution.dispatch_status,
                "dispatch_detail": task_execution.dispatch_detail,
            }

            policy = ex2policy_map.get(task_execution_id)

            if not DispatchPolicy.can_redispatch(current_ref, policy, now=now):
                continue

            # Redispatch is allowed; revert FAILED / UNKNOWN / PUBLISHED to PENDING.
            dispatch_detail = task_execution.dispatch_detail
            if not isinstance(dispatch_detail, dict):
                dispatch_detail = {}

            task_execution.dispatch_status = TaskExecution.DispatchStatus.PENDING
            task_execution.dispatch_detail = {
                **dispatch_detail,
                "previous_dispatch_status": original_dispatch_status,
                "redispatch_requested_at": now.isoformat(),
                "redis_message_missing": True,
            }

            task_execution.save(update_fields=[
                "dispatch_status",
                "dispatch_detail",
                "updated_at",
            ])

            ready_execution_ids.append(task_execution_id)

    # Step 5: Call dispatch() for all prepared Executions after the database transaction commits.
    for task_execution_id in ready_execution_ids:
        attempted_count += 1
        resp = dispatch(task_execution_id=task_execution_id)

        if resp["code"] == 200:
            published_count += 1
            if not resp["data"].dispatch_detail.get("deduplicated", False):
                xadd_count += 1

    return {
        "code": 200,
        "data": {
            "recovered_count": recovered_count,
            "inspected_count": inspected_count,
            "redis_found_count": redis_found_count,
            "redis_unavailable_count": redis_unavailable_count,
            "attempted_count": attempted_count,
            "published_count": published_count,
            "xadd_count": xadd_count,
        },
    }


def update_batch_parent_task_instance(parent_task_instance_id: str, now: datetime.datetime = None) -> dict:
    now = now or django.utils.timezone.now()

    with django.db.transaction.atomic():
        parent_task_instance = TaskInstance.objects.select_for_update().filter(id=parent_task_instance_id).first()
        if not parent_task_instance:
            return {"code": 204, "message": "no parent task instance found", "data": None}

        children_task_instances = list(TaskInstance.objects.filter(
            parent_id=parent_task_instance.id,
            deleted_at__isnull=True
        ).only("id", "status", "started_at", "ended_at"))

        extinfo = {
            "total": (total := len(children_task_instances)),
            "pending": 0, "running": 0, "success": 0, "failure": 0, "canceled": 0, "reconciliation": 0}
        for this_task_instance in children_task_instances:
            if this_task_instance.status in (TaskInstance.Status.PENDING, TaskInstance.Status.RETRYING):
                extinfo["pending"] += 1
            elif this_task_instance.status in (TaskInstance.Status.RUNNING, TaskInstance.Status.CANCELING):
                extinfo["running"] += 1
            elif this_task_instance.status == TaskInstance.Status.SUCCEEDED:
                extinfo["success"] += 1
            elif this_task_instance.status in (
                    TaskInstance.Status.FAILED, TaskInstance.Status.TIMEOUT, TaskInstance.Status.PARTIALLY_FAILED):
                extinfo["failure"] += 1
            elif this_task_instance.status == TaskInstance.Status.CANCELED:
                extinfo["canceled"] += 1
            elif this_task_instance.status == TaskInstance.Status.NEEDS_RECONCILIATION:
                extinfo["reconciliation"] += 1
        parent_task_instance.extinfo = extinfo

        if extinfo["success"] == total:
            parent_task_instance.status = TaskInstance.Status.SUCCEEDED
        elif extinfo["failure"] == total:
            parent_task_instance.status = TaskInstance.Status.FAILED
        elif extinfo["failure"] < total:
            parent_task_instance.status = TaskInstance.Status.PARTIALLY_FAILED
        elif extinfo["pending"] == total:
            parent_task_instance.status = TaskInstance.Status.PENDING
        elif extinfo["canceled"] == total:
            parent_task_instance.status = TaskInstance.Status.CANCELED
        elif extinfo["reconciliation"] == total:
            parent_task_instance.status = TaskInstance.Status.NEEDS_RECONCILIATION
        else:
            parent_task_instance.status = TaskInstance.Status.RUNNING

        parent_task_instance.started_at = min(
            this_task_instance.started_at
            for this_task_instance in children_task_instances if this_task_instance.started_at)

        if parent_task_instance.status in TaskInstance.Status.active_statuses():
            parent_task_instance.ended_at = None
        else:
            parent_task_instance.ended_at = now

        parent_task_instance.updated_at = now

        parent_task_instance.save(update_fields=["status", "extinfo", "started_at", "ended_at", "updated_at"])

    return {"code": 200, "data": None}
