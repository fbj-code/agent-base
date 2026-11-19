"""Apply both identity migration states inside the isolated pytest PostgreSQL database."""

from django.db import connection
from django.db.migrations.executor import MigrationExecutor


def test_existing_session_and_run_data_survive_identity_migration(transactional_db):
    executor = MigrationExecutor(connection)
    old_target = [("storage", "0001_initial")]
    executor.migrate(old_target)
    old = executor.loader.project_state(old_target).apps
    session = old.get_model("storage", "Session").objects.create(
        user_id="alice",
        pi_session_file="/private/context.jsonl",
        pi_session_id="original-pi-id",
        auto_compaction=False,
    )
    run = old.get_model("storage", "Run").objects.create(session=session, kind="message", status="succeeded")
    event = old.get_model("storage", "RunEvent").objects.create(
        run=run, name="run.finished", data={"status": "succeeded"}
    )
    call = old.get_model("storage", "ToolCall").objects.create(
        run=run, call_id="c1", name="demo_echo", status="succeeded", result={"text": "hello"}
    )
    executor = MigrationExecutor(connection)
    new_target = [("storage", "0002_user_only_identity")]
    executor.migrate(new_target)
    new = executor.loader.project_state(new_target).apps
    Session = new.get_model("storage", "Session")
    assert {f.name for f in Session._meta.fields} == {
        "id",
        "user_id",
        "pi_session_file",
        "pi_session_id",
        "auto_compaction",
        "created_at",
    }
    restored = Session.objects.get(pk=session.pk)
    assert restored.user_id == "alice"
    assert restored.pi_session_file == "/private/context.jsonl"
    assert restored.pi_session_id == "original-pi-id"
    assert restored.auto_compaction is False
    assert new.get_model("storage", "Run").objects.get(pk=run.pk).session_id == session.pk
    assert new.get_model("storage", "RunEvent").objects.get(pk=event.pk).data == {"status": "succeeded"}
    assert new.get_model("storage", "ToolCall").objects.get(pk=call.pk).result == {"text": "hello"}
    with connection.cursor() as cursor:
        columns = connection.introspection.get_table_description(cursor, "storage_session")
        assert {column.name for column in columns} == {field.column for field in Session._meta.fields}
