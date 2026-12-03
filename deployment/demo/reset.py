"""Restore this demo's clean starting dataset while keeping its URL and accounts."""
import argparse
import asyncio
import json
import logging
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
import boto3

ROOT=Path(__file__).resolve().parents[2]
OUT=ROOT/'local/aws-demo'
sys.path.insert(0,str(ROOT/'backend/src'))
from psycopg import sql
from enterprise_ai_platform.config import load_settings,DatabaseProbeSettings
from enterprise_ai_platform.composition import database_loop_factory
from enterprise_ai_platform.infrastructure.database.connection import direct_connection,parse_target


def read(name):
    return json.loads((OUT/name).read_text(encoding='utf-8'))


def command(*args):
    result=subprocess.run(args,cwd=ROOT,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    if result.returncode:raise RuntimeError('Demo operator step failed: '+Path(args[1] if len(args)>1 and args[1].endswith('.py') else args[0]).name)


async def check_clean():
    state=read('database.json')
    cfg=load_settings(ROOT/'.env',require_file=True,settings_type=DatabaseProbeSettings)
    target=parse_target(cfg.database_direct_url.get_secret_value(),direct=True)
    counts={}
    async with direct_connection(target) as connection:
        for table in ('conversations','drafts','runs','actions'):
            counts[table]=(await (await connection.execute(sql.SQL('SELECT count(*) FROM {}.{}').format(sql.Identifier(state['schema']),sql.Identifier(table)))).fetchone())[0]
        counts['claims']=(await (await connection.execute(sql.SQL('SELECT count(*) FROM {}.claims').format(sql.Identifier(state['reference_schema'])))).fetchone())[0]
        counts['tenants']=(await (await connection.execute(sql.SQL('SELECT count(*) FROM {}.tenants').format(sql.Identifier(state['schema'])))).fetchone())[0]
        counts['documents']=(await (await connection.execute(sql.SQL('SELECT count(*) FROM {}.documents').format(sql.Identifier(state['schema'])))).fetchone())[0]
        counts['trips']=(await (await connection.execute(sql.SQL('SELECT count(*) FROM {}.trips').format(sql.Identifier(state['reference_schema'])))).fetchone())[0]
    if any(counts[x] for x in ('conversations','drafts','runs','actions','claims')) or any(counts[x]!=1 for x in ('tenants','documents','trips')):
        raise ValueError('Dataset is not in its clean starting state')
    (OUT/'clean-state.json').write_text(json.dumps({'checked_at':int(time.time()),'counts':counts},indent=2))
    return counts


def verify_clean():
    with asyncio.Runner(loop_factory=database_loop_factory) as runner:
        runner.run(check_clean())


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--capture',action='store_true')
    parser.add_argument('--check',action='store_true')
    args=parser.parse_args()
    session=read('session.json')
    name=session['name']
    if not re.fullmatch(r'eai-demo-[a-z0-9-]{8,24}',name):raise ValueError('Unknown demo scope')
    aws=boto3.Session(region_name=session['region'])
    if aws.client('sts').get_caller_identity()['Account']!=session['account']:raise ValueError('AWS account mismatch')
    if args.check:
        verify_clean();print('Demo data is clean: no conversations, drafts, actions or claims');return
    if args.capture:
        if (OUT/'baseline.json').exists():raise ValueError('A baseline already exists')
        verify_clean()
        state=read('database.json')
        baseline=dict(run=name,tenant=state['tenant'],scenario_date=session['scenario_date'],
            people=[{k:p[k] for k in ('person','member','label','email','password')} for p in state['people']],
            seed={k:read('seed.json')[k] for k in ('trip_id','item_id','policy_id')})
        (OUT/'baseline.json').write_text(json.dumps(baseline,indent=2),encoding='utf-8')
        print('Clean demo baseline saved');return
    baseline=read('baseline.json')
    if baseline['run']!=name:raise ValueError('Baseline belongs to another deployment')
    old=read('database.json')
    config=read('target.json')
    if config['cluster']!=name:raise ValueError('Kubernetes target mismatch')
    resources=aws.client('cloudformation').list_stack_resources(StackName=name)['StackResourceSummaries']
    bucket=next(x['PhysicalResourceId'] for x in resources if x['LogicalResourceId']=='Files')
    if bucket!=name+'-files':raise ValueError('Bucket ownership mismatch')
    backup=OUT/'reset-history'/str(time.time_ns())
    backup.mkdir(parents=True,exist_ok=False)
    for filename in ('database.json','seed.json','secrets.json','manifest.json','target.json','demo-access.txt'):
        if (OUT/filename).exists():shutil.copy2(OUT/filename,backup/filename)
    kube=str(OUT/'kubeconfig')
    print('Resetting demo data; the application will return automatically',flush=True)
    command('kubectl','--kubeconfig',kube,'-n','enterprise-ai','scale','deployment/platform','deployment/reference','deployment/worker','deployment/web','--replicas=0')
    command('kubectl','--kubeconfig',kube,'-n','enterprise-ai','wait','--for=delete','pod','--all','--timeout=180s')
    command(sys.executable,'deployment/demo/cleanup_database.py','--keep-vector')
    s3=aws.client('s3')
    for page in s3.get_paginator('list_object_versions').paginate(Bucket=bucket,Prefix='quarantine/'):
        objects=[{'Key':x['Key'],'VersionId':x['VersionId']} for kind in ('Versions','DeleteMarkers') for x in page.get(kind,[])]
        if objects:s3.delete_objects(Bucket=bucket,Delete={'Objects':objects,'Quiet':True})
    for filename in ('database.json','seed.json','secrets.json','manifest.json','clean-state.json','browser-progress.json'):
        (OUT/filename).unlink(missing_ok=True)
    command(sys.executable,'deployment/demo/bootstrap.py','database')
    fresh=read('database.json')
    if old.get('owned_vector'):
        fresh.update(owned_vector=True,extension_schema=old['extension_schema'])
        (OUT/'database.json').write_text(json.dumps(fresh,indent=2))
    command(sys.executable,'deployment/demo/bootstrap.py','configure')
    command(sys.executable,'deployment/demo/activate.py')
    for deployment in ('platform','reference','worker','web'):
        command('kubectl','--kubeconfig',kube,'-n','enterprise-ai','rollout','status','deployment/'+deployment,'--timeout=120s')
    command(sys.executable,'deployment/demo/seed.py')
    target=next(x['PhysicalResourceId'] for x in resources if x['LogicalResourceId']=='WebTargets')
    load_balancer=aws.client('elbv2')
    print('Waiting for web access to become ready',flush=True)
    for _ in range(48):
        targets=load_balancer.describe_target_health(TargetGroupArn=target)['TargetHealthDescriptions']
        if targets and all(x['TargetHealth']['State']=='healthy' for x in targets):break
        time.sleep(5)
    else:raise RuntimeError('Demo web health check did not become ready')
    verify_clean()
    print('Demo reset complete. The URL, accounts, trip and starting scenario are unchanged. Sign in again.',flush=True)


if __name__=='__main__':
    logging.disable(logging.CRITICAL)
    try:main()
    except Exception as error:
        print(json.dumps({'status':'held','error_type':type(error).__name__,**({'step':str(error)} if isinstance(error,RuntimeError) else {})}),flush=True)
        raise SystemExit(1) from None
