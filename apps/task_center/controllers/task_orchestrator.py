import django.db.transaction
import django.utils.timezone
import datetime
import copy

from apps.task_center.services.schedule_lock import schedule_task_lock
from apps.task_center.services.policy import BatchPolicy
from apps.task_center.services.streams import dispatch, get_random_group
from apps.task_center.models import TaskDefinition, Task, Schedule, TaskInstance, TaskExecution


def run_task(
        task_definition_id: str, group: str = None,
        parameters: dict = None, config: dict = None,
        name: str = None, username: str = None
) -> dict[str, int | str | TaskInstance]:
    prefix = "Orch.RunTask"

    if not (task_definition := TaskDefinition.objects.filter(id=task_definition_id, deleted_at__isnull=True).first()):
        print(f'{prefix}.error ->', message := f"no task definition {task_definition_id} found")
        return {"code": 404, "message": message}

    parameters = {**(task_definition.parameters or dict()), **(parameters or dict())}
    config = {**(task_definition.config or dict()), **(config or dict())}
    group = parameters.get("::group") or config.get("group") or group or get_random_group()
    source = "AD_HOC"
    now = django.utils.timezone.now()

    with django.db.transaction.atomic():
        task_instance, task_execution = _instantiate_task(
            task_or_definition=task_definition, parameters=parameters, config=config,
            group=group, source=source, name=name, username=username, now=now)

    this_resp = dispatch(task_execution.id)
    if this_resp["code"] >= 400:
        return {"code": 302, "message": f'failed to dispatch: {this_resp["message"]}', "data": task_instance}
    return {"code": 200, "data": task_instance}


@schedule_task_lock()
def run_schedule_task(schedule_id: str) -> dict[str, int | str | TaskInstance]:
    prefix = "Orch.RunScheduleTask"

    if not (schedule := Schedule.objects.filter(id=schedule_id, deleted_at__isnull=True).first()):
        print(f'{prefix}.error ->', message := f"no schedule {schedule_id} found")
        return {"code": 404, "message": message}

    if not (task := Task.objects.filter(id=schedule.task_id, deleted_at__isnull=True).first()):
        print(f'{prefix}.error ->', message := f"no task {schedule.task_id} found")
        return {"code": 404, "message": message}

    if not (task_definition := TaskDefinition.objects.filter(id=task.definition_id, deleted_at__isnull=True).first()):
        print(f'{prefix}.error ->', message := f"no task definition {task.definition_id} found")
        return {"code": 404, "message": message}

    parameters = {**(task_definition.parameters or dict()), **(task.parameters or dict())}
    config = {**(task_definition.config or dict()), **(task.config or dict())}
    group = parameters.get("::group") or config.get("group") or get_random_group()
    source = "SCHEDULE"
    now = django.utils.timezone.now()
    username = schedule.created_by

    with django.db.transaction.atomic():
        schedule.next_run_time = schedule.get_job_next_run_time()
        schedule.last_run_time = django.utils.timezone.now()
        schedule.save(update_fields=["next_run_time", "last_run_time"])

        task_instance, task_execution = _instantiate_task(
            task_or_definition=task, parameters=parameters, config=config,
            group=group, source=source, name=task.name, username=username, now=now)

    this_resp = dispatch(task_execution.id)
    if this_resp["code"] >= 400:
        return {"code": 302, "message": f'failed to dispatch: {this_resp["message"]}', "data": task_instance}
    return {"code": 200, "data": task_instance}


