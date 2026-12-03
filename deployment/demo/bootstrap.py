"""Private, repeatable operator setup for the disposable interview database."""
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/'backend/src'), str(ROOT/'reference_service/src')]
import asyncio
import hashlib
import json
import logging
import secrets
import time
from dataclasses import replace
from urllib.parse import quote
from uuid import UUID, uuid4
import boto3
import jwt
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa, ed25519
from psycopg import sql
from psycopg.types.json import Jsonb
from pydantic import SecretStr
from enterprise_ai_platform.authorization_check import Harness
from enterprise_ai_platform.composition import database_loop_factory
from enterprise_ai_platform.config import DatabaseProbeSettings, Settings, load_settings
from enterprise_ai_platform.infrastructure.database.connection import parse_target, verify_same_database, direct_connection, RuntimeDatabase
from enterprise_ai_platform.infrastructure.database.migration import migrate
from enterprise_ai_platform.infrastructure.database.roles import provision_role
from enterprise_ai_platform.modules.authorization.domain import RoleGrant
from reimbursement_service.infrastructure.database.target import Target, schema_and_role
from reimbursement_service.infrastructure.database.migration import migrate as ref_migrate

OUT = ROOT/'local/aws-demo'
FILE = OUT/'database.json'


def save(state):
    FILE.write_text(json.dumps(state, default=str, indent=2), encoding='utf-8')


def uri(target):
    return 'postgresql://'+quote(target.user, safe='')+':'+quote(target.password, safe='')+'@'+target.host+':'+str(target.port)+'/'+quote(target.dbname, safe='')+'?sslmode=verify-full'


async def database():
    if FILE.exists():
        return await resume_database()
    settings = load_settings(ROOT/'.env', require_file=True, settings_type=DatabaseProbeSettings)
    base = parse_target(settings.database_url.get_secret_value())
    direct = parse_target(settings.database_direct_url.get_secret_value(), direct=True)
    verify_same_database(base, direct)
    baseline=json.loads((OUT/'baseline.json').read_text()) if (OUT/'baseline.json').exists() else {}
    key = uuid4().hex
    state = dict(schema='db03_probe_'+key, reference_schema='ref01_probe_'+key, extension_schema='eai_vector_probe_'+key)
    save(state)
    async with direct_connection(direct) as admin:
        if not await (await admin.execute("SELECT 1 FROM pg_extension WHERE extname='vector'")).fetchone():
            await admin.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(state['extension_schema'])))
            await admin.execute(sql.SQL('CREATE EXTENSION vector WITH SCHEMA {}').format(sql.Identifier(state['extension_schema'])))
            state['owned_vector'] = True
            save(state)
    await migrate(direct, schema=state['schema'], upgrade=True)
    target = await provision_role(direct, base, schema=state['schema'], role_name='eai_runtime_'+key)
    state['platform_uri'] = uri(target)
    save(state)
    ref_direct = Target(direct.host, direct.port, direct.dbname, direct.user, direct.password, direct.channel_binding)
    ref_target = replace(ref_direct, user=schema_and_role(state['reference_schema']), password=secrets.token_urlsafe(48))
    await ref_migrate(ref_direct, ref_target, schema=state['reference_schema'], upgrade=True)
    state['reference_uri'] = uri(ref_target)
    state['reference_role'] = ref_target.user
    state['platform_role'] = target.user
    save(state)
    db = RuntimeDatabase(target, schema=state['schema'])
    async with direct_connection(direct) as admin:
        h = Harness(admin, db, state['schema'])
        tenant = UUID(baseline['tenant']) if baseline else uuid4()
        state['tenant'] = str(tenant)
        state['people'] = []
        for index, label in enumerate(['employee', 'approver']):
            previous=next((x for x in baseline.get('people',[]) if x['label']==label),{})
            person = UUID(previous['person']) if previous else uuid4()
            grants = [RoleGrant('employee', 'tenant', str(tenant))]
            if index == 0:
                grants += [RoleGrant('knowledge_manager', 'tenant', str(tenant)), RoleGrant('process_owner', 'process', 'reimbursement')]
            else:
                grants += [RoleGrant('approver', 'process', 'reimbursement')]
            member = await h.member(tenant, person, member=UUID(previous['member']) if previous else None, grants=tuple(grants))
            token, csrf = await h.session(tenant, person)
            state['people'].append(dict(person=str(person), member=str(member), label=label, token=token, csrf=csrf,
                **({'password':previous['password']} if previous.get('password') else {})))
            save(state)
        await h.execute("UPDATE {s}.tenants SET name='Atlas Operations',slug='atlas-operations',timezone='Asia/Singapore' WHERE id=%s", (tenant,))
        await finish_database(state, h, tenant)
    print('Isolated database and demo memberships prepared')


