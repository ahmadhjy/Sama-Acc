"""
Upload a full weekly backup (database + media) to Backblaze B2.

Runs only on Sunday in Asia/Beirut unless --force is passed.

Required environment variables:
  B2_KEY_ID
  B2_APPLICATION_KEY
  B2_BUCKET_NAME
  B2_ENDPOINT          e.g. https://s3.us-west-004.backblazeb2.com
  B2_REGION            optional, e.g. us-west-004

PythonAnywhere: schedule scripts/run_weekly_b2_backup.sh daily; it no-ops on non-Sundays.
"""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from accounts_core.backup_b2 import BackupError, run_backup


class Command(BaseCommand):
    help = "Create a full backup and upload it to Backblaze B2 (keeps only the latest)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--force",
            action="store_true",
            help="Run even if today is not Sunday in Asia/Beirut.",
        )
        parser.add_argument(
            "--keep-local",
            type=str,
            default="",
            help="Optional local path to also save a copy of the zip.",
        )

    def handle(self, *args, **options):
        keep_raw = (options.get("keep_local") or "").strip()
        keep = Path(keep_raw) if keep_raw else None
        try:
            result = run_backup(force=bool(options["force"]), keep_local=keep)
        except BackupError as exc:
            raise CommandError(str(exc)) from exc

        if result.get("skipped"):
            self.stdout.write(self.style.WARNING(f"Skipped: {result['reason']}"))
            return

        self.stdout.write(
            self.style.SUCCESS(
                f"Uploaded {result['object_key']} ({result['bytes']} bytes) "
                f"at {result['created_beirut']}. Previous backups pruned."
            )
        )
