import threading
import datetime
import os

import django.db.transaction

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.events import JobExecutionEvent, EVENT_JOB_ERROR, EVENT_JOB_MISSED, EVENT_JOB_EXECUTED
from apscheduler.job import Job
from apscheduler.triggers.base import BaseTrigger
from apscheduler.triggers.interval import IntervalTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.cron import CronTrigger
from apscheduler.util import convert_to_datetime
from urllib.parse import quote_plus as urlquote
from django.conf import settings

from apps.task_center.controllers import task_orchestrator
from apps.task_center.models import Schedule

DB_SETTINGS = settings.DATABASES["default"]
SCHEDULER_CONFIG = settings.SCHEDULER_CONFIG
TIME_ZONE = settings.TIME_ZONE
JOBSTORES = {
    'default': SQLAlchemyJobStore(url='postgresql+psycopg2://{username}:{password}@{host}:{port}/{db_name}'.format(**{
        "host": DB_SETTINGS["HOST"], "port": DB_SETTINGS["PORT"],
        "username": DB_SETTINGS["USER"], "password": urlquote(DB_SETTINGS["PASSWORD"]),
        "db_name": DB_SETTINGS["NAME"]}))
}
EXECUTORS = {
    name: {"type": config["type"], "max_workers": config["max_workers"]}
    for name, config in SCHEDULER_CONFIG["executors"].items()
}
JOB_DEFAULTS = {
    key: SCHEDULER_CONFIG[key]
    for key in ("coalesce", "max_instances", "misfire_grace_time")
}
MIN_INTERVAL_SECONDS = SCHEDULER_CONFIG["min_interval_seconds"]


