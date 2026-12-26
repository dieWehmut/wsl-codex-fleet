$ErrorActionPreference = 'Stop'
$oldEncoding = $OutputEncoding
try {
    $OutputEncoding = [Text.UTF8Encoding]::new($false)
    if ($MyInvocation.ExpectingInput) {
        $input | python -B (Join-Path $PSScriptRoot 'bridge.py') @args
    } else {
        python -B (Join-Path $PSScriptRoot 'bridge.py') @args
    }
    $status = $LASTEXITCODE
} finally {
    $OutputEncoding = $oldEncoding
}
exit $status
