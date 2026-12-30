from django.db import migrations

CREATE = """
CREATE FUNCTION forbid_change() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '% is append only', TG_TABLE_NAME
        USING ERRCODE = 'integrity_constraint_violation';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER history_append_only
    BEFORE UPDATE OR DELETE ON delivery_attemptstatushistory
    FOR EACH ROW EXECUTE FUNCTION forbid_change();

CREATE TRIGGER audit_append_only
    BEFORE UPDATE OR DELETE ON delivery_auditlog
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
"""

DROP = """
DROP TRIGGER audit_append_only ON delivery_auditlog;
DROP TRIGGER history_append_only ON delivery_attemptstatushistory;
DROP FUNCTION forbid_change();
"""


class Migration(migrations.Migration):
    dependencies = [("delivery", "0001_initial")]

    operations = [migrations.RunSQL(sql=CREATE, reverse_sql=DROP)]
