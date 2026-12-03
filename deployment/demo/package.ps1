param([switch]$Build)
$ErrorActionPreference = 'Stop'
$taskRepo = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
Push-Location -LiteralPath $taskRepo
try {
    $taskState = Get-Content -LiteralPath 'local/aws-demo/session.json' -Raw | ConvertFrom-Json
    $taskRegistry = "$($taskState.account).dkr.ecr.$($taskState.region).amazonaws.com"
    aws ecr get-login-password --region $taskState.region | docker login --username AWS --password-stdin $taskRegistry
    if ($LASTEXITCODE -ne 0) { throw 'Registry login failed' }
    foreach ($component in @('api','reference','worker','web','parser')) {
        if ($Build) {
            if ($component -eq 'parser') { docker build -t "eai-demo-${component}:interview" scripts/spikes/storage }
            else { docker build --build-arg "KUBECTL_VERSION=v$($taskState.parameters.KubernetesVersion).0" -f "deployment/Dockerfile.$component" -t "eai-demo-${component}:interview" . }
            if ($LASTEXITCODE -ne 0) { throw "Build failed: $component" }
        }
        $taskImage = "$taskRegistry/$($taskState.name)/eai-${component}:interview"
        docker tag "eai-demo-${component}:interview" $taskImage
        if ($LASTEXITCODE -ne 0) { throw "Local image is missing: $component; use -Build first" }
        docker push $taskImage
        if ($LASTEXITCODE -ne 0) { throw "Upload failed: $component" }
    }
} finally { Pop-Location }