async def finish_database(state, h, tenant):
    await h.execute("INSERT INTO {s}.tenant_configs(tenant_id,id,config_version,assistant_name,locales,help_contact,instruction_text,connector_ref,model_policy_ref,schema_version) VALUES(%s,%s,2,'Enterprise Assistant','[\"en\",\"id\"]','People Operations','Answer policy questions with sources and help prepare reimbursement drafts.','reimbursement','bedrock',1) ON CONFLICT DO NOTHING", (tenant,uuid4()))
    await h.execute("UPDATE {s}.tenants SET config_version=2,version=version+1 WHERE id=%s AND config_version=1", (tenant,))
    state['scheduler'] = secrets.token_urlsafe(32)
    state['executor'] = secrets.token_urlsafe(32)
    state['worker_id'] = str(uuid4())
    for capability, credential, ident in [('scheduler', state['scheduler'], str(uuid4())), ('executor', state['executor'], state['worker_id'])]:
        hashed = hashlib.sha256(('eai:job-caller:v1:'+credential).encode()).hexdigest()
        await h.execute("INSERT INTO {s}.job_callers(id,credential_hash,capability,tenant_id,expires_at) VALUES(%s,%s,%s,%s,clock_timestamp()+interval '90 days')", (ident, hashed, capability, tenant if capability == 'executor' else None))
    state['service_credential'] = secrets.token_urlsafe(32)
    state['dispatch'] = secrets.token_urlsafe(32)
    state['recovery'] = secrets.token_urlsafe(32)
    credential_hash = hashlib.sha256(('eai:internal-caller:v1:'+state['service_credential']).encode()).hexdigest()
    await h.execute("INSERT INTO {s}.internal_caller_credentials(id,caller_ref,credential_hash,audience,delegation_caller,allowed_actions,expires_at) VALUES(%s,'reimbursement',%s,'reference-reimbursement','platform-dispatcher',%s,clock_timestamp()+interval '90 days')", (uuid4(), credential_hash, Jsonb(['trip.read','claim.read','operation.read','claim.submit','claim.information','claim.decide','workflow.read','trips.list'])))
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = {**jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key(), as_dict=True), 'alg':'RS256', 'use':'sig', 'kid':'current'}
    state['signing_pem'] = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    await h.execute("INSERT INTO {s}.delegation_keys VALUES('enterprise-ai-platform','current',%s,true,clock_timestamp()-interval '1 hour',clock_timestamp()+interval '90 days')", (Jsonb(jwk),))
    terminal = ed25519.Ed25519PrivateKey.generate()
    state['terminal_private'] = terminal.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()).hex()
    receipt = secrets.token_bytes(32)
    await h.execute("INSERT INTO {s}.receipt_receiver_keys VALUES(%s,'current',%s,true,clock_timestamp()-interval '1 hour',clock_timestamp()+interval '90 days')", (credential_hash, receipt))
    now = int(time.time())
    state['receipt_security'] = json.dumps(dict(credential_hash=credential_hash, key_id='current', key_hex=receipt.hex(), not_before=now-60, not_after=now+90*86400,
        terminal_keys={'current': dict(public_hex=terminal.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex(), not_before=now-60, not_after=now+90*86400, revoked=False)}))
    state['verifier_key'] = Fernet.generate_key().decode()
    state['ready'] = True
    save(state)

