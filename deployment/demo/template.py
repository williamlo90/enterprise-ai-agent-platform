"""Render a disposable, single-node interview environment. No AWS calls."""
import argparse
import json
from pathlib import Path


def template():
    resources = {}
    ref = lambda name: {'Ref': name}
    att = lambda name, field: {'Fn::GetAtt': [name, field]}
    sub = lambda value: {'Fn::Sub': value}
    tags = [{'Key': 'Project', 'Value': 'EnterpriseAI'}, {'Key': 'DemoRun', 'Value': ref('RunName')}]

    def add(name, kind, **properties):
        resources[name] = {'Type': 'AWS::' + kind, 'Properties': properties}
        return ref(name)

    def role(name, service, policies=None, statements=None):
        p = dict(AssumeRolePolicyDocument={'Version': '2012-10-17', 'Statement': [
            {'Effect': 'Allow', 'Principal': {'Service': service}, 'Action': ['sts:AssumeRole'] +
             (['sts:TagSession'] if service == 'pods.eks.amazonaws.com' else [])}]}, Tags=tags)
        if policies:
            p['ManagedPolicyArns'] = [sub('arn:${AWS::Partition}:iam::aws:policy/' + x) for x in policies]
        if statements:
            p['Policies'] = [{'PolicyName': 'demo-access', 'PolicyDocument': {'Version': '2012-10-17', 'Statement': statements}}]
        add(name, 'IAM::Role', **p)
        return att(name, 'Arn')

    vpc = add('Vpc', 'EC2::VPC', CidrBlock='10.84.0.0/16', EnableDnsHostnames=True, EnableDnsSupport=True, Tags=tags)
    igw = add('InternetGateway', 'EC2::InternetGateway', Tags=tags)
    add('InternetAttachment', 'EC2::VPCGatewayAttachment', VpcId=vpc, InternetGatewayId=igw)
    rt = add('Routes', 'EC2::RouteTable', VpcId=vpc, Tags=tags)
    add('InternetRoute', 'EC2::Route', RouteTableId=rt, DestinationCidrBlock='0.0.0.0/0', GatewayId=igw)
    resources['InternetRoute']['DependsOn'] = 'InternetAttachment'
    subnets = []
    for i in (0, 1):
        s = add('Subnet' + str(i), 'EC2::Subnet', VpcId=vpc, CidrBlock=f'10.84.{i}.0/24',
                AvailabilityZone={'Fn::Select': [i, {'Fn::GetAZs': ''}]}, MapPublicIpOnLaunch=True, Tags=tags)
        add('SubnetRoute' + str(i), 'EC2::SubnetRouteTableAssociation', SubnetId=s, RouteTableId=rt)
        subnets.append(s)
    cluster_role = role('ClusterRole', 'eks.amazonaws.com', ['AmazonEKSClusterPolicy'])
    node_role = role('NodeRole', 'ec2.amazonaws.com', ['AmazonEKSWorkerNodePolicy', 'AmazonEC2ContainerRegistryPullOnly', 'AmazonEKS_CNI_Policy'])
    add('Cluster', 'EKS::Cluster', Name=ref('RunName'), Version=ref('KubernetesVersion'), RoleArn=cluster_role,
        AccessConfig={'AuthenticationMode': 'API_AND_CONFIG_MAP', 'BootstrapClusterCreatorAdminPermissions': True},
        ResourcesVpcConfig={'SubnetIds': subnets, 'EndpointPrivateAccess': True, 'EndpointPublicAccess': True, 'PublicAccessCidrs': [ref('OperatorCidr')]},
        UpgradePolicy={'SupportType': 'STANDARD'}, DeletionProtection=False, Tags=tags)
    nlbsg = add('OriginSecurityGroup', 'EC2::SecurityGroup', GroupDescription='CloudFront private origin', VpcId=vpc, Tags=tags)
    nodesg = add('NodeSecurityGroup', 'EC2::SecurityGroup', GroupDescription='NLB to web node port only', VpcId=vpc, Tags=tags,
                 SecurityGroupIngress=[{'IpProtocol': 'tcp', 'FromPort': 32080, 'ToPort': 32080, 'SourceSecurityGroupId': nlbsg}])
    add('LaunchTemplate', 'EC2::LaunchTemplate', LaunchTemplateData={
        'MetadataOptions': {'HttpTokens': 'required', 'HttpPutResponseHopLimit': 1},
        'SecurityGroupIds': [att('Cluster', 'ClusterSecurityGroupId'), nodesg],
        'BlockDeviceMappings': [{'DeviceName': '/dev/xvda', 'Ebs': {'VolumeSize': 30, 'VolumeType': 'gp3', 'Encrypted': True, 'DeleteOnTermination': True}}],
        'UserData': {'Fn::Base64': 'MIME-Version: 1.0\nContent-Type: multipart/mixed; boundary="NODE"\n\n--NODE\nContent-Type: application/node.eks.aws\n\napiVersion: node.eks.aws/v1alpha1\nkind: NodeConfig\nspec:\n  kubelet:\n    config:\n      podPidsLimit: 32\n--NODE--\n'}})
    add('NodeGroup', 'EKS::Nodegroup', ClusterName=ref('Cluster'), NodegroupName='demo', NodeRole=node_role,
        Subnets=subnets, AmiType='AL2023_x86_64_STANDARD', InstanceTypes=['t3.xlarge'], CapacityType='ON_DEMAND',
        ScalingConfig={'MinSize': 0, 'MaxSize': 1, 'DesiredSize': 1},
        LaunchTemplate={'Id': ref('LaunchTemplate'), 'Version': att('LaunchTemplate', 'LatestVersionNumber')}, Tags={'DemoRun': ref('RunName')})
    resources['NodeGroup']['DependsOn'] = ['InternetRoute', 'SubnetRoute0', 'SubnetRoute1']
    for name in ['vpc-cni', 'kube-proxy', 'coredns', 'eks-pod-identity-agent']:
        p = {'ClusterName': ref('Cluster'), 'AddonName': name, 'ResolveConflicts': 'OVERWRITE', 'Tags': tags}
        if name == 'vpc-cni':
            p['ConfigurationValues'] = '{"enableNetworkPolicy":"true"}'
        key = 'Addon' + name.replace('-', '').title()
        add(key, 'EKS::Addon', **p)
        resources[key]['DependsOn'] = 'NodeGroup'
    nlb = add('OriginLoadBalancer', 'ElasticLoadBalancingV2::LoadBalancer', Type='network', Scheme='internal',
              Subnets=subnets, SecurityGroups=[nlbsg], EnforceSecurityGroupInboundRulesOnPrivateLinkTraffic='on', Tags=tags)
    target = add('WebTargets', 'ElasticLoadBalancingV2::TargetGroup', VpcId=vpc, Protocol='TCP', Port=32080,
                 TargetType='instance', HealthCheckProtocol='HTTP', HealthCheckPort='32080', HealthCheckPath='/healthz', Tags=tags)
    add('WebListener', 'ElasticLoadBalancingV2::Listener', LoadBalancerArn=nlb, Protocol='TCP', Port=80,
        DefaultActions=[{'Type': 'forward', 'TargetGroupArn': target}])
    add('VpcOrigin', 'CloudFront::VpcOrigin', VpcOriginEndpointConfig={'Name': ref('RunName'), 'Arn': nlb,
        'HTTPPort': 80, 'HTTPSPort': 443, 'OriginProtocolPolicy': 'http-only'})
    resources['VpcOrigin']['DependsOn'] = ['WebListener', 'InternetAttachment']
    add('OriginIngress', 'EC2::SecurityGroupIngress', GroupId=nlbsg, IpProtocol='tcp', FromPort=80, ToPort=80, SourcePrefixListId=ref('CloudFrontPrefixList'))
    add('Edge', 'CloudFront::Distribution', DistributionConfig={'Enabled': True, 'Comment': ref('RunName'), 'HttpVersion': 'http2',
        'PriceClass': 'PriceClass_200', 'ViewerCertificate': {'CloudFrontDefaultCertificate': True},
        'Origins': [{'Id': 'web', 'DomainName': att('OriginLoadBalancer', 'DNSName'), 'VpcOriginConfig': {'VpcOriginId': ref('VpcOrigin')}}],
        'DefaultCacheBehavior': {'TargetOriginId': 'web', 'ViewerProtocolPolicy': 'redirect-to-https',
            'AllowedMethods': ['GET', 'HEAD', 'OPTIONS', 'PUT', 'POST', 'PATCH', 'DELETE'], 'CachedMethods': ['GET', 'HEAD'],
            'CachePolicyId': ref('DisabledCachePolicy'), 'OriginRequestPolicyId': ref('AllViewerPolicy'), 'Compress': True}}, Tags=tags)
    pool = add('UserPool', 'Cognito::UserPool', UserPoolName=ref('RunName'), UsernameAttributes=['email'],
        Policies={'PasswordPolicy': {'MinimumLength': 14, 'RequireUppercase': True, 'RequireLowercase': True, 'RequireNumbers': True, 'RequireSymbols': True}},
        AdminCreateUserConfig={'AllowAdminCreateUserOnly': True}, UserPoolTags={'DemoRun': ref('RunName')})
    add('UserPoolDomain', 'Cognito::UserPoolDomain', Domain=ref('RunName'), UserPoolId=pool)
    add('UserPoolClient', 'Cognito::UserPoolClient', UserPoolId=pool, GenerateSecret=True, SupportedIdentityProviders=['COGNITO'],
        AllowedOAuthFlowsUserPoolClient=True, AllowedOAuthFlows=['code'], AllowedOAuthScopes=['openid', 'email', 'profile'],
        CallbackURLs=[sub('https://${Edge.DomainName}/api/v1/auth/callback')], PreventUserExistenceErrors='ENABLED')
    bucket = add('Files', 'S3::Bucket', BucketName=sub('${RunName}-files'), VersioningConfiguration={'Status': 'Enabled'},
        BucketEncryption={'ServerSideEncryptionConfiguration': [{'ServerSideEncryptionByDefault': {'SSEAlgorithm': 'AES256'}}]},
        PublicAccessBlockConfiguration={'BlockPublicAcls': True, 'BlockPublicPolicy': True, 'IgnorePublicAcls': True, 'RestrictPublicBuckets': True}, Tags=tags)
    # Reuse the existing clean-only quarantine contract and GuardDuty role.
    scan = json.loads((Path(__file__).resolve().parents[2] / 'infra/aws/files_canary.json').read_text())['Resources']
    for key in ['ScanRole', 'BucketPolicy', 'MalwarePlan']:
        resources[key] = json.loads(json.dumps(scan[key]).replace('"Ref": "Bucket"', '"Ref": "Files"').replace('["Bucket",', '["Files",').replace('${Bucket.', '${Files.'))
    resources['Files']['Properties']['NotificationConfiguration'] = {'EventBridgeConfiguration': {'EventBridgeEnabled': True}}
    s3actions = [{'Effect': 'Allow', 'Action': ['s3:GetBucketVersioning', 's3:GetBucketLocation', 's3:ListBucket', 's3:ListBucketVersions'], 'Resource': att('Files', 'Arn')},
                 {'Effect': 'Allow', 'Action': ['s3:PutObject', 's3:GetObjectVersion', 's3:GetObjectVersionTagging', 's3:DeleteObjectVersion'], 'Resource': sub('${Files.Arn}/*')}]
    for name in ['platform', 'worker', 'reference']:
        statements = list(s3actions) if name != 'reference' else []
        if name == 'worker':
            statements.append({'Effect': 'Allow', 'Action': ['bedrock:InvokeModel', 'bedrock:GetInferenceProfile', 'bedrock:GetAccountDataRetention', 'bedrock:GetModelInvocationLoggingConfiguration'], 'Resource': '*'})
        arn = role(name.title() + 'Role', 'pods.eks.amazonaws.com', statements=statements)
        add(name.title() + 'Identity', 'EKS::PodIdentityAssociation', ClusterName=ref('Cluster'), Namespace='enterprise-ai', ServiceAccount=name, RoleArn=arn)
    for component in ['api', 'reference', 'worker', 'web', 'parser']:
        add(component.title() + 'Repository', 'ECR::Repository', RepositoryName=sub('${RunName}/eai-' + component), EmptyOnDelete=True,
            ImageTagMutability='IMMUTABLE', Tags=tags)
    return {'AWSTemplateFormatVersion': '2010-09-09', 'Description': 'Disposable Enterprise AI interview session',
        'Parameters': {'RunName': {'Type': 'String', 'AllowedPattern': 'eai-demo-[a-z0-9-]{8,24}'},
                       'OperatorCidr': {'Type': 'String'}, 'KubernetesVersion': {'Type': 'String'},
                       'CloudFrontPrefixList': {'Type': 'String'}, 'DisabledCachePolicy': {'Type': 'String'}, 'AllViewerPolicy': {'Type': 'String'}},
        'Resources': resources,
        'Outputs': {'Cluster': {'Value': ref('Cluster')}, 'WebOrigin': {'Value': sub('https://${Edge.DomainName}')},
                    'UserPool': {'Value': pool}, 'UserPoolClient': {'Value': ref('UserPoolClient')}, 'Bucket': {'Value': bucket},
                    'WebTargets': {'Value': target}, **{n.title() + 'Role': {'Value': att(n.title() + 'Role', 'Arn')} for n in ['platform', 'worker', 'reference']}}}


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out', type=Path, required=True)
    a = p.parse_args()
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(template(), indent=2) + '\n', encoding='utf-8')
