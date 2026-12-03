"""AWS-side expiry cleanup; its role can only target its own demo session."""
import os
import time
import boto3
from botocore.exceptions import ClientError


def handler(event, context):
    expires=int(os.environ.get('EXPIRES','0'))
    if not event.get('teardown') and (expires==0 or time.time()<expires):
        return {'status': 'waiting'}
    name = os.environ['DEMO_STACK']
    cf = boto3.client('cloudformation')
    eks = boto3.client('eks')
    ec2 = boto3.client('ec2')
    # Remove the temporary reference to CloudFront's service-owned group before
    # its VPC origin is deleted. Other ingress rules and other runs are untouched.
    groups=ec2.describe_security_groups(Filters=[{'Name':'tag:DemoRun','Values':[name]}])['SecurityGroups']
    for group in groups:
        for rule in group.get('IpPermissions',[]):
            if rule.get('FromPort')==80 and rule.get('ToPort')==80 and rule.get('IpProtocol')=='tcp':
                for pair in rule.get('UserIdGroupPairs',[]):
                    try:ec2.revoke_security_group_ingress(GroupId=group['GroupId'],IpPermissions=[{'IpProtocol':'tcp','FromPort':80,'ToPort':80,'UserIdGroupPairs':[{'GroupId':pair['GroupId']}]}])
                    except ClientError as error:
                        if error.response['Error']['Code']!='InvalidPermission.NotFound':raise
    try:
        eks.delete_nodegroup(clusterName=name, nodegroupName='demo')
    except ClientError as error:
        if error.response['Error']['Code'] not in ('ResourceNotFoundException', 'ResourceInUseException'):
            raise
    s3 = boto3.client('s3')
    try:
        for page in s3.get_paginator('list_object_versions').paginate(Bucket=name+'-files'):
            objects = [{'Key': x['Key'], 'VersionId': x['VersionId']} for kind in ('Versions', 'DeleteMarkers') for x in page.get(kind, [])]
            if objects:
                s3.delete_objects(Bucket=name+'-files', Delete={'Objects': objects, 'Quiet': True})
    except ClientError as error:
        if error.response['Error']['Code'] not in ('NoSuchBucket', '404'):
            raise
    try:
        stack = cf.describe_stacks(StackName=name)['Stacks'][0]
        if stack['StackStatus'] != 'DELETE_IN_PROGRESS':
            cf.delete_stack(StackName=name)
        return {'status': 'deleting'}
    except ClientError as error:
        if error.response['Error']['Code'] != 'ValidationError' or 'does not exist' not in error.response['Error']['Message']:
            raise
    # The operator removes this control stack after the application stack is
    # gone, so its CloudFormation execution role remains available throughout.
    return {'status': 'cleaned'}


def control_template(name, account, expires):
    sub = lambda x: {'Fn::Sub': x}
    template={'AWSTemplateFormatVersion': '2010-09-09', 'Resources': {
        'ExecutionRole': {'Type': 'AWS::IAM::Role', 'Properties': {
            'AssumeRolePolicyDocument': {'Version': '2012-10-17', 'Statement': [{'Effect': 'Allow', 'Principal': {'Service': 'cloudformation.amazonaws.com'}, 'Action': 'sts:AssumeRole'}]},
            'ManagedPolicyArns': ['arn:aws:iam::aws:policy/AdministratorAccess']}},
        'WatchdogRole': {'Type': 'AWS::IAM::Role', 'Properties': {
            'AssumeRolePolicyDocument': {'Version': '2012-10-17', 'Statement': [{'Effect': 'Allow', 'Principal': {'Service': 'lambda.amazonaws.com'}, 'Action': 'sts:AssumeRole'}]},
            'Policies': [{'PolicyName': 'session-cleanup', 'PolicyDocument': {'Version': '2012-10-17', 'Statement': [
                {'Effect': 'Allow', 'Action': ['cloudformation:DescribeStacks', 'cloudformation:DeleteStack'], 'Resource': [sub('arn:aws:cloudformation:${AWS::Region}:${AWS::AccountId}:stack/'+name+'/*'), sub('arn:aws:cloudformation:${AWS::Region}:${AWS::AccountId}:stack/'+name+'-control/*')]},
                {'Effect': 'Allow', 'Action': ['eks:DeleteNodegroup'], 'Resource': sub('arn:aws:eks:${AWS::Region}:${AWS::AccountId}:nodegroup/'+name+'/demo/*')},
                {'Effect': 'Allow', 'Action': ['ec2:DescribeSecurityGroups'], 'Resource': '*'},
                {'Effect': 'Allow', 'Action': ['ec2:RevokeSecurityGroupIngress'], 'Resource': sub('arn:aws:ec2:${AWS::Region}:${AWS::AccountId}:security-group/*'), 'Condition': {'StringEquals': {'aws:ResourceTag/DemoRun': name}}},
                {'Effect': 'Allow', 'Action': ['s3:ListBucketVersions'], 'Resource': 'arn:aws:s3:::'+name+'-files'},
                {'Effect': 'Allow', 'Action': ['s3:DeleteObjectVersion'], 'Resource': 'arn:aws:s3:::'+name+'-files/*'}]}}]}},
        'Watchdog': {'Type': 'AWS::Lambda::Function', 'Properties': {'FunctionName': name+'-watchdog', 'Runtime': 'python3.13', 'Handler': 'index.handler', 'Timeout': 120,
            'Role': {'Fn::GetAtt': ['WatchdogRole', 'Arn']}, 'Code': {'ZipFile': Path(__file__).read_text().split('\n\ndef control_template')[0]},
            'Environment': {'Variables': {'DEMO_STACK': name, 'CONTROL_STACK': name+'-control', 'EXPIRES': str(expires)}}}},
        'Rule': {'Type': 'AWS::Events::Rule', 'Properties': {'ScheduleExpression': 'rate(5 minutes)', 'State': 'ENABLED', 'Targets': [{'Id': 'expiry', 'Arn': {'Fn::GetAtt': ['Watchdog', 'Arn']}}]}},
        'Invoke': {'Type': 'AWS::Lambda::Permission', 'Properties': {'Action': 'lambda:InvokeFunction', 'FunctionName': {'Ref': 'Watchdog'}, 'Principal': 'events.amazonaws.com', 'SourceArn': {'Fn::GetAtt': ['Rule', 'Arn']}}}
    }, 'Outputs': {'ExecutionRole': {'Value': {'Fn::GetAtt': ['ExecutionRole', 'Arn']}}}}
    if not expires:
        del template['Resources']['Rule']
        del template['Resources']['Invoke']
    return template


from pathlib import Path
