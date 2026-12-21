# Publica una version OTA de escritorio en GitHub Releases usando solo
# funciones gratuitas de GitHub: repositorio publico + Releases + gh CLI local.
# No usa GitHub Actions, runners, Packages ni Pages de pago.
#
# Uso:
#   pwsh -File scripts/publicar_ota_escritorio.ps1 [-Config ota.config.json]
#        [-Repositorio owner/repo] [-Canal canal-ota] [-Notas "texto"]
#        [-Target rama-o-commit] [-Simular]
#
# Requisitos: gh instalado y con sesion (gh auth login), repositorio publico,
# manifiesto generado con generar_ota_manifest.cjs y artefactos ya empaquetados.

[CmdletBinding()]
param(
  [string]$Config = "",
  [string]$Repositorio = "",
  [string]$Canal = "canal-ota",
  [string]$Notas = "",
  [string]$Target = "",
  [switch]$Simular
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Fallar([string]$mensaje) {
  throw $mensaje
}

function Prop-Or($objeto, [string]$nombre, $defecto = $null) {
  if ($null -eq $objeto) { return $defecto }
  $prop = $objeto.PSObject.Properties[$nombre]
  if ($null -eq $prop) { return $defecto }
  return $prop.Value
}

function Resolver-Ruta([string]$base, [string]$relativa) {
  if ([System.IO.Path]::IsPathRooted($relativa)) {
    return [System.IO.Path]::GetFullPath($relativa)
  }
  return [System.IO.Path]::GetFullPath((Join-Path $base $relativa))
}

function Ejecutar-Gh {
  param([string[]]$Argumentos)
  $salida = & gh @Argumentos
  if ($LASTEXITCODE -ne 0) {
    $accion = ($Argumentos | Select-Object -First 2) -join " "
    Fallar "El comando 'gh $accion' fallo (codigo $LASTEXITCODE). Revisa 'gh auth status' y tu conexion."
  }
  return (($salida | Out-String).Trim())
}

function Leer-Release([string]$tagRelease, [string]$repositorio) {
  $json = Ejecutar-Gh -Argumentos @("release", "view", $tagRelease, "--repo", $repositorio, "--json", "assets,isDraft,url")
  return ($json | ConvertFrom-Json)
}

function Verificar-Activos([string]$tagRelease, [hashtable]$esperados, [string]$repositorio) {
  $vista = Leer-Release -tagRelease $tagRelease -repositorio $repositorio
  if ([bool]$vista.isDraft) {
    Fallar "La release $tagRelease quedo como borrador y no es visible para las apps."
  }
  $assets = @($vista.assets)
  foreach ($nombre in $esperados.Keys) {
    $coincidencia = @($assets | Where-Object { [string]$_.name -eq [string]$nombre }) | Select-Object -First 1
    if ($null -eq $coincidencia) {
      Fallar "Falta el activo '$nombre' en la release $tagRelease."
    }
    if ([long]$coincidencia.size -ne [long]$esperados[$nombre]) {
      Fallar "El activo '$nombre' de la release $tagRelease mide $($coincidencia.size) bytes y se esperaban $($esperados[$nombre])."
    }
  }
  return $vista
}

# --- Configuracion y version -------------------------------------------------

if ([string]::IsNullOrWhiteSpace($Config)) {
  if ($env:OTA_CONFIG) { $Config = $env:OTA_CONFIG } else { $Config = "ota.config.json" }
}
$rutaConfig = Resolver-Ruta (Get-Location).Path $Config
if (-not (Test-Path -LiteralPath $rutaConfig -PathType Leaf)) {
  Fallar "No existe la configuracion OTA: $rutaConfig."
}
$dirConfig = Split-Path -Parent $rutaConfig
$cfg = Get-Content -Raw -LiteralPath $rutaConfig -Encoding UTF8 | ConvertFrom-Json

$version = [string](Prop-Or $cfg "version" "")
if ([string]::IsNullOrWhiteSpace($version)) {
  $paqueteRel = [string](Prop-Or $cfg "paquete" "")
  if ([string]::IsNullOrWhiteSpace($paqueteRel)) {
    Fallar "La configuracion debe incluir version o paquete (package.json)."
  }
  $rutaPaquete = Resolver-Ruta $dirConfig $paqueteRel
  if (-not (Test-Path -LiteralPath $rutaPaquete -PathType Leaf)) {
    Fallar "No existe el package.json indicado: $rutaPaquete."
  }
  $paquete = Get-Content -Raw -LiteralPath $rutaPaquete -Encoding UTF8 | ConvertFrom-Json
  $version = [string]$paquete.version
}
$version = $version.Trim()
if ($version -notmatch '^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$') {
  Fallar "Version del escritorio invalida: $version."
}
$tag = "escritorio-v$version"

if ($Canal -notmatch '^[A-Za-z0-9._-]+$') {
  Fallar "Nombre de canal invalido: $Canal."
}
if ($Canal -eq $tag) {
  Fallar "El canal no puede llamarse igual que la release versionada ($tag)."
}

# --- GitHub CLI y repositorio publico ----------------------------------------

$gh = Get-Command gh -ErrorAction SilentlyContinue
if ($null -eq $gh) {
  Fallar "No se encontro GitHub CLI (gh). Instalalo (es gratuito) y ejecuta: gh auth login"
}
& gh auth status *> $null
if ($LASTEXITCODE -ne 0) {
  Fallar "GitHub CLI no tiene sesion iniciada. Ejecuta: gh auth login"
}

$repo = $Repositorio
if ([string]::IsNullOrWhiteSpace($repo)) {
  $repo = [string](Prop-Or $cfg "repo" "")
}
if ([string]::IsNullOrWhiteSpace($repo)) {
  $vistaRepo = (Ejecutar-Gh -Argumentos @("repo", "view", "--json", "nameWithOwner")) | ConvertFrom-Json
  $repo = [string]$vistaRepo.nameWithOwner
}
$repo = $repo.Trim()
if ($repo -notmatch '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$') {
  Fallar "Repositorio invalido: '$repo'. Usa el formato owner/repo."
}
$infoRepo = (Ejecutar-Gh -Argumentos @("repo", "view", $repo, "--json", "isPrivate,url")) | ConvertFrom-Json
if ([bool]$infoRepo.isPrivate) {
  Fallar "El repositorio $repo es privado. El OTA sin tokens usa Releases de un repositorio publico (gratis); para un repo privado publica los artefactos en tu propio hosting HTTPS."
}

# --- Manifiesto y artefactos -------------------------------------------------

$baseEsperada = "https://github.com/$repo/releases/download/$tag"
$baseConfig = [string](Prop-Or $cfg "base_url" "")
if ([string]::IsNullOrWhiteSpace($baseConfig)) {
  Fallar "La configuracion debe incluir base_url."
}
$baseConfig = $baseConfig.Replace("{{version}}", $version).TrimEnd("/")
if ($baseConfig -ne $baseEsperada) {
  Fallar "base_url de la configuracion ($baseConfig) no coincide con la release esperada: $baseEsperada."
}

$salidaRel = $env:OTA_SALIDA
if ([string]::IsNullOrWhiteSpace($salidaRel)) {
  $salidaRel = [string](Prop-Or $cfg "salida" "release/ota-escritorio.json")
}
if ([string]::IsNullOrWhiteSpace($salidaRel)) {
  $salidaRel = "release/ota-escritorio.json"
}
$rutaManifiesto = Resolver-Ruta $dirConfig ($salidaRel.Replace("{{version}}", $version))
if (-not (Test-Path -LiteralPath $rutaManifiesto -PathType Leaf)) {
  Fallar "No existe el manifiesto OTA: $rutaManifiesto. Genera el manifiesto antes de publicar."
}
$manifiesto = Get-Content -Raw -LiteralPath $rutaManifiesto -Encoding UTF8 | ConvertFrom-Json
$versionManifiesto = [string](Prop-Or $manifiesto "version" "")
if ($versionManifiesto -ne $version) {
  Fallar "El manifiesto es de la version '$versionManifiesto' y la configuracion dice '$version'. Regenera el manifiesto."
}
$nombreManifiesto = [System.IO.Path]::GetFileName($rutaManifiesto)

$productos = Prop-Or $cfg "productos" $null
if ($null -eq $productos) {
  Fallar "La configuracion debe declarar productos."
}
$clavesConfig = @($productos.PSObject.Properties | ForEach-Object { $_.Name })
if ($clavesConfig.Count -eq 0) {
  Fallar "La configuracion debe declarar al menos un producto."
}
$productosManifiesto = Prop-Or $manifiesto "productos" $null
if ($null -eq $productosManifiesto) {
  Fallar "El manifiesto no tiene productos. Regeneralo."
}
foreach ($claveManifiesto in @($productosManifiesto.PSObject.Properties | ForEach-Object { $_.Name })) {
  if ($clavesConfig -notcontains $claveManifiesto) {
    Fallar "El manifiesto incluye el producto '$claveManifiesto' que no esta en la configuracion."
  }
}

$archivos = New-Object System.Collections.Generic.List[string]
$esperados = @{}
$rutasPorNombre = @{}
$planes = New-Object System.Collections.Generic.List[object]

foreach ($clave in $clavesConfig) {
  $patrones = $productos.PSObject.Properties[$clave].Value
  if ($null -eq $patrones) {
    Fallar "El producto '$clave' no tiene artefactos en la configuracion."
  }
  $entradaManifiesto = $productosManifiesto.PSObject.Properties[$clave]
  if ($null -eq $entradaManifiesto) {
    Fallar "El manifiesto no incluye el producto '$clave'. Regeneralo."
  }
  $datosManifiesto = $entradaManifiesto.Value
  $encontrados = 0
  foreach ($tipo in @("instalador", "portable")) {
    $plantilla = [string](Prop-Or $patrones $tipo "")
    if ([string]::IsNullOrWhiteSpace($plantilla)) { continue }
    $rutaRel = $plantilla.Replace("{{version}}", $version)
    if ($rutaRel -match '\{\{[^}]+\}\}') {
      Fallar "Ruta de artefacto con variables sin resolver: $rutaRel."
    }
    $ruta = Resolver-Ruta $dirConfig $rutaRel
    if (-not (Test-Path -LiteralPath $ruta -PathType Leaf)) {
      Fallar "No existe el artefacto empaquetado: $ruta. Ejecuta el empaquetado antes de publicar."
    }
    $datos = Prop-Or $datosManifiesto $tipo $null
    if ($null -eq $datos) {
      Fallar "El manifiesto no declara $clave/$tipo. Regeneralo."
    }
    $nombre = [System.IO.Path]::GetFileName($ruta)
    $urlEsperada = "$baseEsperada/$([System.Uri]::EscapeDataString($nombre))"
    $tamano = [long](Get-Item -LiteralPath $ruta).Length
    if ($tamano -le 0) {
      Fallar "El artefacto esta vacio: $ruta."
    }
    $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $ruta).Hash.ToLowerInvariant()
    if ([string](Prop-Or $datos "nombre" "") -ne $nombre) {
      Fallar "El nombre del manifiesto para $clave/$tipo no coincide con el archivo $nombre. Regeneralo."
    }
    if ([string](Prop-Or $datos "url" "") -ne $urlEsperada) {
      Fallar "La URL del manifiesto para $clave/$tipo no coincide con $urlEsperada. Regeneralo con OTA_BASE_URL=$baseEsperada."
    }
    if ([long](Prop-Or $datos "tamano" 0) -ne $tamano) {
      Fallar "El tamano del manifiesto para $clave/$tipo no coincide con el archivo $nombre ($tamano bytes). Regeneralo."
    }
    if ([string](Prop-Or $datos "sha256" "") -ne $hash) {
      Fallar "El SHA-256 del manifiesto para $clave/$tipo no coincide con el archivo $nombre. Regeneralo."
    }
    if ($rutasPorNombre.ContainsKey($nombre)) {
      if ($rutasPorNombre[$nombre] -ne $ruta) {
        Fallar "Dos productos distintos usan el mismo nombre de activo '$nombre'; GitHub no permite nombres repetidos en una release."
      }
    } else {
      $rutasPorNombre[$nombre] = $ruta
      $esperados[$nombre] = $tamano
      $archivos.Add($ruta)
    }
    $planes.Add([pscustomobject]@{
      Producto = $clave
      Tipo = $tipo
      Nombre = $nombre
      Bytes = $tamano
      Sha256 = $hash
    })
    $encontrados++
  }
  if ($encontrados -eq 0) {
    Fallar "El producto '$clave' no tiene instalador ni portable en la configuracion."
  }
}

