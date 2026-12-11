# Use only after approving and provisioning a named disposable PG16 as in the runbook.
param(
    [Parameter(Mandatory)]
    [ValidatePattern('^itprov-pg16-[a-z0-9][a-z0-9-]+$')]
    [string]$Project,

    [Parameter(Mandatory)]
    [string]$TestEnvFile,

    [switch]$NoCache,
    [switch]$KeepVolumes
)

$ErrorActionPreference = 'Stop'
$composeArgs = @(
    '--env-file', (Resolve-Path -LiteralPath $TestEnvFile).Path,
    '-p', $Project,
    '-f', (Join-Path $PSScriptRoot 'compose.yaml'),
    '--profile', 'test'
)

$json = docker compose @composeArgs config --format json
if ($LASTEXITCODE -ne 0) { throw 'Compose config failed' }
$config = $json | ConvertFrom-Json
$testEnv = $config.services.'itprovision-tests'.environment
if ($config.name -cne $Project -or
    $config.services.postgres.environment.POSTGRES_DB -cne 'itprovision_test' -or
    $testEnv.ITPROVISION_DB_PURPOSE -cne 'integration' -or
    $testEnv.ITPROVISION_DB_CLUSTER_ID -notmatch '^[1-9][0-9]{0,19}$' -or
    $config.services.postgres.ports -or
    $config.volumes.'itprovision-postgres'.external -or
    $config.volumes.'itprovision-postgres'.name -cne ("${Project}_itprovision-postgres") -or
    $config.networks.'itprovision-internal'.external -or
    $config.networks.'itprovision-internal'.name -cne ("${Project}_itprovision-internal")) {
    throw 'Unsafe test target. Review the PG16 runbook.'
}

$buildArgs = @('build')
if ($NoCache) { $buildArgs += '--no-cache' }
docker compose @composeArgs @buildArgs itprovision-tests
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose @composeArgs run --rm itprovision-tests
$testExitCode = $LASTEXITCODE
# KeepVolumes is accepted for callers of the old script. Cleanup is always separate.
exit $testExitCode