class GlobalScheduler:
    _instance = None
    _instance_lock = threading.Lock()

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return

        self._start_lock = threading.Lock()

        scheduler = BackgroundScheduler(daemon=True)
        scheduler.configure(jobstores=JOBSTORES, executors=EXECUTORS, job_defaults=JOB_DEFAULTS, timezone=TIME_ZONE)
        scheduler.add_listener(self._job_callback, EVENT_JOB_ERROR | EVENT_JOB_MISSED | EVENT_JOB_EXECUTED)
        self._scheduler = scheduler

        self._initialized = True

    def start(self):
        """
        start a `apscheduler.BackgroundScheduler` as scheduler,
          with removing expired jobs in scheduler and schedule tasks in database
        :return:
        """
        with self._start_lock:
            if self._scheduler.running:
                print("GSch.Start -> scheduler is running")
                return

            try:
                # 1. Initialize the JobStore and restore persisted Jobs without executing them yet.
                self._scheduler.start(paused=True)
                print(f"GSch.Start -> pid={os.getpid()}, scheduler initialized and paused")

                # 2. Synchronize Django Schedules with APScheduler Jobs.
                self._load_schedules()

                # 3. Resume normal scheduling after synchronization is complete.
                self._scheduler.resume()
                print("GSch.Start -> scheduler starts")

            except Exception as e:
                print(f"GSch.Start -> scheduler initialization failed: {e}")

                if self._scheduler.running:
                    self._scheduler.shutdown(wait=False)

                raise

    def _load_schedules(self):
        now = datetime.datetime.now(self._scheduler.timezone)

        schedules = list(Schedule.objects.all())
        jid2schedule_map = {schedule.job_id: schedule for schedule in schedules}
        jid2job_map = {job.id: job for job in self._scheduler.get_jobs()}

        # 1. Remove Jobs corresponding to nonexistent or soft-deleted Schedules.
        for job_id, job in jid2job_map.items():
            print(f"GSch.Load -> job_id={job.id}, next_run_time={job.next_run_time}")
            if (schedule := jid2schedule_map.get(job_id)) is None or schedule.deleted_at is not None:
                print(f"GSch.Load -> removing orphan job {job_id}")
                self._scheduler.remove_job(job_id)

        # 2. Synchronize all Schedules that have not been soft-deleted.
        for schedule in schedules:
            if schedule.deleted_at is not None:
                continue
            job = jid2job_map.get(schedule.job_id)
            try:
                self._sync_schedule(schedule=schedule, job=job, now=now)
            except Exception as e:
                print(f"GSch.Load -> failed to synchronize schedule {schedule.id}: {e}")

    def _sync_schedule(self, schedule: Schedule, job: Job, now: datetime.datetime):
        job_id = schedule.job_id

        # Do not re-register DATE jobs after they expire.
        if schedule.trigger_type == Schedule.TriggerType.DATE:
            run_date = schedule.trigger_kwargs.get("run_date", "")

            try:
                run_date = convert_to_datetime(run_date, self._scheduler.timezone, "run_date")
            except ValueError:
                print(f"GSch.Load -> invalid run_date for schedule {schedule.id}")
                return

            if run_date < now:
                if job is not None:
                    print(f"GSch.Load -> removing expired job {job_id}")
                    # self._scheduler.remove_job(job_id)
                    self.remove_schedule(schedule)
                return

        # Create the Trigger.
        trigger = TriggerUtils.create_trigger(schedule.trigger_type, schedule.trigger_kwargs, self._scheduler.timezone)
        if not trigger:
            print(f"GSch.Load -> invalid trigger for schedule {schedule.id}")
            return

        # Job does not exist: create it regardless of whether the Schedule is enabled.
        if job is None:
            print(f"GSch.Load -> creating missed job {job_id}")
            self.run_schedule(schedule)
            if not schedule.enabled:
                self.pause_schedule(schedule)
            return

        # Job already exists: check whether its Trigger configuration needs updating.
        expected_config = TriggerUtils.get_trigger_info(trigger)
        actual_config = TriggerUtils.get_trigger_info(job.trigger)
        if expected_config != actual_config:
            job.modify(trigger=trigger)

        # Synchronize the Job's paused state according to Schedule.enabled.
        if schedule.enabled:
            if job.next_run_time is None:
                # self._scheduler.resume_job(job_id)
                self.resume_schedule(schedule)
        else:
            if job.next_run_time is not None:
                # self._scheduler.pause_job(job_id)
                self.pause_schedule(schedule)

    def _job_callback(self, event: JobExecutionEvent):
        now = datetime.datetime.now(self._scheduler.timezone)

        print(
            f"GSch.JobCb -> "
            f"pid={os.getpid()}, "
            f"job_id={event.job_id}, "
            f"event_code={event.code}, "
            f"scheduled_time={getattr(event, 'scheduled_run_time', None)}, "
            f"current_time={now}"
        )

        if event.code == EVENT_JOB_EXECUTED:
            print(f"GSch.JobCb -> job {event.job_id} executed successfully")

        elif event.code == EVENT_JOB_ERROR:
            print(f"GSch.JobCb.error -> job {event.job_id} execution failed: {event.exception}")
            if event.traceback:
                print(event.traceback)

        elif event.code == EVENT_JOB_MISSED:
            print(f"GSch.JobCb.warning -> job {event.job_id} missed scheduled execution")

    def run_schedule(self, schedule_or_id: str | Schedule, run_once: bool = False) -> dict:
        """
        start a schedule in apscheduler, with maintaining status of `schedule` in database
        :param schedule_or_id: id or instance of `Schedule`
        :param run_once: whether to run once before add schedule (since scheduler will not call function immediately)
        :return:
        """
        prefix = "GSch.Run"

        if not (schedule := self._get_schedule(schedule_or_id)):
            print(f'{prefix}.error ->', message := f'no schedule {schedule} found')
            return {"code": 404, "message": message}

        job_id = schedule.job_id

        if self._scheduler.get_job(job_id):
            print(f'{prefix}.error ->', message := f"job {job_id} has already existed")
            return {"code": 409, "message": message}

        trigger = TriggerUtils.create_trigger(schedule.trigger_type, schedule.trigger_kwargs, self._scheduler.timezone)
        if not trigger:
            print(f'{prefix}.error ->', message := f"failed to create trigger for schedule {schedule.id}")
            return {"code": 400, "message": message}

        run_schedule_func = task_orchestrator.run_schedule_task

        if run_once:
            run_schedule_func(schedule_id=schedule.id)
        try:
            self._scheduler.add_job(
                func=run_schedule_func, kwargs=dict(schedule_id=schedule.id), trigger=trigger, id=job_id)
        except Exception as e:
            if self._scheduler.get_job(job_id):
                self._scheduler.remove_job(job_id)
            print(f'{prefix}.error ->', e)
            return {"code": 500, "message": str(e)}

        job = self._scheduler.get_job(job_id)
        with django.db.transaction.atomic():
            schedule.status = Schedule.Status.RUNNING
            schedule.next_run_time = job.next_run_time
            schedule.save(update_fields=["status", "next_run_time"])

        return {"code": 200, "data": None}

    def modify_schedule(
            self, schedule_or_id: str | Schedule, trigger_type: Schedule.TriggerType, trigger_kwargs: dict) -> dict:
        """
        modify the trigger of a schedule, supposing that `schedule_task.trigger_kwargs` has already been updated
        this method modifies `Schedule` in database
        :param schedule_or_id: id or instance of `Schedule`
        :param trigger_type:
        :param trigger_kwargs:
        :return:
        """
        prefix = "GSch.Modify"

        if not (schedule := self._get_schedule(schedule_or_id)):
            print(f'{prefix}.error ->', message := f"no schedule {schedule} found")
            return {"code": 404, "message": message}

        job_id = schedule.job_id

        if not (job := self._scheduler.get_job(job_id)):
            print(f'{prefix}.error ->', message := f"job {job_id} does not exist")
            return {"code": 404, "message": message}

        trigger = TriggerUtils.create_trigger(trigger_type, trigger_kwargs, self._scheduler.timezone)
        if not trigger:
            print(f'{prefix}.error ->', message := f"failed to create trigger for schedule {schedule.id}")
            return {"code": 400, "message": message}

        try:
            job.modify(trigger=trigger)  # job.modify will not change the `start_date` of triggers
        except Exception as e:
            print(f'{prefix}.error ->', e)
            return {"code": 500, "message": str(e)}

        job = self._scheduler.get_job(job_id)
        with django.db.transaction.atomic():
            schedule.trigger_type = trigger_type
            schedule.trigger_kwargs = trigger_kwargs
            schedule.next_run_time = job.next_run_time
            schedule.save(update_fields=["trigger_type", "trigger_kwargs", "next_run_time"])

        return {"code": 200, "data": None}

    def remove_schedule(self, schedule_or_id: str | Schedule) -> dict:
        """
        remove a schedule from `apscheduler`, without deleting it from database
        :param schedule_or_id: id or instance of `Schedule`
        :return:
        """
        prefix = "GSch.Remove"

        if not (schedule := self._get_schedule(schedule_or_id)):
            print(f'{prefix}.error ->', message := f"no schedule {schedule} found")
            return {"code": 404, "message": message}

        job_id = schedule.job_id

        if not self._scheduler.get_job(job_id):
            print(f'{prefix}.error ->', message := f"job {job_id} does not exist")
            return {"code": 404, "message": message}

        try:
            self._scheduler.remove_job(job_id)
        except Exception as e:
            print(f'{prefix}.error ->', e)
            return {"code": 500, "message": str(e)}

        with django.db.transaction.atomic():
            schedule.status = Schedule.Status.STOPPED
            schedule.next_run_time = None
            schedule.deleted_at = datetime.datetime.now(self._scheduler.timezone)
            schedule.save(update_fields=["status", "next_run_time", "deleted_at"])
        return {"code": 200, "data": None}

    def pause_schedule(self, schedule_or_id: str | Schedule) -> dict:
        """
        pause a running schedule, with maintaining status of the `schedule`
        :param schedule_or_id: id or instance of `Schedule`
        :return:
        """
        prefix = "GSch.Pause"

        if not (schedule := self._get_schedule(schedule_or_id)):
            print(f'{prefix}.error ->', message := f"no schedule {schedule} found")
            return {"code": 404, "message": message}

        job_id = schedule.job_id

        if not self._scheduler.get_job(job_id):
            print(f'{prefix}.error ->', message := f"job {job_id} does not exist")
            return {"code": 404, "message": message}

        try:
            self._scheduler.pause_job(job_id)
        except Exception as e:
            print(f'{prefix}.error ->', e)
            return {"code": 500, "message": str(e)}

        with django.db.transaction.atomic():
            schedule.enabled = False
            schedule.status = Schedule.Status.PAUSED
            schedule.next_run_time = None
            schedule.save(update_fields=["enabled", "status", "next_run_time"])
        return {"code": 200, "data": None}

    def resume_schedule(self, schedule_or_id: str | Schedule) -> dict:
        """
        resume a paused schedule, with maintaining status of the `schedule`
        :param schedule_or_id: id or instance of `Schedule`
        :return:
        """
        prefix = "GSch.Resume"

        if not (schedule := self._get_schedule(schedule_or_id)):
            print(f'{prefix}.error ->', message := f"no schedule {schedule} found")
            return {"code": 404, "message": message}

        job_id = schedule.job_id

        if not self._scheduler.get_job(job_id):
            print(f'{prefix}.error ->', message := f"job {job_id} does not exist")
            return {"code": 404, "message": message}

        try:
            self._scheduler.resume_job(job_id)
        except Exception as e:
            print(f'{prefix}.error ->', e)
            return {"code": 500, "message": str(e)}

        job = self._scheduler.get_job(job_id)
        with django.db.transaction.atomic():
            schedule.enabled = True
            schedule.status = Schedule.Status.RUNNING
            schedule.next_run_time = job.next_run_time
            schedule.save(update_fields=["enabled", "status", "next_run_time"])
        return {"code": 200, "data": None}

    def shutdown(self):
        if not self._scheduler.running:
            print("GSch.Shutdown ->", message := "`scheduler` has already been shutdown")
            return {"code": 302, "message": message, "data": None}
        try:
            self._scheduler.shutdown(wait=False)
        except Exception as e:
            print("GSch.Shutdown.error ->", e)
            return {"code": 500, "message": str(e)}
        return {"code": 200, "data": None}

    @staticmethod
    def _get_schedule(schedule_or_id: str | Schedule) -> Schedule | None:
        if isinstance(schedule_or_id, Schedule):
            return schedule_or_id
        return Schedule.objects.filter(id=schedule_or_id, enabled=True, deleted_at__isnull=True).first()