def run_batch(
        task_definition_id: str, group: str = None,
        parameters_list: list[dict] = None, config: dict = None,
        name: str = None, username: str = None
) -> dict[str, int | str | TaskInstance]:
    prefix = "Orch.RunBatch"

    if not (task_definition := TaskDefinition.objects.filter(id=task_definition_id, deleted_at__isnull=True).first()):
        print(f'{prefix}.error ->', message := f"no task definition {task_definition_id} found")
        return {"code": 404, "message": message}

    if parameters_list is None:
        parameters_list = []
    if not isinstance(parameters_list, list):
        print(f'{prefix}.error ->', message := "parameters_list must be list[dict]")
        return {"code": 400, "message": message}
    if not parameters_list:
        print(f'{prefix}.error ->', message := "parameters_list must not be empty")
        return {"code": 400, "message": message}

    if config is not None and not isinstance(config, dict):
        print(f'{prefix}.error ->', message := "config must be dict")
        return {"code": 400, "message": message}

    source = "AD_HOC"
    now = django.utils.timezone.now()

    try:
        with django.db.transaction.atomic():
            parent_task_instance, task_executions = _instantiate_batch(
                task_definition=task_definition,
                parameters_list=parameters_list, config=config or dict(),
                group=group, source=source, name=name, username=username, now=now)
    except ValueError as e:
        print(f'{prefix}.error ->', message := str(e))
        return {"code": 400, "message": message}

    for task_execution in task_executions:
        if task_execution.dispatch_status != TaskExecution.DispatchStatus.PENDING:
            continue
        dispatch(task_execution.id)

    return {"code": 200, "data": parent_task_instance}


@schedule_task_lock()
def run_schedule_batch(schedule_id: str) -> dict[str, int | str | TaskInstance]:
    prefix = "Orch.RunScheduleBatch"

    if not (schedule := Schedule.objects.filter(id=schedule_id, deleted_at__isnull=True).first()):
        print(f'{prefix}.error ->', message := f"no schedule {schedule_id} found")
        return {"code": 404, "message": message}

    if not (task := Task.objects.filter(id=schedule.task_id, deleted_at__isnull=True).first()):
        print(f'{prefix}.error ->', message := f"no task {schedule.task_id} found")
        return {"code": 404, "message": message}

    if not (task_definition := TaskDefinition.objects.filter(id=task.definition_id, deleted_at__isnull=True).first()):
        print(f'{prefix}.error ->', message := f"no task definition {task.definition_id} found")
        return {"code": 404, "message": message}

    if isinstance(task.parameters, dict):
        parameters_list = [task.parameters]
    elif isinstance(task.parameters, list):
        parameters_list = task.parameters
    else:
        print(f'{prefix}.error ->', message := (
            f"task {task.id} parameters must be dict or list[dict], but got {type(task.parameters).__name__}"))
        return {"code": 400, "message": message}

    if not parameters_list:
        print(f'{prefix}.error ->', message := f"task {task.id} batch parameters must not be empty")
        return {"code": 400, "message": message}

    if not isinstance(task.config, (dict, type(None))):
        print(f'{prefix}.error ->', message := f"task {task.id} config must be dict")
        return {"code": 400, "message": message}

    source = "SCHEDULE"
    now = django.utils.timezone.now()
    username = schedule.created_by

    try:
        with django.db.transaction.atomic():
            schedule.next_run_time = schedule.get_job_next_run_time()
            schedule.last_run_time = now
            schedule.save(update_fields=["next_run_time", "last_run_time"])

            parent_task_instance, task_executions = _instantiate_batch(
                task_definition=task_definition, schedule_id=schedule.id,
                parameters_list=parameters_list, config=task.config or dict(),
                source=source, name=task.name, username=username, now=now,
            )
    except ValueError as e:
        print(f'{prefix}.error ->', message := str(e))
        return {"code": 400, "message": message}

    for task_execution in task_executions:
        if task_execution.dispatch_status != TaskExecution.DispatchStatus.PENDING:
            continue
        dispatch(task_execution.id)

    return {"code": 200, "data": parent_task_instance}


