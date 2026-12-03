"""Seed a real uploaded policy, scanned receipt, and reimbursement trip."""
import asyncio
import hashlib
import hmac
import io
import json
import logging
import secrets
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/'backend/src'), str(ROOT/'reference_service/src')]
import httpx
from psycopg import sql
from psycopg.types.json import Jsonb
from enterprise_ai_platform.composition import database_loop_factory
from enterprise_ai_platform.config import load_settings, DatabaseProbeSettings
from enterprise_ai_platform.infrastructure.database.connection import direct_connection, parse_target, RuntimeDatabase
from enterprise_ai_platform.modules.identity.service import digest
from enterprise_ai_platform.modules.policies.domain import encoded
from reimbursement_service.modules.policies.domain import Package, canonical_body
OUT = ROOT/'local/aws-demo'


def receipt_pdf():
    text = b'BT /F1 16 Tf 60 720 Td (BUKTI PERJALANAN KANTOR) Tj 0 -40 Td (Transportasi perjalanan kantor - SGD 125.00 - Lunas) Tj 0 -30 Td (Referensi ATLAS-001) Tj ET'
    objects = [b'<< /Type /Catalog /Pages 2 0 R >>', b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',
        b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>', b'<< /Length '+str(len(text)).encode()+b' >>\nstream\n'+text+b'\nendstream']
    data=bytearray(b'%PDF-1.4\n'); offsets=[]
    for index, obj in enumerate(objects,1):
        offsets.append(len(data));data.extend(str(index).encode()+b' 0 obj\n'+obj+b'\nendobj\n')
    start=len(data);data.extend(b'xref\n0 6\n0000000000 65535 f \n')
    for offset in offsets:data.extend(f'{offset:010} 00000 n \n'.encode())
    data.extend(b'trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n'+str(start).encode()+b'\n%%EOF\n')
    return bytes(data)


async def main():
    state = json.loads((OUT/'database.json').read_text())
    progress = json.loads((OUT/'seed.json').read_text()) if (OUT/'seed.json').exists() else {}
    baseline=json.loads((OUT/'baseline.json').read_text()) if (OUT/'baseline.json').exists() else {}
    def save():
        (OUT/'seed.json').write_text(json.dumps(progress, indent=2))
    employee = state['people'][0]
    headers = {'Origin':state['origin'], 'X-CSRF-Token':employee['csrf']}
    async with httpx.AsyncClient(base_url=state['origin'], timeout=30, headers=headers, cookies={'__Host-eai-session':employee['token']}) as client:
        async def request(method, path, **kw):
            r = await client.request(method, path, **kw)
            if r.status_code not in (200,201,202):
                raise ValueError(path+':'+str(r.status_code))
            return r.json()
        identity = await request('GET','/api/v1/me',headers={'X-EAI-CSRF-Bootstrap':'1','Sec-Fetch-Site':'same-origin'})
        employee['csrf'] = identity['csrf_token']
        client.headers.update({'X-CSRF-Token':identity['csrf_token'],'X-EAI-Expected-Context':identity['context_binding']})
        (OUT/'database.json').write_text(json.dumps(state,indent=2))
        async def upload(label, purpose, data, mime):
            if label not in progress:
                progress[label] = await request('POST','/api/v1/files?purpose='+purpose,content=data,
                    headers={'Content-Type':mime,'Idempotency-Key':str(uuid4())})
                save()
            ident = progress[label]['id']
            for _ in range(40):
                status = await request('GET','/api/v1/files/'+ident+'/status')
                if status['scan_state']=='ready':
                    return ident
                if status['scan_state'] in ('rejected','failed'):
                    raise ValueError('Upload rejected: '+label)
                await asyncio.sleep(3)
            raise ValueError('Inspection timeout: '+label)
        policy_text = 'Bukti pengeluaran wajib dilampirkan. Batas reimbursement adalah SGD 500. Pengajuan dilakukan maksimal 7 hari setelah perjalanan selesai. Pengajuan memerlukan persetujuan approver.'
        fid = await upload('policy_file','knowledge',policy_text.encode(),'text/plain')
        if 'document' not in progress:
            progress['document'] = await request('POST','/api/v1/knowledge/documents',json=dict(file_id=fid,key=str(uuid4()),title='Kebijakan reimbursement',readers=[x['person'] for x in state['people']]))
            save()
        doc = progress['document']
        for _ in range(40):
            status = await request('GET','/api/v1/knowledge/documents/'+doc['document_id']+'/versions/'+doc['version_id']+'/status')
            if status['index_state']=='ready':
                break
            await asyncio.sleep(3)
        else:
            raise ValueError('Policy ingestion timeout')
        if status['publication_state'] != 'published':
            await request('POST','/api/v1/knowledge/versions/'+doc['version_id']+'/publish',json=dict(expected_version=status['document_version'],key=str(uuid4())))
        receipt=receipt_pdf()
        (OUT/'bukti-perjalanan.pdf').write_bytes(receipt)
        progress['receipt_id'] = await upload('receipt_file','receipt',receipt,'application/pdf')
        save()
    settings = load_settings(ROOT/'.env',require_file=True,settings_type=DatabaseProbeSettings)
    direct = parse_target(settings.database_direct_url.get_secret_value(),direct=True)
    db=RuntimeDatabase(parse_target(state['platform_uri']),schema=state['schema'],max_size=2)
    await db.open()
    try:
        async with direct_connection(direct) as admin:
            async def platform(q,args=()):
                return await admin.execute(sql.SQL(q).format(s=sql.Identifier(state['schema'])),args)
            async def reference(q,args=()):
                return await admin.execute(sql.SQL(q).format(s=sql.Identifier(state['reference_schema'])),args)
            if not progress.get('configured'):
                tenant, actor, package_id = state['tenant'],employee['person'],baseline.get('seed',{}).get('policy_id',str(uuid4()))
                day = datetime.fromisoformat(json.loads((OUT/'session.json').read_text())['scenario_date']).date()
                chunk = (await (await platform('SELECT content_digest FROM {s}.document_versions WHERE id=%s',(doc['version_id'],))).fetchone())[0]
                content = dict(tenant_id=tenant,package_id=package_id,package_version=1,schema_version=1,valid_trip_end_from='2026-01-01',valid_trip_end_to=None,timezone='Asia/Singapore',
                    document_versions=[dict(document_id=doc['document_id'],version_id=doc['version_id'],content_digest=chunk)],
                    rules=dict(currency='SGD',submission_deadline_days=7,max_total_minor=50000,categories=[dict(code='travel',receipt_required=True,max_amount_minor=50000)],approval_route=[dict(stage=1,approver_id=state['people'][1]['person'],scope_ref='reimbursement')]))
                canonical = encoded(content)
                package_digest = hashlib.sha256(b'reimbursement:rule-package:v1:'+canonical).hexdigest()
                async def call(op, value):
                    async with db.transaction() as connection:
                        result = (await (await connection.execute(sql.SQL('SELECT {}.policy_call(%s,%s,%s)').format(sql.Identifier(state['schema'])),(digest('session',employee['token']),op,Jsonb({**value,'csrf_hash':digest('csrf',employee['csrf'])})))).fetchone())[0]
                    if result.get('status') != 'ok':
                        raise ValueError('Policy '+op+':'+result.get('status','unknown'))
                    return result
                command = lambda version,**kw:dict(package_id=package_id,package_version=1,key=str(uuid4()),expected_version=version,**kw)
                await call('draft',command(0,canonical=canonical.decode(),digest=package_digest))
                await call('prepare',command(1))
                request = command(2)
                intent = await call('dispatch',request)
                body = {k:v for k,v in content.items() if k not in ('tenant_id','package_id','package_version')}
                body['digest'] = package_digest
                package = Package(tenant,package_id,1,canonical_body(body))
                now = int(time.time())
                trip, item = baseline.get('seed',{}).get('trip_id',str(uuid4())), baseline.get('seed',{}).get('item_id',str(uuid4()))
                await reference('INSERT INTO {s}.tenant_registry VALUES(%s,%s,true) ON CONFLICT DO NOTHING',(tenant,hashlib.sha256(tenant.encode()).hexdigest()))
                await reference("INSERT INTO {s}.trips VALUES(%s,%s,%s,%s,%s,'Perjalanan kantor','completed')",(tenant,trip,actor,day-timedelta(days=2),day-timedelta(days=1)))
                await reference("INSERT INTO {s}.trip_expense_items VALUES(%s,%s,%s,%s,%s,'travel',12500,'SGD')",(tenant,item,trip,actor,day-timedelta(days=1)))
                await reference('INSERT INTO {s}.service_policy_packages VALUES(%s,%s,1,%s,1,%s,%s,%s,NULL,%s,%s,%s)',(tenant,package_id,package.digest,Jsonb(body['rules']),Jsonb(body['document_versions']),body['valid_trip_end_from'],body['timezone'],package.canonical.decode(),now))
                key = secrets.token_bytes(32)
                await platform("INSERT INTO {s}.policy_receiver_keys(key_id,key_hash,not_before,not_after) VALUES('demo',%s,clock_timestamp()-interval '1 minute',clock_timestamp()+interval '90 days')",(key.hex(),))
                ack = dict(package_id=package_id,package_version=1,digest=package_digest,received_at=now,state='received')
                material = dict(tenant_id=tenant,actor_id=actor,package_id=package_id,package_version=1,key=request['key'],operation_id=intent['operation_id'],expected_version=2,ack=ack)
                await call('ack',{**request,'ack':ack,'settlement':{'key_id':'demo','proof':hmac.new(key,encoded(material),hashlib.sha256).hexdigest()}})
                await call('activate',command(3))
                progress.update(configured=True,trip_id=trip,item_id=item,policy_id=package_id)
                save()
    finally:
        await db.close()
    print('Policy, scanned receipt, trip and approval route ready')


if __name__=='__main__':
    logging.disable(logging.CRITICAL)
    try:
        with asyncio.Runner(loop_factory=database_loop_factory) as runner:
            runner.run(main())
    except Exception as error:
        import traceback
        detail=error
        for _ in range(8):
            if detail.__context__ is None:break
            detail=detail.__context__
        print(json.dumps({'error_type':type(error).__name__, 'reason':str(error) if type(error) is ValueError else None,
            'sqlstate':getattr(detail,'sqlstate',None), 'sql_message':getattr(getattr(detail,'diag',None),'message_primary',None),
            'frames':[{'function':x.name,'line':x.lineno} for x in traceback.extract_tb(detail.__traceback__)[-3:]]}))
        raise SystemExit(1) from None
