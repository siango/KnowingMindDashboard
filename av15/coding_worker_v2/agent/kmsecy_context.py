"""KMSeCy engineering checkpoint read adapter for existing db.postgres.select.
No identity issuer, connection discovery, tool registration or automatic grant.
The caller must supply the existing qualified database binding and audit.
"""
from .database_tools import fail

TARGET = 'kmsecy-context'
OPERATION = 'current_project_checkpoint'
AUTHORITY = 'postgres:kmsecy:secretary.current_project_checkpoint'
CENTRAL = 'd3d7a83e01b8464adb52b4b2e22e7e2c5dfe3ee0'
SQL = (
    "SELECT lane, revision, recorded_status, next_command, central_revision, "
    "source_revision, provenance, recorded_at::text AS recorded_at "
    "FROM secretary.current_project_checkpoint "
    "WHERE central_revision = %s ORDER BY lane LIMIT %s"
)
CONTRACT = {'action': 'select', 'parameters': {}, 'max_rows': 5,
            'provenance_ref': AUTHORITY}


class KMSeCyContextReader:
    """Connection factory comes exclusively from trusted runtime configuration."""
    def __init__(self, connect):
        if not callable(connect):
            fail('KMSECY_CONNECTION_REQUIRED')
        self.connect = connect

    def read(self, operation, contract, params, scope, limit):
        if (operation != OPERATION or contract != CONTRACT or params != {}
                or type(limit) is not int or not 1 <= limit <= 5
                or scope.get('target_id') != TARGET
                or any(not isinstance(scope.get(k), str) or not scope[k]
                       for k in ('mission_id', 'task_id', 'source_sha', 'principal_id'))):
            fail('KMSECY_CONTEXT_SCOPE_DENIED')
        try:
            with self.connect() as conn:
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.execute('SET TRANSACTION READ ONLY')
                        cur.execute("SET LOCAL statement_timeout = '5000ms'")
                        cur.execute("""SELECT current_database(),
                            pg_has_role(current_user,'kmsecy_context_reader','USAGE'),
                            has_table_privilege(current_user,
                                'secretary.project_checkpoint_events',
                                'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER'),
                            has_table_privilege(current_user,
                                'secretary.current_project_checkpoint',
                                'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER'),
                            EXISTS(SELECT 1 FROM pg_roles WHERE rolname=current_user
                                AND (rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls
                                     OR rolreplication)),
                            EXISTS(SELECT 1 FROM pg_roles WHERE rolsuper
                                AND pg_has_role(current_user,oid,'MEMBER'))""")
                        if cur.fetchone() != ('kmsecy', True, False, False, False, False):
                            fail('KMSECY_DATABASE_ROLE_OR_TARGET_DENIED')
                        cur.execute(SQL, (CENTRAL, limit))
                        cols = [d[0] for d in cur.description]
                        rows = [dict(zip(cols, row)) for row in cur.fetchmany(limit + 1)]
                        if len(rows) > limit or any(r['lane'] not in 'ABCDE'
                                or r['central_revision'] != CENTRAL for r in rows):
                            fail('KMSECY_CONTEXT_READBACK_INVALID')
                        if limit == 5 and {r['lane'] for r in rows} != set('ABCDE'):
                            fail('KMSECY_CONTEXT_INCOMPLETE')
                        return {'rows': rows, 'authority_ref': AUTHORITY,
                                'read_only': True, 'execution_authority': False,
                                'independent_qc': 'NOT_RUN'}
        except Exception:
            # Never expose DSN, SQL errors, or private values to clients.
            fail('KMSECY_CONTEXT_READ_UNAVAILABLE')
