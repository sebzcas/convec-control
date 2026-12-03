import django.db.transaction
import django.utils.timezone
import redis.sentinel
import random
import uuid

from redis.exceptions import AuthenticationError, AuthorizationError, DataError, ResponseError
from django.conf import settings

from apps.task_center.models import TaskExecution, Worker

REDIS_CONFIG = settings.REDIS_CONFIG
TASK_STREAM_PREFIX = REDIS_CONFIG["task"]["prefix"]
TASK_CONSUMER_GROUP = REDIS_CONFIG["task"]["consumer_group"]

redisClient = redis.Redis(
    host=REDIS_CONFIG["host"],
    port=REDIS_CONFIG["port"],
    password=REDIS_CONFIG.get("password") or None,
    db=REDIS_CONFIG["task"]["db"],
    decode_responses=True
)


DISPATCH_LUA = """
local existing_id = redis.call('HGET', KEYS[2], ARGV[1])

if existing_id then
    local entries = redis.call('XRANGE', KEYS[1], existing_id, existing_id, 'COUNT', 1)

    if #entries > 0 then
        return {existing_id, 0}
    end
end

local message_id = redis.call(
    'XADD', KEYS[1], '*',
    'task_execution_id', ARGV[1]
)

redis.call('HSET', KEYS[2], ARGV[1], message_id)

return {message_id, 1}
"""


def resolve_stream(group: str) -> str:
    return f"{TASK_STREAM_PREFIX}:{group}"


def resolve_dispatch_index_key(stream: str) -> str:
    return f"{stream}:dispatch:index"


def dispatch(task_execution_id: int) -> dict:
    # Step 1: Atomically acquire the dispatch ownership.
    dispatch_token = uuid.uuid4()

    with django.db.transaction.atomic():
        task_execution = TaskExecution.objects.select_for_update().filter(
            id=task_execution_id,
            deleted_at__isnull=True,
        ).first()

        if task_execution is None:
            return {"code": 404, "message": f"task execution {task_execution_id} does not exist"}

        if task_execution.status != TaskExecution.Status.PENDING:
            return {"code": 302, "message": "task execution is not in status PENDING", "data": task_execution}

        if task_execution.dispatch_status != TaskExecution.DispatchStatus.PENDING:
            return {"code": 302, "message": "task execution is not in dispatch status PENDING", "data": task_execution}

        now = django.utils.timezone.now()
        dispatch_detail = task_execution.dispatch_detail
        if not isinstance(dispatch_detail, dict):
            dispatch_detail = {}

        attempt = dispatch_detail.get("attempt", 0) + 1
        stream = resolve_stream(task_execution.group)
        dispatch_index_key = resolve_dispatch_index_key(stream)

        task_execution.dispatch_status = TaskExecution.DispatchStatus.DISPATCHING
        task_execution.dispatching_at = now
        task_execution.dispatch_token = dispatch_token
        task_execution.dispatch_detail = {
            **dispatch_detail,
            "attempt": attempt,
            "dispatching_at": now.isoformat(),
        }

        task_execution.save(update_fields=[
            "dispatch_status",
            "dispatching_at",
            "dispatch_token",
            "dispatch_detail",
            "updated_at",
        ])

    # Step 2: Perform the idempotent Redis dispatch outside the database transaction.
    try:
        result = redisClient.eval(
            DISPATCH_LUA,
            2,
            stream,
            dispatch_index_key,
            str(task_execution_id),
        )

        message_id = result[0].decode() if isinstance(result[0], bytes) else str(result[0])
        deduplicated = not bool(int(result[1]))

    except Exception as e:
        status = TaskExecution.DispatchStatus.FAILED if isinstance(
            e, (AuthenticationError, AuthorizationError, DataError, ResponseError)
        ) else TaskExecution.DispatchStatus.UNKNOWN

        now = django.utils.timezone.now()

        updated = TaskExecution.objects.filter(
            id=task_execution_id,
            dispatch_status=TaskExecution.DispatchStatus.DISPATCHING,
            dispatch_token=dispatch_token,
        ).update(
            dispatch_status=status,
            dispatching_at=None,
            dispatch_token=None,
            dispatch_detail={
                **dispatch_detail,
                "attempt": attempt,
                "error_type": type(e).__name__,
                "error": str(e),
                "failed_at": now.isoformat(),
            },
            updated_at=now,
        )

        if not updated:
            return {"code": 409, "message": "dispatch claim was lost while recording the failure"}

        task_execution = TaskExecution.objects.get(id=task_execution_id)
        return {"code": 302, "message": f"failed to dispatch task execution: {e}", "data": task_execution}

    # Step 3: Only the current owner can commit the dispatch result.
    now = django.utils.timezone.now()

    updated = TaskExecution.objects.filter(
        id=task_execution_id,
        dispatch_status=TaskExecution.DispatchStatus.DISPATCHING,
        dispatch_token=dispatch_token,
    ).update(
        dispatch_status=TaskExecution.DispatchStatus.PUBLISHED,
        dispatched_at=now,
        dispatching_at=None,
        dispatch_token=None,
        dispatch_detail={
            **dispatch_detail,
            "attempt": attempt,
            "message_id": message_id,
            "published_at": now.isoformat(),
            "deduplicated": deduplicated,
        },
        updated_at=now,
    )

    if not updated:
        return {"code": 409, "message": "dispatch claim was lost after Redis accepted the message"}

    task_execution = TaskExecution.objects.get(id=task_execution_id)
    return {"code": 200, "data": task_execution}


def inspect_dispatch_message(task_execution_id: int, group: str, dispatch_detail: dict | None = None) -> dict:
    stream = resolve_stream(group)
    dispatch_index_key = resolve_dispatch_index_key(stream)

    try:
        message_id = redisClient.hget(dispatch_index_key, str(task_execution_id))

        if not message_id and isinstance(dispatch_detail, dict):
            message_id = dispatch_detail.get("message_id")

        if not message_id:
            return {"status": "MISSING", "message_id": None}

        message_id = str(message_id)

        entries = redisClient.xrange(stream, min=message_id, max=message_id, count=1)
        if entries:
            return {"status": "FOUND", "message_id": message_id}

        try:
            pending_entries = redisClient.xpending_range(
                stream,
                groupname=TASK_CONSUMER_GROUP,
                min=message_id,
                max=message_id,
                count=1,
            )
        except ResponseError as e:
            if "NOGROUP" in str(e).upper():
                pending_entries = []
            else:
                raise

        if pending_entries:
            return {"status": "FOUND", "message_id": message_id}

        return {"status": "MISSING", "message_id": message_id}

    except Exception as e:
        return {"status": "UNAVAILABLE", "message_id": None, "error": str(e)}


def remove_dispatch_index_entry(task_execution_id: int, group: str):
    stream = resolve_stream(group)
    dispatch_index_key = resolve_dispatch_index_key(stream)
    return redisClient.hdel(dispatch_index_key, str(task_execution_id))


def get_random_group() -> str:
    available_workers = Worker.objects.filter(status=Worker.Status.ONLINE, enabled=True, deleted_at__isnull=True)
    eligible_groups = list({group for worker in available_workers for group in (worker.groups or [])})
    if not eligible_groups:
        raise ValueError("No eligible Worker Group available")
    return random.choice(eligible_groups)
