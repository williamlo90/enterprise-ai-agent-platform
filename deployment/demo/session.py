"""Start, inspect, or tear down one owned AWS interview session."""
import argparse
import json
import secrets
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path
from urllib.request import urlopen
import boto3
from template import template
from watchdog import control_template

ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT/'local/aws-demo/session.json'
REGION = 'ap-southeast-1'


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=['prepare', 'up', 'status', 'down'])
    p.add_argument('--keep-running', action='store_true', help='Disable scheduled teardown; stop only with down.')
    a = p.parse_args()
    aws = boto3.Session(region_name=REGION)
    cf = aws.client('cloudformation')
    if a.action == 'prepare':
        if STATE.exists():
            raise SystemExit('Session state already exists; inspect it before starting another session.')
        account = aws.client('sts').get_caller_identity()['Account']
        name = 'eai-demo-'+datetime.now(ZoneInfo('Asia/Jakarta')).strftime('%Y%m%d')+'-'+secrets.token_hex(3)
        version = aws.client('eks').describe_cluster_versions(defaultOnly=True)['clusterVersions'][0]['clusterVersion']
        prefix = aws.client('ec2').describe_managed_prefix_lists(Filters=[{'Name': 'prefix-list-name', 'Values': ['com.amazonaws.global.cloudfront.origin-facing']}])['PrefixLists'][0]['PrefixListId']
        cache = next(x['CachePolicy']['Id'] for x in aws.client('cloudfront').list_cache_policies(Type='managed')['CachePolicyList']['Items'] if x['CachePolicy']['CachePolicyConfig']['Name'] == 'Managed-CachingDisabled')
        viewer = next(x['OriginRequestPolicy']['Id'] for x in aws.client('cloudfront').list_origin_request_policies(Type='managed')['OriginRequestPolicyList']['Items'] if x['OriginRequestPolicy']['OriginRequestPolicyConfig']['Name'] == 'Managed-AllViewer')
        with urlopen('https://checkip.amazonaws.com', timeout=15) as response:
            cidr = response.read().decode().strip()+'/32'
        values = {'RunName': name, 'KubernetesVersion': version, 'OperatorCidr': cidr, 'CloudFrontPrefixList': prefix, 'DisabledCachePolicy': cache, 'AllViewerPolicy': viewer}
        state = dict(name=name, account=account, region=REGION, parameters=values,
            budget_usd=None if a.keep_running else 3, max_runtime_minutes=None if a.keep_running else 90,
            scenario_date=datetime.now(ZoneInfo('Asia/Jakarta')).date().isoformat())
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(state, indent=2))
        (STATE.parent/'stack.json').write_text(json.dumps(template()))
        print(json.dumps({'status': 'prepared', 'name': name, 'version': version}))
        return
    state = json.loads(STATE.read_text())
    if aws.client('sts').get_caller_identity()['Account'] != state['account']:
        raise SystemExit('AWS account differs from the prepared session')
    name = state['name']
    if a.action == 'up':
        if state.get('started'):
            raise SystemExit('This session has already been started')
        state['started'] = int(time.time())
        minutes=state.get('max_runtime_minutes',90)
        state['expires'] = state['started']+minutes*60 if minutes is not None else 0
        STATE.write_text(json.dumps(state, indent=2))
        control = control_template(name, state['account'], state['expires'])
        result = cf.create_stack(StackName=name+'-control', TemplateBody=json.dumps(control), Capabilities=['CAPABILITY_IAM'],
            Tags=[{'Key': 'DemoRun', 'Value': name}])
        state['control_stack_id'] = result['StackId']
        STATE.write_text(json.dumps(state, indent=2))
        cf.get_waiter('stack_create_complete').wait(StackName=name+'-control', WaiterConfig={'Delay': 5, 'MaxAttempts': 60})
        role = cf.describe_stacks(StackName=name+'-control')['Stacks'][0]['Outputs'][0]['OutputValue']
        result = cf.create_stack(StackName=name, RoleARN=role, TemplateBody=(STATE.parent/'stack.json').read_text(),
            Parameters=[{'ParameterKey': k, 'ParameterValue': v} for k, v in state['parameters'].items()], Capabilities=['CAPABILITY_IAM'],
            TimeoutInMinutes=40, Tags=[{'Key': 'DemoRun', 'Value': name}])
        state['stack_id'] = result['StackId']
        STATE.write_text(json.dumps(state, indent=2))
        print(json.dumps({'status': 'creating', 'name': name, 'expires_epoch': state['expires'], 'stack_id': result['StackId']}))
    elif a.action == 'status':
        stack = cf.describe_stacks(StackName=name)['Stacks'][0]
        print(json.dumps({'status': stack['StackStatus'], 'outputs': {x['OutputKey']: x['OutputValue'] for x in stack.get('Outputs', [])}}))
    else:
        result = aws.client('lambda').invoke(FunctionName=name+'-watchdog', InvocationType='RequestResponse', Payload=b'{"teardown":true}')
        print(result['Payload'].read().decode())


if __name__ == '__main__':
    main()
