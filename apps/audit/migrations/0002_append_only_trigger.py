"""
Enforce append-only at the database level on PostgreSQL.

The model-level save()/delete() guards are bypassable via
QuerySet.update()/delete() or raw SQL, so a trigger blocks any UPDATE or
DELETE of audit rows for every client, including the ORM and psql.

DDL statements (ALTER TABLE) do not fire row-level triggers, so future
schema migrations on audit_logs are unaffected.
"""

from django.db import migrations

TRIGGER_SQL = """
CREATE OR REPLACE FUNCTION protect_audit_log_rows()
RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'audit_logs is append-only: UPDATE and DELETE are forbidden';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS audit_log_append_only ON {table};
CREATE TRIGGER audit_log_append_only
BEFORE UPDATE OR DELETE ON {table}
FOR EACH ROW EXECUTE FUNCTION protect_audit_log_rows();
"""

REVERSE_SQL = """
DROP TRIGGER IF EXISTS audit_log_append_only ON {table};
DROP FUNCTION IF EXISTS protect_audit_log_rows();
"""


def apply_trigger(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    table = apps.get_model("audit", "AuditLog")._meta.db_table
    schema_editor.execute(TRIGGER_SQL.format(table=table))


def remove_trigger(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    table = apps.get_model("audit", "AuditLog")._meta.db_table
    schema_editor.execute(REVERSE_SQL.format(table=table))


class Migration(migrations.Migration):
    dependencies = [
        ("audit", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(apply_trigger, remove_trigger),
    ]
