import functools

from django.conf import settings

from apps.task_center.services.streams import redisClient

SCHEDULER_LOCK_CONFIG = settings.SCHEDULER_CONFIG["lock"]


def schedule_task_lock():
    def wrapper(func):
        @functools.wraps(func)
        def inner(*args, **kwargs):
            prefix = "GSch.Lock"

            if "schedule_id" not in kwargs:
                raise ValueError(f'{prefix}.error -> "schedule_id" must be contained in `**kwargs`')
            schedule_id = kwargs["schedule_id"]
            # `schedule_id` can be null value only when a `SacpTask` executed directly;
            # once `task_instance_factory.run_task` is in schedule and is called from a `SacpScheduleTask`,
            # `schedule_id` can only be identifier of `SacpScheduleTask` to lock different `apscheduler` jobs.
            if not schedule_id:
                return

            lock_name = f"ScheduleLock-{schedule_id}"
            acquired_lock = redisClient.set(name=lock_name, value="locked", nx=True, ex=SCHEDULER_LOCK_CONFIG["ttl"])
            if not acquired_lock:
                return

            try:
                return func(*args, **kwargs)
            except Exception as e:
                print(f"{prefix}.error -> {e}")
            finally:
                redisClient.delete(lock_name)

        return inner
    return wrapper


if __name__ == '__main__':
    print(redisClient.get("ScheduleLock-B"))