class TriggerUtils:
    @staticmethod
    def create_trigger(trigger_type: str, trigger_kwargs: str | dict, timezone: str) -> BaseTrigger | None:
        if trigger_type == Schedule.TriggerType.INTERVAL:
            weeks = trigger_kwargs.get("weeks", 0)
            days = trigger_kwargs.get("days", 0)
            hours = trigger_kwargs.get("hours", 0)
            minutes = trigger_kwargs.get("minutes", 0)
            seconds = trigger_kwargs.get("seconds", 0)
            start_date = trigger_kwargs.get("start_date")
            end_date = trigger_kwargs.get("end_date")
            try:
                trigger = IntervalTrigger(
                    weeks=weeks, days=days, hours=hours, minutes=minutes, seconds=seconds,
                    start_date=start_date, end_date=end_date, timezone=timezone)
            except Exception as e:
                print(f"GSch.CreateTrigger.error -> {e}")
                return None
            return trigger

        if trigger_type == Schedule.TriggerType.DATE:
            run_date = trigger_kwargs.get("run_date")
            try:
                trigger = DateTrigger(run_date=run_date, timezone=timezone)
            except Exception as e:
                print(f"GSch.CreateTrigger.error -> {e}")
                return None
            return trigger

        if trigger_type == Schedule.TriggerType.CRON:
            if "crontab" in trigger_kwargs:
                try:
                    trigger = CronTrigger.from_crontab(trigger_kwargs["crontab"], timezone=timezone)
                except Exception as e:
                    print(f"GSch.CreateTrigger.error -> {e}")
                    return None
                return trigger

            year = trigger_kwargs.get("year")
            month = trigger_kwargs.get("month")
            day = trigger_kwargs.get("day")
            week = trigger_kwargs.get("week")
            day_of_week = trigger_kwargs.get("day_of_week")
            hour = trigger_kwargs.get("hour")
            minute = trigger_kwargs.get("minute")
            second = trigger_kwargs.get("second")
            start_date = trigger_kwargs.get("start_date")
            end_date = trigger_kwargs.get("end_date")
            try:
                trigger = CronTrigger(
                    year=year, month=month, day=day, week=week, day_of_week=day_of_week,
                    hour=hour, minute=minute, second=second, start_date=start_date, end_date=end_date,
                    timezone=timezone)
            except Exception as e:
                print(f"GSch.CreateTrigger.error -> {e}")
                return None
            return trigger

        return None

    @staticmethod
    def get_trigger_info(trigger: BaseTrigger) -> dict | None:
        if isinstance(trigger, IntervalTrigger):
            return {
                "type": Schedule.TriggerType.INTERVAL,
                "interval": trigger.interval.total_seconds(),
                "start_date": trigger.start_date.isoformat() if trigger.start_date else None,
                "end_date": trigger.end_date.isoformat() if trigger.end_date else None,
            }

        if isinstance(trigger, DateTrigger):
            return {
                "type": Schedule.TriggerType.DATE,
                "run_date": trigger.run_date.isoformat() if trigger.run_date else None
            }

        if isinstance(trigger, CronTrigger):
            return {
                "type": Schedule.TriggerType.CRON,
                "fields": {field.name: str(field) for field in trigger.fields},
                "start_date": trigger.start_date.isoformat() if trigger.start_date else None,
                "end_date": trigger.end_date.isoformat() if trigger.end_date else None,
            }

        return None

    @staticmethod
    def validate_trigger(trigger_type: str, trigger_kwargs: dict) -> dict:
        if not trigger_type:
            return {"code": 400, "message": "`trigger_type` cannot be null"}

        message = "Wrong `trigger_kwargs` format when `trigger_type` is \"%s\": %s"

        if trigger_type == Schedule.TriggerType.INTERVAL:
            from apscheduler.triggers.interval import IntervalTrigger
            try:
                trigger = IntervalTrigger(**trigger_kwargs)
            except Exception as e:
                return {"code": 400, "message": message % (trigger_type, e)}

            if trigger.interval.total_seconds() < MIN_INTERVAL_SECONDS:
                return {"code": 400, "message": f'interval seconds must be no less than {MIN_INTERVAL_SECONDS}'}

            return {"code": 200, "data": None}

        if trigger_type == Schedule.TriggerType.DATE:
            from apscheduler.triggers.date import DateTrigger
            try:
                DateTrigger(**trigger_kwargs)
            except Exception as e:
                return {"code": 400, "message": message % (trigger_type, e)}
            return {"code": 200, "data": None}

        if trigger_type == Schedule.TriggerType.CRON:
            from apscheduler.triggers.cron import CronTrigger
            try:
                if "crontab" in trigger_kwargs:
                    trigger = CronTrigger.from_crontab(
                        trigger_kwargs["trigger_kwargs"], timezone=trigger_kwargs.get("timezone"))
                else:
                    trigger = CronTrigger(**trigger_kwargs)
            except Exception as e:
                return {"code": 400, "message": message % (trigger_type, e)}

            now = datetime.datetime.now(trigger.timezone)
            if (previous_time := trigger.get_next_fire_time(None, now)) is None:
                return {"code": 400, "message": "cron trigger has no next fire time"}
            for _ in range(5):
                if (next_time := trigger.get_next_fire_time(previous_time, previous_time)) is None:
                    break
                if (next_time - previous_time).total_seconds() < MIN_INTERVAL_SECONDS:
                    return {"code": 400, "message": f'interval seconds must be no less than {MIN_INTERVAL_SECONDS}'}
                previous_time = next_time

            return {"code": 200, "data": None}

        return {"code": 501, "message": "`trigger_type` must be \"interval\", \"date\", or \"cron\""}


globalScheduler = GlobalScheduler()
globalScheduler.start()
# count = 0
#
#
# def func():
#     global count
#     count += 1
#     print(f"{count % 60}s ...")
#
#
# global_scheduler.scheduler.add_job(func, "interval", seconds=1, id="BACKGROUND")