async def resume_database():
    state=json.loads(FILE.read_text())
    if state.get('ready'): return
    settings=load_settings(ROOT/'.env', require_file=True,settings_type=DatabaseProbeSettings)
    direct=parse_target(settings.database_direct_url.get_secret_value(),direct=True)
    async with direct_connection(direct) as admin:
        h=Harness(admin,None,state['schema'])
        await finish_database(state,h,UUID(state['tenant']))
    print('Isolated database and demo memberships prepared')


async def configure():
    state = json.loads(FILE.read_text())
    session = json.loads((OUT/'session.json').read_text())
    aws = boto3.Session(region_name='ap-southeast-1')
    cf = aws.client('cloudformation')
    resources = {x['LogicalResourceId']: x.get('PhysicalResourceId') for x in cf.list_stack_resources(StackName=session['name'])['StackResourceSummaries']}
    pool, clientid, edge = resources.get('UserPool'), resources.get('UserPoolClient'), resources.get('Edge')
    if not all([pool, clientid, edge]):
        raise ValueError('Waiting for Cognito and CloudFront resources')
    cognito = aws.client('cognito-idp')
    client = cognito.describe_user_pool_client(UserPoolId=pool, ClientId=clientid)['UserPoolClient']
    origin = 'https://'+aws.client('cloudfront').get_distribution(Id=edge)['Distribution']['DomainName']
    issuer = 'https://cognito-idp.ap-southeast-1.amazonaws.com/'+pool
    domain = 'https://'+session['name']+'.auth.ap-southeast-1.amazoncognito.com'
    settings = load_settings(ROOT/'.env', require_file=True, settings_type=DatabaseProbeSettings)
    direct = parse_target(settings.database_direct_url.get_secret_value(), direct=True)
    async with direct_connection(direct) as admin:
        for person in state['people']:
            email = person['label']+'@atlas.example.com'
            password = person.get('password') or 'Demo!'+secrets.token_urlsafe(20)+'9aA'
            try:
                cognito.admin_create_user(UserPoolId=pool, Username=email, MessageAction='SUPPRESS', UserAttributes=[{'Name':'email','Value':email},{'Name':'email_verified','Value':'true'}])
            except cognito.exceptions.UsernameExistsException:
                pass
            cognito.admin_set_user_password(UserPoolId=pool, Username=email, Password=password, Permanent=True)
            user = cognito.admin_get_user(UserPoolId=pool, Username=email)
            subject = next(x['Value'] for x in user['UserAttributes'] if x['Name']=='sub')
            await admin.execute(sql.SQL('UPDATE {}.principals SET issuer=%s,subject=%s WHERE id=%s').format(sql.Identifier(state['schema'])), (issuer, subject, person['person']))
            person.update(email=email, password=password)
    s = Settings(env='production', host='0.0.0.0', port=8000, database_enabled=True, database_url=state['platform_uri'], database_schema=state['schema'], database_pool_max_size=2,
        auth_enabled=True, auth_callback_logging_controlled=True, auth_jwks_background_refresh=False, auth_verifier_key=state['verifier_key'],
        oidc_issuer=issuer, oidc_client_id=clientid, oidc_client_secret=client['ClientSecret'], public_origin=origin, oidc_redirect_uri=origin+'/api/v1/auth/callback',
        oidc_authorization_endpoint=domain+'/oauth2/authorize', oidc_token_endpoint=domain+'/oauth2/token', oidc_jwks_uri=issuer+'/.well-known/jwks.json',
        internal_auth_enabled=True, browser_context_enabled=True, files_enabled=True, files_bucket=session['name']+'-files', knowledge_enabled=True, conversations_enabled=True,
        organization_enabled=True, reimbursement_enabled=True, reimbursement_origin='https://reference-api.enterprise-ai.svc.cluster.local',
        reimbursement_dispatcher_credential=state['dispatch'], reimbursement_signing_private_key=state['signing_pem'], reimbursement_recovery_credential=state['recovery'],
        receipts_enabled=True, receipt_security=state['receipt_security'], drafts_enabled=True, actions_enabled=True, flow_enabled=True)
    values = {}
    for name, field in Settings.model_fields.items():
        value = getattr(s, name)
        if value is None:
            continue
        if isinstance(value, SecretStr):
            value = value.get_secret_value()
        alias = field.validation_alias if isinstance(field.validation_alias, str) else 'APP_'+name.upper()
        values[alias] = str(value).lower() if isinstance(value, bool) else str(value)
    values.update(EAI_INTERNAL_CA_FILE='/etc/eai/ca/ca.crt', EAI_JOURNAL_ENABLED='false', AWS_REGION='ap-southeast-1', AWS_DEFAULT_REGION='ap-southeast-1')
    ref = dict(REIMBURSEMENT_DATABASE_URL=state['reference_uri'], REIMBURSEMENT_SCHEMA=state['reference_schema'], REIMBURSEMENT_HOST='0.0.0.0', REIMBURSEMENT_PORT='8010', REIMBURSEMENT_POOL_SIZE='2',
        REIMBURSEMENT_PLATFORM_ORIGIN='https://platform-api.enterprise-ai.svc.cluster.local', REIMBURSEMENT_PLATFORM_CREDENTIAL=state['service_credential'], REIMBURSEMENT_DISPATCHER_CREDENTIAL=state['dispatch'],
        REIMBURSEMENT_RECOVERY_CREDENTIAL=state['recovery'], REIMBURSEMENT_TERMINAL_KEY_ID='current', REIMBURSEMENT_TERMINAL_PRIVATE_HEX=state['terminal_private'], EAI_INTERNAL_CA_FILE='/etc/eai/ca/ca.crt', EAI_JOURNAL_ENABLED='false')
    for key in ['CATALOG','CLAIM_ACCESS','DRAFT_SOURCES','ACTION_SOURCES','WORKFLOW']:
        ref['REIMBURSEMENT_'+key+'_ENABLED'] = 'true'
    worker = {**values, 'SCHEDULER_CREDENTIAL':state['scheduler'], 'EXECUTORS_JSON':json.dumps({state['worker_id']:state['executor']}), 'EAI_ENABLE_MODEL_EXECUTION':'true', 'EAI_FICTIONAL_APAC_ENABLED':'true', 'EAI_RAG_PROMPT_VERSION':'rag-extractive-v3', 'GOMAXPROCS':'1'}
    items = [{'apiVersion':'v1','kind':'Secret','metadata':{'name':'eai-'+name,'namespace':'enterprise-ai'},'type':'Opaque','stringData':env} for name, env in [('platform',values),('reference',ref),('worker',worker)]]
    (OUT/'secrets.json').write_text(json.dumps({'apiVersion':'v1','kind':'List','items':items}), encoding='utf-8')
    state['origin'] = origin
    save(state)
    (OUT/'demo-access.txt').write_text('Demo: '+origin+'\n\n'+'\n\n'.join(x['label']+': '+x['email']+'\nPassword: '+x['password'] for x in state['people']), encoding='utf-8')
    print('Private deployment configuration written; credentials stay local')


if __name__ == '__main__':
    logging.disable(logging.CRITICAL)
    try:
        with asyncio.Runner(loop_factory=database_loop_factory) as runner:
            runner.run(database() if sys.argv[-1]=='database' else configure())
    except Exception as error:
        import traceback
        print(json.dumps({'error_type':type(error).__name__, 'code':str(error) if type(error).__name__=='CheckFailure' else None,
            'frames':[{'function':x.name,'line':x.lineno} for x in traceback.extract_tb(error.__traceback__)[-4:]]}), flush=True)
        raise SystemExit(1) from None