def _instantiate_task(
        task_or_definition: Task | TaskDefinition, schedule_id: str = None,
        parameters: dict = None, config: dict = None,
        group: str = None, source: str = None, task_instance_type: Task.Type = Task.Type.TASK, parent_id: str = None,
        dispatch_status: TaskExecution.DispatchStatus = TaskExecution.DispatchStatus.PENDING,
        name: str = None, zindex: int = None, username: str = None, now: datetime.datetime = None
) -> tuple[TaskInstance, TaskExecution]:
    if isinstance(task_or_definition, Task):
        task = task_or_definition
        task_definition_id = task.definition_id
    else:
        task_definition = task_or_definition
        task_definition_id = task_definition.id

    now = now or django.utils.timezone.now()

    task_instance: TaskInstance = TaskInstance.objects.create(
        task_definition_id=task_definition_id, schedule_id=schedule_id, type=task_instance_type,
        group=group, parameters=parameters, config=config,
        status=TaskInstance.Status.PENDING,
        name=name, zindex=zindex, source=source, parent_id=parent_id,
        created_by=username, created_at=now, updated_by=username, updated_at=now)

    task_execution: TaskExecution = TaskExecution.objects.create(
        task_instance_id=task_instance.id, status=TaskExecution.Status.PENDING, exec_index=1, group=group,
        dispatch_status=dispatch_status, dispatch_detail={"attempt": 0},
        created_by=username, created_at=now, updated_by=username, updated_at=now)

    return task_instance, task_execution


def _instantiate_batch(
        task_definition: TaskDefinition, schedule_id: str = None,
        parameters_list: list[dict] = (), config: dict = None,
        group: str = None, source: str = None,
        name: str = None, username: str = None, now: datetime.datetime = None
) -> tuple[TaskInstance, list[TaskExecution]]:
    now = now or django.utils.timezone.now()

    base_config = {
        **(task_definition.config or dict()),
        **(config or dict())
    }

    batch_policy = BatchPolicy.parse(base_config.get("batch_policy") or dict())
    execution_mode = batch_policy["execution_mode"]
    max_concurrency = batch_policy["max_concurrency"]

    total = len(parameters_list)

    if execution_mode == Task.BatchExecutionMode.Sequential:
        initial_dispatch_count = 1
    else:
        initial_dispatch_count = min(max_concurrency or total, total)

    parent_task_instance: TaskInstance = TaskInstance.objects.create(
        task_definition_id=task_definition.id, schedule_id=schedule_id, type=Task.Type.BATCH,
        parameters=dict(),
        config=base_config,
        extinfo={"total": total, "pending": total, "running": 0, "success": 0, "failure": 0, "canceled": 0},
        status=TaskInstance.Status.PENDING,
        name=name, source=source,
        created_by=username, created_at=now, updated_by=username, updated_at=now)

    task_executions: list[TaskExecution] = []

    for index, item_parameters in enumerate(parameters_list):
        child_parameters = {
            **copy.deepcopy(task_definition.parameters or dict()),
            **copy.deepcopy(item_parameters),
        }
        child_config = copy.deepcopy(base_config)
        group = group or child_parameters.get("::group") or child_config.get("group") or get_random_group()
        zindex = child_parameters.get("::zindex")
        child_name = f"{name}-{index + 1}" if name else None

        _, task_execution = _instantiate_task(
            task_or_definition=task_definition, schedule_id=schedule_id,
            parameters=child_parameters, config=child_config, parent_id=parent_task_instance.id,
            dispatch_status=TaskExecution.DispatchStatus.BLOCKED,
            group=group, source=source, task_instance_type=Task.Type.BATCH,
            name=child_name, zindex=zindex, username=username, now=now)

        if index < initial_dispatch_count:
            task_execution.dispatch_status = TaskExecution.DispatchStatus.PENDING
        else:
            task_execution.dispatch_status = TaskExecution.DispatchStatus.BLOCKED

        task_execution.updated_at = now
        task_execution.save(update_fields=["dispatch_status", "updated_at"])

        task_executions.append(task_execution)

        task_executions.append(task_execution)

    return parent_task_instance, task_executions


