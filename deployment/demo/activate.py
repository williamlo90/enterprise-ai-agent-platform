"""Apply the built release to its owned interview cluster."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path
import boto3
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'deployment'))
from render import render


def run(*args):
    result = subprocess.run(args, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if result.returncode:
        raise RuntimeError('Operator command failed: '+args[0])


def main():
    out = ROOT/'local/aws-demo'
    s = json.loads((out/'session.json').read_text())
    d = json.loads((out/'database.json').read_text())
    aws = boto3.Session(region_name=s['region'])
    eks = aws.client('eks')
    if eks.describe_nodegroup(clusterName=s['name'], nodegroupName='demo')['nodegroup']['status'] != 'ACTIVE':
        raise ValueError('Node is not ready yet')
    principal = aws.client('sts').get_caller_identity()['Arn']
    try:
        eks.create_access_entry(clusterName=s['name'], principalArn=principal, type='STANDARD')
    except eks.exceptions.ResourceInUseException:
        pass
    eks.associate_access_policy(clusterName=s['name'], principalArn=principal, policyArn='arn:aws:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy', accessScope={'type':'cluster'})
    run('aws', 'eks', 'update-kubeconfig', '--region', s['region'], '--name', s['name'], '--kubeconfig', str(out/'kubeconfig'))
    # Keep the CNI within this node's intentionally small process budget.
    run('kubectl','--kubeconfig',str(out/'kubeconfig'),'-n','kube-system','set','env','daemonset/aws-node','GOMAXPROCS=1')
    ecr = aws.client('ecr')
    source = hashlib.sha1()
    for folder in ['backend/src','reference_service/src','deployment']:
        for path in sorted((ROOT/folder).rglob('*')):
            if path.is_file() and path.suffix in ('.py','.conf'):
                source.update(path.relative_to(ROOT).as_posix().encode()+path.read_bytes())
    parser = None
    images = []
    for component in ['api','reference','worker','web','parser']:
        repo = s['name']+'/eai-'+component
        image = ecr.batch_get_image(repositoryName=repo, imageIds=[{'imageTag':s.get('image_tags',{}).get(component,'interview')}])['images'][0]
        source.update(image['imageId']['imageDigest'].encode())
        images.append((repo,image))
        if component == 'parser':
            parser = image['imageId']['imageDigest']
    # Image content participates in release identity, including frontend-only updates.
    tag = source.hexdigest()
    for repo,image in images:
        try:
            ecr.put_image(repositoryName=repo, imageTag=tag, imageManifest=image['imageManifest'])
        except ecr.exceptions.ImageAlreadyExistsException:
            pass
    cf = aws.client('cloudformation')
    resources = {x['LogicalResourceId']:x.get('PhysicalResourceId') for x in cf.list_stack_resources(StackName=s['name'])['StackResourceSummaries']}
    ec2 = aws.client('ec2')
    groups = ec2.describe_security_groups(Filters=[{'Name':'vpc-id','Values':[resources['Vpc']]},{'Name':'group-name','Values':['CloudFront-VPCOrigins-Service-SG']}])['SecurityGroups']
    if len(groups)!=1:
        raise ValueError('CloudFront service security group is not ready')
    try:
        ec2.authorize_security_group_ingress(GroupId=resources['OriginSecurityGroup'], IpPermissions=[{'IpProtocol':'tcp','FromPort':80,'ToPort':80,'UserIdGroupPairs':[{'GroupId':groups[0]['GroupId']}]}])
    except ec2.exceptions.ClientError as error:
        if error.response['Error']['Code']!='InvalidPermission.Duplicate':raise
    registry = s['account']+'.dkr.ecr.'+s['region']+'.amazonaws.com/'+s['name']
    config = dict(account_id=s['account'], region=s['region'], cluster=s['name'], namespace='enterprise-ai', registry=registry,
        image_tag=tag, parser_image=registry+'/eai-parser@'+parser, replicas=1, worker_replicas=1, edge_mode='cloudfront-vpc', identity_mode='pod-identity', public_origin=d['origin'])
    for name in ['platform','reference','worker']:
        config[name+'_role_arn'] = 'arn:aws:iam::'+s['account']+':role/'+resources[name.title()+'Role']
    manifest = render(config)
    if not (out/'tls/tls-manifest.json').exists():
        run(sys.executable, 'deployment/private_tls.py', '--out', str(out/'tls'), '--days', '90')
    private = json.loads((out/'secrets.json').read_text())['items']+json.loads((out/'tls/tls-manifest.json').read_text())['items']
    manifest['items'][2:2] = private
    (out/'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    (out/'target.json').write_text(json.dumps(config, indent=2), encoding='utf-8')
    run('kubectl','--kubeconfig',str(out/'kubeconfig'),'apply','-f',str(out/'manifest.json'))
    instances = aws.client('ec2').describe_instances(Filters=[{'Name':'tag:eks:cluster-name','Values':[s['name']]},{'Name':'instance-state-name','Values':['running']}])
    targets = [{'Id':i['InstanceId'], 'Port':32080} for r in instances['Reservations'] for i in r['Instances']]
    if not targets:
        raise ValueError('No owned node instance found')
    aws.client('elbv2').register_targets(TargetGroupArn=resources['WebTargets'], Targets=targets)
    print('Release applied; waiting for application readiness')


if __name__ == '__main__':
    main()
