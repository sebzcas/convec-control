import time
import traceback

from django.core.management.base import BaseCommand

from apps.task_center.controllers.control_loop import run_loop_once


class Command(BaseCommand):
    help = "Run the CloudConvection Control Loop"

    def add_arguments(self, parser):
        parser.add_argument("--interval", type=float, default=2.0, help="Control loop polling interval in seconds")

    def handle(self, *args, **options):
        interval = options["interval"]
        if interval <= 0:
            raise ValueError("--interval must be greater than 0")

        # Startup recovery: execute one complete control-loop cycle
        # before entering the normal polling loop.
        self.stdout.write(self.style.WARNING("Running startup recovery..."))

        try:
            result = run_loop_once()
            self.stdout.write(self.style.SUCCESS(f"Startup recovery completed: {result}"))
        except Exception as e:
            print(f"Startup recovery failed: {e}\n{traceback.format_exc()}")
            raise

        self.stdout.write(self.style.SUCCESS("Entering normal control loop..."))

        loop_result = None
        while True:
            started_at = time.monotonic()

            try:
                result = run_loop_once()
                if loop_result != result:
                    print(f"Control loop completed: {result}")
                    loop_result = result
            except Exception as e:
                print(f"Unexpected Control loop error: {e}\n{traceback.format_exc()}")

            elapsed = time.monotonic() - started_at
            time.sleep(max(0, interval - elapsed))