if (-not $esperados.ContainsKey($nombreManifiesto)) {
  $esperados[$nombreManifiesto] = [long](Get-Item -LiteralPath $rutaManifiesto).Length
  $archivos.Add($rutaManifiesto)
}

# --- Release inmutable y plan ------------------------------------------------

$listaJson = Ejecutar-Gh -Argumentos @("release", "list", "--repo", $repo, "--limit", "200", "--json", "tagName")
$releases = $listaJson | ConvertFrom-Json
$tags = @()
if ($null -ne $releases) {
  foreach ($release in $releases) {
    if ($null -ne $release -and $null -ne $release.PSObject.Properties["tagName"]) {
      $tags += [string]$release.tagName
    }
  }
}

if ($tags -contains $tag) {
  Fallar "La release $tag ya existe. Las releases son inmutables: sube la version en package.json, vuelve a empaquetar y publica una version nueva."
}

$notasTexto = $Notas
if ([string]::IsNullOrWhiteSpace($notasTexto)) {
  $notasTexto = [string](Prop-Or $manifiesto "notas" "")
}
if ([string]::IsNullOrWhiteSpace($notasTexto)) {
  $notasTexto = "Actualizacion del escritorio $version."
}

Write-Host "Version OTA: $version"
Write-Host "Repositorio publico: $repo"
Write-Host "Release versionada: $tag"
Write-Host "Canal estable: $Canal ($nombreManifiesto)"
Write-Host "Artefactos verificados contra el manifiesto:"
foreach ($plan in $planes) {
  Write-Host ("  - {0}/{1}: {2} ({3} bytes, sha256 {4}...)" -f $plan.Producto, $plan.Tipo, $plan.Nombre, $plan.Bytes, $plan.Sha256.Substring(0, 12))
}

