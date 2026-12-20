$ErrorActionPreference = 'Continue'
$log = $env:OTA_LOG
function Escribir($mensaje) {
  try { "$(Get-Date -Format o) $mensaje" | Out-File -LiteralPath $log -Append -Encoding utf8 } catch { }
}
Escribir 'Inicio de actualizacion OTA'
try {
  Set-Content -LiteralPath $env:OTA_LISTO -Value 'listo' -Encoding ascii -ErrorAction Stop
} catch {
  Escribir "ERROR: no se pudo marcar el inicio del asistente."
  exit 1
}
$pidApp = 0
[void][int]::TryParse($env:OTA_PID, [ref]$pidApp)
$destinoExe = $env:OTA_DESTINO_EXE
$esperado = ($env:OTA_SHA256 + '').ToLowerInvariant()
$relanzar = $env:OTA_RELANZAR_EXE
$esPortable = $env:OTA_PARA_PORTABLE -eq '1'
$portableDestino = $env:OTA_PORTABLE_DESTINO
$codigo = 0

function Comprobar-Huella {
  if (-not (Test-Path -LiteralPath $destinoExe)) { throw "No existe el archivo descargado." }
  $huella = (Get-FileHash -LiteralPath $destinoExe -Algorithm SHA256).Hash.ToLowerInvariant()
  if ($huella -ne $esperado) { throw "El archivo cambio despues de verificarse." }
}

try {
  Escribir 'Esperando cierre de la app...'
  if ($pidApp -gt 0) { Wait-Process -Id $pidApp -Timeout 40 -ErrorAction SilentlyContinue }
  Start-Sleep -Milliseconds 600
  Comprobar-Huella
  if ($esPortable) {
    $copiado = $false
    for ($i = 0; $i -lt 40; $i++) {
      try {
        Copy-Item -LiteralPath $destinoExe -Destination $portableDestino -Force -ErrorAction Stop
        $copiado = $true
        break
      } catch { Start-Sleep -Milliseconds 500 }
    }
    if (-not $copiado) { throw "No se pudo reemplazar el portable." }
    Escribir 'Portable actualizado.'
    Start-Process -FilePath $portableDestino | Out-Null
    Escribir 'Portable relanzado.'
  } else {
    Escribir 'Ejecutando instalador silencioso...'
    $instalDir = Split-Path -Parent $relanzar
    $argumentos = @('/S', "/D=$instalDir")
    $proceso = Start-Process -FilePath $destinoExe -ArgumentList $argumentos -PassThru -Wait
    Escribir "Instalador termino con codigo $($proceso.ExitCode)"
    if ($proceso.ExitCode -ne 0) { throw "El instalador termino con codigo $($proceso.ExitCode)." }
    if (-not (Test-Path -LiteralPath $relanzar)) { throw "No se encontro el ejecutable actualizado." }
    Start-Process -FilePath $relanzar | Out-Null
    Escribir 'App relanzada.'
  }
} catch {
  $codigo = 1
  Escribir "ERROR: $($_.Exception.Message)"
  $volver = if ($esPortable) { $portableDestino } else { $relanzar }
  if ($volver -and (Test-Path -LiteralPath $volver)) {
    try {
      Start-Process -FilePath $volver | Out-Null
      Escribir 'App original relanzada tras el error.'
    } catch {
      Escribir "ERROR al relanzar: $($_.Exception.Message)"
    }
  }
}
Escribir 'Fin del proceso de actualizacion OTA'
exit $codigo
