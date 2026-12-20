// Actualización OTA del escritorio: consulta el canal del backend, descarga el
// instalador (o el portable) desde GitHub Releases, verifica su SHA-256 y lo
// aplica después de cerrar la app. Sin dependencias externas.

const crypto = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const https = require("node:https");
const path = require("node:path");
const { spawn } = require("node:child_process");

const REPO_OTA = "angelaramiz/auditoria-cfdi";
const HOSTS_REDIRECCION = new Set(["github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"]);
const MAX_BYTES_INSTALADOR = 512 * 1024 * 1024;
const MAX_BYTES_RESPUESTA = 256 * 1024;
const TIMEOUT_CONSULTA_MS = 35_000;
const TIMEOUT_INACTIVIDAD_MS = 60_000;
const TIMEOUT_TOTAL_DESCARGA_MS = 10 * 60 * 1000;
const MAX_REDIRECCIONES = 5;
const MAX_LOG_BYTES = 256 * 1024;
const VERSION_RE = /^\d+(?:\.\d+){1,3}(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$/;

const COMANDO_LANZADOR = `$ErrorActionPreference = 'Stop'
$script = $env:OTA_SCRIPT
$ps = $env:OTA_POWERSHELL
$lista = @('-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-WindowStyle','Hidden','-File', ('"' + $script.Replace('"','\\"') + '"'))
Start-Process -FilePath $ps -ArgumentList $lista -WindowStyle Hidden`;

const RUTA_SCRIPT_AYUDANTE = path.join(__dirname, "ota-ayudante.ps1");

function scriptAyudante() {
  return fs.readFileSync(RUTA_SCRIPT_AYUDANTE, "utf8").replace(/^\uFEFF/, "");
}

function compararVersiones(izquierda, derecha) {
  function partes(valor) {
    const texto = String(valor || "").trim().replace(/^v/i, "");
    if (!VERSION_RE.test(texto)) throw new Error("Versión inválida.");
    const sinBuild = texto.split("+")[0];
    const guion = sinBuild.indexOf("-");
    const nucleo = guion >= 0 ? sinBuild.slice(0, guion) : sinBuild;
    const pre = guion >= 0 ? sinBuild.slice(guion + 1) : "";
    const numeros = nucleo.split(".").map((parte) => Number.parseInt(parte, 10));
    while (numeros.length < 4) numeros.push(0);
    return { numeros: numeros.slice(0, 4), pre };
  }
  const a = partes(izquierda);
  const b = partes(derecha);
  for (let i = 0; i < 4; i += 1) {
    if (a.numeros[i] !== b.numeros[i]) return a.numeros[i] > b.numeros[i] ? 1 : -1;
  }
  if (a.pre === b.pre) return 0;
  if (!a.pre) return 1;
  if (!b.pre) return -1;
  const pa = a.pre.split(".");
  const pb = b.pre.split(".");
  const largo = Math.max(pa.length, pb.length);
  for (let i = 0; i < largo; i += 1) {
    const x = pa[i];
    const y = pb[i];
    if (x === undefined) return -1;
    if (y === undefined) return 1;
    const nx = /^\d+$/.test(x);
    const ny = /^\d+$/.test(y);
    if (nx && ny) {
      if (Number(x) !== Number(y)) return Number(x) > Number(y) ? 1 : -1;
    } else if (nx) {
      return -1;
    } else if (ny) {
      return 1;
    } else if (x !== y) {
      return x > y ? 1 : -1;
    }
  }
  return 0;
}

function esHttpLocal(url) {
  return url.protocol === "http:" && ["127.0.0.1", "localhost", "::1", "[::1]"].includes(url.hostname) && !url.username && !url.password;
}

function normalizarServidor(valor, porOmision) {
  const crudo = String(valor || porOmision || "").trim().replace(/\/+$/, "");
  let url;
  try {
    url = new URL(crudo);
  } catch {
    throw new Error("La dirección del servidor no es válida.");
  }
  if (url.protocol !== "https:" && !esHttpLocal(url)) {
    throw new Error("El servidor debe usar HTTPS para consultar actualizaciones.");
  }
  if (url.username || url.password) throw new Error("La dirección del servidor no es válida.");
  return (url.origin + url.pathname).replace(/\/+$/, "");
}

function urlDescargaOficial(valor, version, nombre) {
  let url;
  try {
    url = new URL(String(valor || ""));
  } catch {
    return false;
  }
  if (url.protocol !== "https:" || url.username || url.password || url.hostname !== "github.com") return false;
  if (url.search || url.hash) return false;
  const esperado = `/${REPO_OTA}/releases/download/escritorio-v${version}/${encodeURIComponent(nombre)}`;
  return url.pathname === esperado;
}

function urlRedireccionPermitida(valor, permitirHttpLocal) {
  let url;
  try {
    url = new URL(String(valor || ""));
  } catch {
    return false;
  }
  if (url.username || url.password) return false;
  if (url.protocol === "https:") return HOSTS_REDIRECCION.has(url.hostname);
  return Boolean(permitirHttpLocal && esHttpLocal(url));
}

function validarArtefacto(datos, permitirHttpLocal, version) {
  if (!datos || typeof datos !== "object") throw new Error("El canal no incluyó el archivo de actualización.");
  const nombre = String(datos.nombre || "").trim();
  if (!nombre || nombre !== path.basename(nombre) || !/^[A-Za-z0-9._-]+\.exe$/i.test(nombre)) {
    throw new Error("El archivo de actualización no tiene un nombre válido.");
  }
  const url = String(datos.url || "").trim();
  let urlLocal = false;
  if (permitirHttpLocal) {
    try {
      urlLocal = esHttpLocal(new URL(url));
    } catch {
      urlLocal = false;
    }
  }
  if (!urlLocal && !urlDescargaOficial(url, version, nombre)) {
    throw new Error("La dirección del instalador no corresponde al release oficial.");
  }
  const sha256 = String(datos.sha256 || "").trim().toLowerCase();
  if (!/^[0-9a-f]{64}$/.test(sha256)) throw new Error("El canal no incluyó un SHA-256 válido.");
  const tamano = datos.tamano;
  if (!Number.isInteger(tamano) || tamano <= 0 || tamano > MAX_BYTES_INSTALADOR) {
    throw new Error("El tamaño del instalador no es válido.");
  }
  return { nombre, url, sha256, tamano };
}

function versionEscritorio(app) {
  try {
    const version = String(require("../package.json").version || "").trim();
    if (version) return version;
  } catch {
    /* usa la versión que reporta Electron si no puede leer package.json */
  }
  return app.getVersion();
}

function rutaPowerShellSistema() {
  const raiz = process.env.SystemRoot || process.env.windir || "C:\\Windows";
  const ruta = path.join(raiz, "System32", "WindowsPowerShell", "v1.0", "powershell.exe");
  if (!fs.existsSync(ruta)) throw new Error("No se encontró Windows PowerShell en el sistema.");
  return ruta;
}

function descargarArchivo(url, destino, alProgreso, opciones, redirecciones = 0) {
  const { permitirHttpLocal, maxBytes } = opciones;
  return new Promise((resolve, reject) => {
    if (redirecciones > 0 && !urlRedireccionPermitida(url, permitirHttpLocal)) {
      reject(new Error("La redirección de descarga no está permitida."));
      return;
    }
    let actual;
    try {
      actual = new URL(url);
    } catch {
      reject(new Error("La URL de descarga no es válida."));
      return;
    }
    if (actual.protocol !== "https:" && !(permitirHttpLocal && esHttpLocal(actual))) {
      reject(new Error("La descarga debe usar HTTPS."));
      return;
    }
    const cliente = actual.protocol === "https:" ? https : http;
    let terminado = false;
    let peticion = null;
    let respuestaActual = null;
    let archivo = null;
    let timerTotal = null;
    const limpiar = () => {
      if (timerTotal) clearTimeout(timerTotal);
      timerTotal = null;
    };
    const fallo = (error) => {
      if (terminado) return;
      terminado = true;
      limpiar();
      try {
        if (respuestaActual) respuestaActual.destroy();
      } catch {
        /* sin respuesta que destruir */
      }
      try {
        if (peticion) peticion.destroy();
      } catch {
        /* sin petición que destruir */
      }
      if (archivo && !archivo.closed) {
        let resuelto = false;
        const terminar = () => {
          if (resuelto) return;
          resuelto = true;
          reject(error);
        };
        archivo.once("close", terminar);
        archivo.destroy();
        setTimeout(terminar, 1200);
      } else {
        reject(error);
      }
    };
    peticion = cliente.get(
      actual,
      { headers: { "User-Agent": "Auditoria-CFDI-OTA/1", Accept: "application/octet-stream" } },
      (respuesta) => {
        respuestaActual = respuesta;
        const codigo = respuesta.statusCode || 0;
        if ([301, 302, 303, 307, 308].includes(codigo)) {
          respuesta.resume();
          const destinoRedirect = respuesta.headers.location;
          if (!destinoRedirect) return fallo(new Error("El servidor de descarga no indicó a dónde redirigir."));
          if (redirecciones >= MAX_REDIRECCIONES) return fallo(new Error("Demasiadas redirecciones al descargar la actualización."));
          let siguiente;
          try {
            siguiente = new URL(destinoRedirect, actual).toString();
          } catch {
            return fallo(new Error("La redirección de descarga no es válida."));
          }
          if (!urlRedireccionPermitida(siguiente, permitirHttpLocal)) {
            return fallo(new Error("La redirección de descarga no está permitida."));
          }
          terminado = true;
          limpiar();
          descargarArchivo(siguiente, destino, alProgreso, opciones, redirecciones + 1).then(resolve, reject);
          return;
        }
        if (codigo !== 200) {
          respuesta.resume();
          return fallo(new Error(`No se pudo descargar el instalador (HTTP ${codigo}).`));
        }
        const largoCabecera = Number(respuesta.headers["content-length"]);
        if (Number.isFinite(largoCabecera) && largoCabecera > 0 && largoCabecera !== maxBytes) {
          respuesta.resume();
          return fallo(new Error("El tamaño anunciado del instalador no coincide con el publicado."));
        }
        archivo = fs.createWriteStream(destino, { flags: "wx" });
        archivo.on("error", (error) => fallo(error));
        let bytes = 0;
        respuesta.on("data", (trozo) => {
          if (terminado) return;
          bytes += trozo.length;
          if (bytes > maxBytes) {
            fallo(new Error("El archivo descargado excede el tamaño publicado."));
            return;
          }
          if (!archivo.write(trozo)) {
            respuesta.pause();
            archivo.once("drain", () => {
              if (!terminado) respuesta.resume();
            });
          }
          try {
            alProgreso(bytes, largoCabecera > 0 ? largoCabecera : maxBytes);
          } catch {
            /* la barra de progreso no debe romper la descarga */
          }
        });
        respuesta.on("aborted", () => fallo(new Error("La descarga se interrumpió antes de terminar.")));
        respuesta.on("error", (error) => fallo(error));
        respuesta.on("end", () => {
          if (terminado) return;
          if (bytes !== maxBytes) {
            fallo(new Error("La descarga quedó incompleta."));
            return;
          }
          archivo.end(() => {
            if (terminado) return;
            terminado = true;
            limpiar();
            resolve({ bytes, total: largoCabecera || maxBytes });
          });
        });
      },
    );
    timerTotal = setTimeout(() => {
      if (peticion) peticion.destroy(new Error("La descarga superó el tiempo máximo permitido."));
    }, TIMEOUT_TOTAL_DESCARGA_MS);
    peticion.setTimeout(TIMEOUT_INACTIVIDAD_MS, () => {
      peticion.destroy(new Error("La descarga tardó demasiado. Revisa tu conexión e inténtalo de nuevo."));
    });
    peticion.on("error", fallo);
  });
}

function sha256Archivo(ruta) {
  return new Promise((resolve, reject) => {
    const hash = crypto.createHash("sha256");
    const flujo = fs.createReadStream(ruta);
    flujo.on("error", reject);
    flujo.on("data", (trozo) => hash.update(trozo));
    flujo.on("end", () => resolve(hash.digest("hex")));
  });
}

async function leerJsonRespuesta(respuesta) {
  if (!respuesta.body) return null;
  const lector = respuesta.body.getReader();
  const trozos = [];
  let total = 0;
  for (;;) {
    const { done, value } = await lector.read();
    if (done) break;
    total += value.byteLength;
    if (total > MAX_BYTES_RESPUESTA) {
      await lector.cancel();
      throw new Error("El servidor respondió con más datos de los permitidos.");
    }
    trozos.push(Buffer.from(value));
  }
  const texto = Buffer.concat(trozos).toString("utf8");
  if (!texto) return null;
  try {
    return JSON.parse(texto);
  } catch {
    return null;
  }
}

async function borrarConReintentos(ruta) {
  for (let intento = 0; intento < 6; intento += 1) {
    try {
      fs.rmSync(ruta, { recursive: true, force: true });
      if (!fs.existsSync(ruta)) return;
    } catch {
      /* Windows puede tardar en soltar el descriptor recién cerrado */
    }
    await new Promise((resolve) => setTimeout(resolve, 120));
  }
}

function registrarOta({ app, ipcMain, obtenerVentana, producto, marca, servidorPorOmision }) {
  const carpetaOta = path.join(app.getPath("userData"), "ota");
  const VERSION_APP = versionEscritorio(app);
  const esPruebas = !app.isPackaged && process.env.AUDITORIA_E2E === "1";
  const permitirHttpLocal = esPruebas && process.env.AUDITORIA_OTA_PERMITIR_HTTP === "1";
  const simulada = esPruebas && process.env.AUDITORIA_E2E_OTA_SIMULAR_INSTALACION === "1";
  let estado = {
    estado: "inactivo",
    revisando: false,
    version_actual: VERSION_APP,
    version_disponible: null,
    notas: "",
    publicado_en: null,
    tamano: 0,
    nombre_archivo: null,
    progreso: 0,
    bytes_descargados: 0,
    total_bytes: 0,
    error: null,
    ultima_consulta: null,
  };
  let artefactoPendiente = null;
  let busquedaEnCurso = null;
  let descargaEnCurso = false;
  let generacionBusqueda = 0;

  function publico() {
    return {
      ...estado,
      version_actual: VERSION_APP,
      simulada,
      es_portable: Boolean(process.env.PORTABLE_EXECUTABLE_FILE),
      es_electron: true,
    };
  }

  function emitir() {
    const ventana = obtenerVentana();
    if (ventana && !ventana.isDestroyed()) {
      ventana.webContents.send("ota:estado", publico());
    }
  }

  function remitenteConfiable(evento) {
    const ventana = obtenerVentana();
    return Boolean(
      ventana &&
        !ventana.isDestroyed() &&
        evento.sender === ventana.webContents &&
        evento.senderFrame === ventana.webContents.mainFrame,
    );
  }

  function servidorEfectivo(servidor) {
    if (!app.isPackaged) {
      if (process.env.AUDITORIA_E2E === "1" && process.env.AUDITORIA_E2E_OTA_SERVIDOR) {
        return normalizarServidor(process.env.AUDITORIA_E2E_OTA_SERVIDOR, servidorPorOmision);
      }
      return normalizarServidor(servidor, servidorPorOmision);
    }
    // En la app empaquetada el canal OTA siempre consulta el servidor oficial.
    return normalizarServidor(marca.servidorRender, servidorPorOmision);
  }

  function bloquear(extra) {
    estado = { ...estado, ...extra };
    emitir();
    return publico();
  }

  function buscar(servidor, forzar = false) {
    if (["descargando", "verificando", "lista", "instalando"].includes(estado.estado) || descargaEnCurso) {
      return Promise.resolve(publico());
    }
    if (busquedaEnCurso) return busquedaEnCurso;
    const miGeneracion = ++generacionBusqueda;
    const anterior = estado;
    const vigente = () => generacionBusqueda === miGeneracion && !descargaEnCurso;
    const mostrarRevisando = forzar || ["inactivo", "error"].includes(estado.estado);
    if (mostrarRevisando) {
      estado = { ...estado, revisando: true };
      emitir();
    }
    const promesa = (async () => {
      try {
        const base = servidorEfectivo(servidor);
        const parametros = new URLSearchParams({
          producto,
          version: VERSION_APP,
          plataforma: process.platform,
          arquitectura: process.arch,
        });
        if (forzar) parametros.set("forzar", "true");
        let respuesta;
        try {
          respuesta = await fetch(`${base}/api/v1/escritorio/actualizacion?${parametros.toString()}`, {
            headers: { Accept: "application/json", "Cache-Control": "no-cache" },
            signal: AbortSignal.timeout(TIMEOUT_CONSULTA_MS),
          });
        } catch {
          throw new Error("No se pudo consultar el canal de actualizaciones. Revisa tu conexión e inténtalo de nuevo.");
        }
        const datos = await leerJsonRespuesta(respuesta);
        if (!vigente()) return publico();
        if (!respuesta.ok) {
          const detalle = datos && typeof datos.detail === "string" ? datos.detail : `Error ${respuesta.status}`;
          throw new Error(respuesta.status === 404 ? "Este servidor todavía no ofrece actualizaciones OTA." : detalle);
        }
        if (!datos || typeof datos !== "object" || typeof datos.hay_actualizacion !== "boolean") {
          throw new Error("El servidor respondió algo inválido al buscar actualizaciones.");
        }
        const disponible = String(datos.version_disponible || "").trim().replace(/^v/i, "");
        let hay = false;
        if (datos.hay_actualizacion) {
          try {
            hay = compararVersiones(disponible, VERSION_APP) > 0;
          } catch {
            throw new Error("El servidor informó una versión inválida.");
          }
        }
        if (!hay) {
          artefactoPendiente = null;
          estado = {
            ...estado,
            estado: "actualizado",
            revisando: false,
            version_actual: VERSION_APP,
            version_disponible: VERSION_APP,
            notas: String(datos.notas || ""),
            publicado_en: typeof datos.publicado_en === "string" ? datos.publicado_en : null,
            tamano: 0,
            nombre_archivo: null,
            progreso: 0,
            bytes_descargados: 0,
            total_bytes: 0,
            error: null,
            ultima_consulta: new Date().toISOString(),
          };
          emitir();
          return publico();
        }
        const esPortable = Boolean(process.env.PORTABLE_EXECUTABLE_FILE);
        const fuente = esPortable ? datos.portable : datos.instalador;
        if (!fuente) {
          throw new Error(
            esPortable
              ? "La versión nueva no publica un ejecutable portable. Descarga el instalador desde el repositorio."
              : "La versión nueva no publica un instalador para Windows.",
          );
        }
        const artefacto = validarArtefacto(fuente, permitirHttpLocal, disponible);
        artefactoPendiente = artefacto;
        estado = {
          ...estado,
          estado: "disponible",
          revisando: false,
          version_actual: VERSION_APP,
          version_disponible: disponible,
          notas: String(datos.notas || ""),
          publicado_en: typeof datos.publicado_en === "string" ? datos.publicado_en : null,
          tamano: artefacto.tamano,
          nombre_archivo: artefacto.nombre,
          progreso: 0,
          bytes_descargados: 0,
          total_bytes: artefacto.tamano,
          error: null,
          ultima_consulta: new Date().toISOString(),
        };
        emitir();
        return publico();
      } catch (error) {
        if (!vigente()) return publico();
        const mensaje = error && error.message ? error.message : "No se pudo consultar la actualización.";
        if (!forzar && anterior.estado === "disponible" && artefactoPendiente) {
          estado = { ...anterior, revisando: false, ultima_consulta: new Date().toISOString() };
        } else {
          artefactoPendiente = null;
          estado = {
            ...estado,
            estado: "error",
            revisando: false,
            version_disponible: null,
            notas: "",
            publicado_en: null,
            tamano: 0,
            nombre_archivo: null,
            progreso: 0,
            bytes_descargados: 0,
            total_bytes: 0,
            error: mensaje,
            ultima_consulta: new Date().toISOString(),
          };
        }
        emitir();
        return publico();
      }
    })();
    busquedaEnCurso = promesa;
    promesa.then(
      () => {
        if (busquedaEnCurso === promesa) busquedaEnCurso = null;
      },
      () => {
        if (busquedaEnCurso === promesa) busquedaEnCurso = null;
      },
    );
    return promesa;
  }

  function esperarAyudante(hijo, rutaListo, timeoutMs = 15_000) {
    return new Promise((resolve, reject) => {
      const inicio = Date.now();
      let terminado = false;
      let timer = null;
      const terminar = (error) => {
        if (terminado) return;
        terminado = true;
        if (timer) clearInterval(timer);
        timer = null;
        if (error) reject(error);
        else resolve();
      };
      hijo.once("error", (error) => terminar(new Error(`No se pudo iniciar el asistente de instalación: ${error.message}`)));
      hijo.once("exit", (codigo) => {
        if (codigo !== 0) terminar(new Error("El asistente de instalación no pudo iniciarse."));
      });
      timer = setInterval(() => {
        if (fs.existsSync(rutaListo)) {
          terminar(null);
          return;
        }
        if (Date.now() - inicio > timeoutMs) {
          terminar(new Error("El asistente de instalación tardó demasiado en iniciar. Inténtalo de nuevo."));
        }
      }, 120);
    });
  }

  function prepararAyudante(carpetaRun, artefacto) {
    const rutaScript = path.join(carpetaRun, "aplicar-actualizacion.ps1");
    const rutaListo = path.join(carpetaRun, "listo.txt");
    const rutaLog = path.join(carpetaOta, "ota-instalacion.log");
    try {
      if (fs.statSync(rutaLog).size > MAX_LOG_BYTES) fs.renameSync(rutaLog, `${rutaLog}.1`);
    } catch {
      /* el log aún no existe o no se pudo rotar */
    }
    // Windows PowerShell 5.1 interpreta como ANSI un .ps1 sin BOM; el script es
    // estático y recibe todas las rutas por variables de entorno.
    fs.writeFileSync(rutaScript, `\ufeff${scriptAyudante()}`, { encoding: "utf8" });
    return { rutaScript, rutaListo, rutaLog, sha256: artefacto.sha256 };
  }

  async function descargarEInstalar() {
    if (descargaEnCurso) return publico();
    if (estado.estado !== "disponible" || !artefactoPendiente) {
      return bloquear({ estado: "error", error: "No hay una actualización disponible para instalar." });
    }
    const artefacto = artefactoPendiente;
    generacionBusqueda += 1;
    descargaEnCurso = true;
    let rutaParcial = null;
    let carpetaRun = null;
    let ayudanteIniciado = false;
    try {
      fs.mkdirSync(carpetaOta, { recursive: true });
      for (const viejo of fs.readdirSync(carpetaOta)) {
        if (viejo.startsWith("run-") || viejo.endsWith(".exe.part")) {
          await borrarConReintentos(path.join(carpetaOta, viejo));
        }
      }
      carpetaRun = fs.mkdtempSync(path.join(carpetaOta, "run-"));
      const nombreSeguro = path.basename(artefacto.nombre).replace(/[^A-Za-z0-9._-]+/g, "_");
      const rutaFinal = path.join(carpetaRun, nombreSeguro);
      rutaParcial = `${rutaFinal}.part`;
      estado = {
        ...estado,
        estado: "descargando",
        progreso: 0,
        bytes_descargados: 0,
        total_bytes: artefacto.tamano,
        error: null,
      };
      emitir();
      let ultimoEmitido = 0;
      let ultimoPorcentaje = -1;
      const alProgreso = (bytes, total) => {
        const referencia = total > 0 ? total : artefacto.tamano;
        const porcentaje = Math.max(0, Math.min(99, Math.floor((bytes / referencia) * 100)));
        estado = {
          ...estado,
          bytes_descargados: bytes,
          total_bytes: referencia,
          progreso: porcentaje,
        };
        const ahora = Date.now();
        if (ahora - ultimoEmitido > 300 || porcentaje !== ultimoPorcentaje) {
          ultimoEmitido = ahora;
          ultimoPorcentaje = porcentaje;
          emitir();
        }
      };
      await descargarArchivo(artefacto.url, rutaParcial, alProgreso, {
        permitirHttpLocal,
        maxBytes: artefacto.tamano,
      });
      estado = {
        ...estado,
        estado: "verificando",
        progreso: 100,
        bytes_descargados: artefacto.tamano,
        total_bytes: artefacto.tamano,
      };
      emitir();
      const info = fs.statSync(rutaParcial);
      if (info.size !== artefacto.tamano) {
        throw new Error("La verificación de integridad falló: el tamaño descargado no coincide con el publicado.");
      }
      const huella = await sha256Archivo(rutaParcial);
      if (huella.toLowerCase() !== artefacto.sha256) {
        throw new Error("La verificación de integridad falló: el archivo descargado no coincide con el publicado.");
      }
      fs.renameSync(rutaParcial, rutaFinal);
      rutaParcial = null;
      estado = { ...estado, estado: "lista", progreso: 100, error: null };
      emitir();
      if (simulada) return publico();
      const ayudante = prepararAyudante(carpetaRun, artefacto);
      const rutaPs = rutaPowerShellSistema();
      const esPortable = Boolean(process.env.PORTABLE_EXECUTABLE_FILE);
      const entorno = {
        ...process.env,
        OTA_SCRIPT: ayudante.rutaScript,
        OTA_POWERSHELL: rutaPs,
        OTA_DESTINO_EXE: rutaFinal,
        OTA_SHA256: artefacto.sha256,
        OTA_PID: String(process.pid),
        OTA_LOG: ayudante.rutaLog,
        OTA_LISTO: ayudante.rutaListo,
        OTA_PARA_PORTABLE: esPortable ? "1" : "0",
        OTA_PORTABLE_DESTINO: process.env.PORTABLE_EXECUTABLE_FILE || "",
        OTA_RELANZAR_EXE: process.execPath,
      };
      const hijo = spawn(
        rutaPs,
        ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-Command", COMANDO_LANZADOR],
        { cwd: carpetaRun, env: entorno, stdio: "ignore", windowsHide: true },
      );
      await esperarAyudante(hijo, ayudante.rutaListo);
      ayudanteIniciado = true;
      estado = { ...estado, estado: "instalando", progreso: 100 };
      emitir();
      descargaEnCurso = false;
      setTimeout(() => {
        app.quit();
      }, 450);
      return publico();
    } catch (error) {
      if (rutaParcial) await borrarConReintentos(rutaParcial);
      if (carpetaRun && !ayudanteIniciado) await borrarConReintentos(carpetaRun);
      const mensaje = error && error.message ? error.message : "No se pudo descargar o instalar la actualización.";
      estado = { ...estado, estado: "error", error: mensaje, progreso: 0, bytes_descargados: 0 };
      emitir();
      return publico();
    } finally {
      descargaEnCurso = false;
    }
  }

  function manejar(nombre, fn) {
    ipcMain.handle(nombre, async (evento, ...argumentos) => {
      if (!remitenteConfiable(evento)) throw new Error("Origen no autorizado.");
      return fn(...argumentos);
    });
  }

  manejar("ota:estado", () => publico());
  manejar("ota:buscar", async (servidor, forzar) => {
    try {
      return await buscar(servidor, forzar === true);
    } catch (error) {
      estado = {
        ...estado,
        estado: "error",
        revisando: false,
        error: error && error.message ? error.message : "No se pudo consultar la actualización.",
      };
      emitir();
      return publico();
    }
  });
  manejar("ota:descargar-instalar", async () => {
    try {
      return await descargarEInstalar();
    } catch (error) {
      estado = {
        ...estado,
        estado: "error",
        revisando: false,
        error: error && error.message ? error.message : "No se pudo instalar la actualización.",
      };
      emitir();
      return publico();
    }
  });

  return { producto, marca: marca.nombre, publico };
}

module.exports = {
  registrarOta,
  _internas: {
    normalizarServidor,
    urlDescargaOficial,
    urlRedireccionPermitida,
    validarArtefacto,
    compararVersiones,
    leerJsonRespuesta,
  },
};