if ($Simular) {
  Write-Host ""
  Write-Host "[Simulacion] Se crearia la release $tag con $($archivos.Count) archivos y se verificarian sus tamanos."
  if ($tags -contains $Canal) {
    Write-Host "[Simulacion] Se actualizaria el canal existente $Canal con $nombreManifiesto y se compararia su SHA-256."
  } else {
    Write-Host "[Simulacion] Se crearia el canal $Canal y se subiria $nombreManifiesto; luego se compararia su SHA-256."
  }
  Write-Host "[Simulacion] No se creo ni subio nada."
  exit 0
}

# --- Crear release versionada y verificar activos ----------------------------

$argumentosCrear = New-Object System.Collections.Generic.List[string]
$argumentosCrear.Add("release")
$argumentosCrear.Add("create")
$argumentosCrear.Add($tag)
foreach ($archivo in $archivos) { $argumentosCrear.Add($archivo) }
$argumentosCrear.Add("--repo")
$argumentosCrear.Add($repo)
if (-not [string]::IsNullOrWhiteSpace($Target)) {
  $argumentosCrear.Add("--target")
  $argumentosCrear.Add($Target.Trim())
}
$argumentosCrear.Add("--title")
$argumentosCrear.Add("Escritorio $version")
$argumentosCrear.Add("--notes")
$argumentosCrear.Add($notasTexto)

