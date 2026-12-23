# L19, P11: only the field names change. No column is renamed (db_column), so the data migrations that depend
# on 0001 and the previous release keep working. The database gets three new comments and nothing else.
# Those data migrations may also run with this one in their state (a RunPython gets every applied migration, not
# only its dependencies): there the historical model keeps the old names as properties, to write and to read.
from django.db import migrations, models
from django.db.migrations.operations.base import Operation

SEVERITY_CHOICES = [('I', 'Information'), ('W', 'Warning'), ('E', 'Error'), ('S', 'Severe'), ('F', 'Fatal')]

OBJECT_COMMENT = 'What the event is about, two letters: a table or a common area such as ML for mail.'
CODE_COMMENT = 'Full code of the event: domain, object, number and severity.'
OLD_OBJECT_COMMENT = 'Technical area, two letters, such as DB for the database.'
OLD_CODE_COMMENT = 'Full code of the event: domain, subsystem, number and severity.'
NAME_COMMENT = 'Who did it: login name of the user, name of the command, anonymous or system.'
OLD_NAME_COMMENT = 'Login name of the author, kept after the user is deleted.'


def old_name(new):
    return property(lambda self: getattr(self, new), lambda self, value: setattr(self, new, value))


class OldNames:
    service = old_name('domain')
    subsystem = old_name('object_code')
    type = old_name('severity')


class KeepOldNames(Operation):
    # State only: Model(service=...) accepts a property, so the committed copies of the logs still run (D29).
    reduces_to_sql = False
    reversible = True

    def state_forwards(self, app_label, state):
        state.models[app_label, 'log'].bases = (OldNames, *state.models[app_label, 'log'].bases)
        state.reload_model(app_label, 'log', delay=True)

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        pass

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        pass

    def describe(self):
        return 'Keep the old names of the Log fields on the historical model'


def comment_on(column, text):
    return f'COMMENT ON COLUMN "fmc_log_log"."{column}" IS \'{text}\''


class PostgresOnly(migrations.SeparateDatabaseAndState):
    # D62: comments exist only on PostgreSQL; on SQLite rebuilding the table drops P11 columns.
    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == 'postgresql':
            super().database_forwards(app_label, schema_editor, from_state, to_state)

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == 'postgresql':
            super().database_backwards(app_label, schema_editor, from_state, to_state)


class Migration(migrations.Migration):

    dependencies = [
        ('fmc_log', '0002_db_comments'),
    ]

    operations = [
        PostgresOnly(
            state_operations=[
                # RenameField does not rename the fields of Meta.indexes: out before, back after.
                migrations.RemoveIndex(model_name='log', name='fmc_log_service_idx'),
                migrations.RemoveIndex(model_name='log', name='fmc_log_subsystem_idx'),
                migrations.AlterField(
                    model_name='log',
                    name='service',
                    field=models.CharField(db_column='service', db_comment='Domain of the project, three letters.', max_length=3, verbose_name='domain'),
                ),
                migrations.AlterField(
                    model_name='log',
                    name='subsystem',
                    field=models.CharField(db_column='subsystem', db_comment=OBJECT_COMMENT, max_length=2, verbose_name='object'),
                ),
                migrations.AlterField(
                    model_name='log',
                    name='type',
                    field=models.CharField(choices=SEVERITY_CHOICES, db_column='type', db_comment='Severity of the event, one letter.', max_length=1, verbose_name='severity'),
                ),
                migrations.AlterField(
                    model_name='log',
                    name='code',
                    field=models.CharField(db_comment=CODE_COMMENT, max_length=8, verbose_name='code'),
                ),
                migrations.AlterField(
                    model_name='log',
                    name='created_by_name',
                    field=models.CharField(blank=True, db_comment=NAME_COMMENT, max_length=150, verbose_name='created by (name)'),
                ),
                migrations.RenameField(model_name='log', old_name='service', new_name='domain'),
                migrations.RenameField(model_name='log', old_name='subsystem', new_name='object_code'),
                migrations.RenameField(model_name='log', old_name='type', new_name='severity'),
                migrations.AddIndex(
                    model_name='log',
                    index=models.Index(fields=['domain'], name='fmc_log_service_idx'),
                ),
                migrations.AddIndex(
                    model_name='log',
                    index=models.Index(fields=['object_code'], name='fmc_log_subsystem_idx'),
                ),
                KeepOldNames(),
            ],
            # D62: plain COMMENT ON, an AlterField of a comment also rewrites the column type.
            database_operations=[
                migrations.RunSQL(
                    sql=[
                        comment_on('subsystem', OBJECT_COMMENT),
                        comment_on('code', CODE_COMMENT),
                        comment_on('created_by_name', NAME_COMMENT),
                    ],
                    reverse_sql=[
                        comment_on('subsystem', OLD_OBJECT_COMMENT),
                        comment_on('code', OLD_CODE_COMMENT),
                        comment_on('created_by_name', OLD_NAME_COMMENT),
                    ],
                ),
            ],
        ),
    ]
