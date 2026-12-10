import os

from celery import Celery, Task
from celery.schedules import crontab

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")


class AuditAwareTask(Task):
    """Carry the audit context (actor, request id) from callers into workers.

    apply_async attaches the captured context as a message header; __call__
    restores it around the task body. In eager mode the task runs in the
    caller's thread where the ContextVars are already active, so a missing
    header simply falls through.
    """

    def apply_async(
        self,
        args=None,
        kwargs=None,
        task_id=None,
        producer=None,
        link=None,
        link_error=None,
        shadow=None,
        **options,
    ):
        from apps.common.audit_context import capture_audit_context

        context = capture_audit_context()
        if context:
            headers = dict(options.get("headers") or {})
            headers.setdefault("audit_context", context)
            options["headers"] = headers
        return super().apply_async(
            args=args,
            kwargs=kwargs,
            task_id=task_id,
            producer=producer,
            link=link,
            link_error=link_error,
            shadow=shadow,
            **options,
        )

    def __call__(self, *args, **kwargs):
        headers = getattr(getattr(self, "request", None), "headers", None) or {}
        context = headers.get("audit_context")
        if not context:
            return super().__call__(*args, **kwargs)
        from apps.common.audit_context import apply_audit_context

        with apply_audit_context(context):
            return super().__call__(*args, **kwargs)


app = Celery("gu_lms", task_cls=AuditAwareTask)

app.config_from_object("django.conf:settings", namespace="CELERY")

app.autodiscover_tasks()
app.conf.beat_schedule = {
    "expire-stuck-assessment-attempts": {
        "task": "apps.assessments.tasks.expire_tasks.expire_stuck_assessment_attempts",
        "schedule": 60.0,  # every minute
    },
    "purge-expired-audit-logs": {
        "task": "apps.audit.tasks.purge_expired_audit_logs",
        "schedule": crontab(hour=3, minute=0),  # daily
    },
    "sync-current-academic-period": {
        "task": "apps.academics.tasks.sync_current_academic_period_task",
        "schedule": crontab(hour=0, minute=5),  # daily in CELERY_TIMEZONE
    },
    "assign-due-peer-reviews": {
        "task": "apps.assignments.tasks.assign_due_peer_reviews_task",
        "schedule": 300.0,  # every 5 minutes
    },
}


@app.task(bind=True, ignore_reslts=True)
def debug_task(self):
    print(f"Celery request: {self.request!r}")