try {
  Ejecutar-Gh -Argumentos $argumentosCrear.ToArray() | Out-Null
  $vistaRelease = Verificar-Activos -tagRelease $tag -esperados $esperados -repositorio $repo
} catch {
  $errorOriginal = $_
  Write-Warning "La publicacion de la release $tag no se completo; se intentara quitar la release incompleta."
  & gh release delete $tag --repo $repo --yes --cleanup-tag *> $null
  throw $errorOriginal
}

# --- Actualizar el canal estable al final y verificar su contenido -----------

if ($tags -notcontains $Canal) {
  $argumentosCanal = @(
    "release", "create", $Canal,
    "--repo", $repo,
    "--latest=false",
    "--title", "Canal OTA del escritorio",
    "--notes", "Canal estable de actualizaciones OTA. El manifiesto vigente esta en $nombreManifiesto."
  )
  Ejecutar-Gh -Argumentos $argumentosCanal | Out-Null
}

Ejecutar-Gh -Argumentos @("release", "upload", $Canal, $rutaManifiesto, "--repo", $repo, "--clobber") | Out-Null

$dirTemporal = Join-Path ([System.IO.Path]::GetTempPath()) ("ota-canal-" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $dirTemporal | Out-Null
try {
  Ejecutar-Gh -Argumentos @("release", "download", $Canal, "--repo", $repo, "--pattern", $nombreManifiesto, "--dir", $dirTemporal, "--clobber") | Out-Null
  $descargado = Join-Path $dirTemporal $nombreManifiesto
  if (-not (Test-Path -LiteralPath $descargado -PathType Leaf)) {
    Fallar "No se pudo descargar $nombreManifiesto del canal $Canal para verificar la publicacion."
  }
  $hashLocal = (Get-FileHash -Algorithm SHA256 -LiteralPath $rutaManifiesto).Hash.ToLowerInvariant()
  $hashCanal = (Get-FileHash -Algorithm SHA256 -LiteralPath $descargado).Hash.ToLowerInvariant()
  if ($hashLocal -ne $hashCanal) {
    Fallar "El manifiesto descargado del canal $Canal no coincide con el manifiesto local. Revisa el canal antes de anunciar la version."
  }
} finally {
  Remove-Item -LiteralPath $dirTemporal -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Host ""
Write-Host "Publicado: escritorio $version"
Write-Host "  Release: $tag ($($archivos.Count) archivos verificados)"
Write-Host "  Canal:   $Canal -> $nombreManifiesto (SHA-256 verificado)"
Write-Host "  URL:     $($vistaRelease.url)"
Write-Host "Las apps abiertas detectan la version nueva en menos de un minuto (TTL 60 s)."
