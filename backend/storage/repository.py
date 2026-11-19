from functools import wraps

from asgiref.sync import sync_to_async
from django.db import IntegrityError, close_old_connections, transaction
from django.utils import timezone

from storage.errors import RepositoryError
from storage.models import Run, RunEvent, Session, ToolCall


def database_call(function):
    @sync_to_async
    @wraps(function)
    def wrapped(*args, **kwargs):
        close_old_connections()
        try:
            return function(*args, **kwargs)
        finally:
            # Background runs and SSE outlive HTTP requests; release their short
            # PostgreSQL connections without waiting for request cleanup.
            close_old_connections()

    return wrapped


def _session_dict(obj):
    return {
        "id": str(obj.id),
        "auto_compaction": obj.auto_compaction,
        "pi_session_id": obj.pi_session_id,
        "created_at": obj.created_at.isoformat(),
    }


def _run_dict(obj):
    return {
        "id": str(obj.id),
        "session_id": str(obj.session_id),
        "kind": obj.kind,
        "status": obj.status,
        "error": obj.error,
        "created_at": obj.created_at.isoformat(),
        "finished_at": obj.finished_at.isoformat() if obj.finished_at else None,
    }


@database_call
def create_session(actor, auto_compaction):
    obj = Session.objects.create(user_id=actor.user_id, auto_compaction=auto_compaction)
    return _session_dict(obj)


@database_call
def list_sessions(actor):
    return [
        _session_dict(s) for s in Session.objects.filter(user_id=actor.user_id).order_by("-created_at")[:100]
    ]


@database_call
def session_record(actor, session_id):
    try:
        obj = Session.objects.get(pk=session_id, user_id=actor.user_id)
    except Session.DoesNotExist:
        raise RepositoryError("not_found", "Session not found", 404) from None
    return {**_session_dict(obj), "pi_session_file": obj.pi_session_file}


@database_call
def bind_session(session_id, path, pi_id):
    with transaction.atomic():
        obj = Session.objects.get(pk=session_id)
        if obj.pi_session_file and (obj.pi_session_file != path or obj.pi_session_id != pi_id):
            raise RepositoryError("session_mapping_changed", "Pi returned a different session mapping", 502)
        obj.pi_session_file, obj.pi_session_id = path, pi_id
        obj.save(update_fields=["pi_session_file", "pi_session_id"])


@database_call
def set_auto_compaction(session_id, enabled):
    Session.objects.filter(pk=session_id).update(auto_compaction=enabled)


@database_call
def create_run(session_id, kind):
    try:
        return _run_dict(Run.objects.create(session_id=session_id, kind=kind))
    except IntegrityError:
        raise RepositoryError("session_busy", "Session already has an active run", 409) from None


@database_call
def get_run(actor, run_id):
    try:
        obj = Run.objects.get(pk=run_id, session__user_id=actor.user_id)
    except Run.DoesNotExist:
        raise RepositoryError("not_found", "Run not found", 404) from None
    return _run_dict(obj)


@database_call
def update_run(run_id, status, error=None):
    values = {"status": status, "error": error}
    if status in Run.TERMINAL:
        values["finished_at"] = timezone.now()
    Run.objects.filter(pk=run_id).update(**values)


@database_call
def request_cancellation(run_id):
    # Cleanup may have already committed a terminal state on the other task.
    Run.objects.filter(pk=run_id, status__in=["queued", "running"]).update(status="cancelling")


@database_call
def append_event(run_id, name, data):
    obj = RunEvent.objects.create(run_id=run_id, name=name, data=data)
    return {"id": obj.id, "event": name, "data": data}


@database_call
def events_after(run_id, cursor):
    return [
        {"id": obj.id, "event": obj.name, "data": obj.data}
        for obj in RunEvent.objects.filter(run_id=run_id, id__gt=cursor).order_by("id")[:200]
    ]


@database_call
def recover_interrupted():
    with transaction.atomic():
        active = list(Run.objects.filter(status__in=["queued", "running", "cancelling"]))
        for obj in active:
            obj.status, obj.finished_at = "interrupted", timezone.now()
            obj.error = {"code": "server_restart", "message": "In-flight operation was interrupted"}
            obj.save(update_fields=["status", "finished_at", "error"])
            RunEvent.objects.create(
                run=obj, name="run.finished", data={"status": obj.status, "error": obj.error}
            )
        ToolCall.objects.filter(status="running").update(status="interrupted", finished_at=timezone.now())
    return len(active)


@database_call
def claim_tool_call(run_id, call_id, name):
    try:
        return ToolCall.objects.create(run_id=run_id, call_id=call_id, name=name).pk
    except IntegrityError:
        raise RepositoryError("duplicate_call", "Tool call ID already used in this run", 409) from None


@database_call
def finish_tool_call(pk, status, result):
    ToolCall.objects.filter(pk=pk).update(status=status, result=result, finished_at=timezone.now())
