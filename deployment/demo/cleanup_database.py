"""Remove only this session's bound database schemas and roles."""
import asyncio
import json
import logging
import re
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'backend/src'))
from psycopg import sql
from enterprise_ai_platform.config import load_settings, DatabaseProbeSettings
from enterprise_ai_platform.composition import database_loop_factory
from enterprise_ai_platform.infrastructure.database.connection import parse_target, direct_connection
from enterprise_ai_platform.infrastructure.database.roles import drop_probe_schema


async def cleanup(*,keep_vector=False):
    path=ROOT/'local/aws-demo/database.json'
    if not path.exists():return
    s=json.loads(path.read_text())
    if not re.fullmatch('db03_probe_[a-f0-9]{32}',s['schema']) or s['reference_schema']!='ref01_probe_'+s['schema'].rsplit('_',1)[1]:
        raise ValueError('Ownership scope mismatch')
    cfg=load_settings(ROOT/'.env',require_file=True,settings_type=DatabaseProbeSettings)
    direct=parse_target(cfg.database_direct_url.get_secret_value(),direct=True)
    async with direct_connection(direct) as c:
        namespace=(await (await c.execute('SELECT oid FROM pg_namespace WHERE nspname=%s',(s['reference_schema'],))).fetchone())
        if namespace:
            row=(await (await c.execute(sql.SQL('SELECT role_name,role_oid FROM {}.runtime_binding').format(sql.Identifier(s['reference_schema'])))).fetchone())
            found=(await (await c.execute('SELECT rolname::text,oid FROM pg_roles WHERE rolname=%s',(s['reference_role'],))).fetchone())
            if row!=found:raise ValueError('Reference role binding mismatch')
            await c.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(s['reference_schema'])))
            db=(await (await c.execute('SELECT current_database()')).fetchone())[0]
            await c.execute(sql.SQL('REVOKE CONNECT ON DATABASE {} FROM {}').format(sql.Identifier(db),sql.Identifier(s['reference_role'])))
            await c.execute(sql.SQL('DROP ROLE {}').format(sql.Identifier(s['reference_role'])))
    await drop_probe_schema(direct,s['schema'])
    if s.get('owned_vector') and not keep_vector:
        async with direct_connection(direct) as c:
            namespace=(await (await c.execute("SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON e.extnamespace=n.oid WHERE e.extname='vector'")).fetchone())
            if namespace==(s['extension_schema'],):
                await c.execute('DROP EXTENSION vector')
                await c.execute(sql.SQL('DROP SCHEMA {}').format(sql.Identifier(s['extension_schema'])))
    s['cleaned']=True
    path.write_text(json.dumps(s,indent=2))
    print('Owned database schemas and roles removed')


if __name__=='__main__':
    logging.disable(logging.CRITICAL)
    with asyncio.Runner(loop_factory=database_loop_factory) as r:r.run(cleanup(keep_vector='--keep-vector' in sys.argv))