def retry_task_instance(task_instance_id: str, username: str = None) -> dict[str, int | str | TaskInstance]:
    prefix = "Orch.RetryTaskInstance"

    with django.db.transaction.atomic():
        task_instance = TaskInstance.objects.select_for_update().filter(id=task_instance_id).first()
        if not task_instance:
            print(f'{prefix}.error ->', message := f"no task instance {task_instance_id} found")
            return {"code": 404, "message": message}

        if task_instance.status in (
            TaskInstance.Status.RUNNING,
            TaskInstance.Status.RETRYING,
            TaskInstance.Status.CANCELING,
            TaskInstance.Status.CANCELED,
            TaskInstance.Status.NEEDS_RECONCILIATION,
            TaskInstance.Status.SUCCEEDED,
        ):
            print(f'{prefix}.error ->',
                  message := f"cannot retry task instance {task_instance_id} in status {task_instance.status}")
            return {"code": 401, "message": message}

        latest_task_execution = TaskExecution.objects.filter(
            task_instance_id=task_instance.id, deleted_at__isnull=True
        ).order_by("-exec_index").first()

        if not latest_task_execution or latest_task_execution.status not in (
            TaskExecution.Status.SUCCEEDED,
            TaskExecution.Status.FAILED,
            TaskExecution.Status.CANCELED,
            TaskExecution.Status.TIMEOUT,
            TaskExecution.Status.NEEDS_RECONCILIATION,
        ) or not latest_task_execution.fetched_at:
            print(f'{prefix}.error ->',
                  message := f"latest TaskExecution of {task_instance_id} is not ready for retry")
            return {"code": 409, "message": message}

        now = django.utils.timezone.now()

        next_task_execution = create_next_execution(
            task_instance=task_instance, latest_task_execution=latest_task_execution, username=username, now=now)

        task_instance.status = TaskInstance.Status.RETRYING
        task_instance.ended_at = None
        task_instance.updated_at = now
        task_instance.save(update_fields=["status", "ended_at", "updated_at"])

    this_resp = dispatch(next_task_execution.id)
    if this_resp["code"] >= 400:
        return {"code": 302, "message": f'failed to dispatch: {this_resp["message"]}', "data": task_instance}
    return {"code": 200, "data": task_instance}


def cancel_task_instance(task_instance_id: str, username: str = None) -> dict[str, int | str | TaskInstance]:
    with django.db.transaction.atomic():
        task_instance = TaskInstance.objects.select_for_update().get(id=task_instance_id)

        task_execution = TaskExecution.objects.select_for_update().filter(
            task_instance_id=task_instance.id,
            status=TaskExecution.Status.RUNNING
        ).order_by("-exec_index").first()

        if task_execution is not None:
            now = django.utils.timezone.now()

            task_execution.status = TaskExecution.Status.CANCELING
            task_execution.canceled_at = now
            task_execution.save(update_fields=["status", "canceled_at", "updated_at"])

            task_instance.status = TaskInstance.Status.CANCELING
            task_instance.updated_at = now
            task_instance.updated_by = username
            task_instance.save(update_fields=["status", "updated_at", "updated_by"])

    return {"code": 200, "data": task_instance}


def create_next_execution(
        task_instance: TaskInstance, latest_task_execution: TaskExecution,
        username: str = None, now: datetime.datetime = None,
) -> TaskExecution:
    now = now or django.utils.timezone.now()

    return TaskExecution.objects.create(
        task_instance_id=task_instance.id, group=task_instance.group,
        status=TaskExecution.Status.PENDING, exec_index=latest_task_execution.exec_index + 1,
        dispatch_status=TaskExecution.DispatchStatus.PENDING,
        dispatch_detail={"attempt": 0, "retry_of": str(latest_task_execution.id)},
        created_by=username, created_at=now, updated_by=username, updated_at=now,
    )
