"""CLI de agente para Auditoría/Contabilidad CFDI.

Un agente (o un script) usa una clave ``ag_...`` emitida por Soporte técnico
para leer la empresa y pedir acciones. Las acciones que escriben necesitan que
un responsable humano (administrador) las apruebe en la PWA de aprobaciones;
hasta entonces no se ejecutan.

La URL y la clave se toman, en orden, de ``--url`` / ``--clave``, de las
variables ``AUDITORIA_URL`` / ``AUDITORIA_AGENTE_CLAVE`` o del archivo que
guarda ``configurar`` (``%APPDATA%/auditoria-cfdi/agente.json`` en Windows,
``~/.config/auditoria-cfdi/agente.json`` en Linux/macOS).

Ejemplos::

    python cli/agente.py configurar --url https://auditoria-cfdi.onrender.com --clave ag_...
    python cli/agente.py perfil
    python cli/agente.py facturas --limite 20
    python cli/agente.py factura 11111111-1111-1111-1111-111111111111
    python cli/agente.py verdad 11111111-1111-1111-1111-111111111111
    python cli/agente.py acciones
    python cli/agente.py solicitar verdad:descartar --recurso "UUID/clave_del_hecho" --datos '{"motivo":"..."}' --descripcion "..."
    python cli/agente.py esperar <solicitud_id> --tiempo-limite 300
    python cli/agente.py ejecutar <solicitud_id>

Con ``--json`` la salida es JSON legible por máquina. Códigos de salida de
``esperar``: 0 aprobada, 3 rechazada/expirada/revocada, 2 tiempo agotado.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.request


class ErrorCli(Exception):
    pass


def _ruta_config() -> pathlib.Path:
    base = os.environ.get("APPDATA") or os.environ.get("XDG_CONFIG_HOME")
    if base:
        return pathlib.Path(base) / "auditoria-cfdi" / "agente.json"
    return pathlib.Path.home() / ".config" / "auditoria-cfdi" / "agente.json"


def _leer_config() -> dict:
    try:
        return json.loads(_ruta_config().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _url(opts: dict) -> str:
    return (opts.get("url") or os.environ.get("AUDITORIA_URL") or _leer_config().get("url") or "http://127.0.0.1:8080").rstrip("/")


def _clave(opts: dict) -> str:
    return opts.get("clave") or os.environ.get("AUDITORIA_AGENTE_CLAVE") or _leer_config().get("clave") or ""


def _peticion(opts: dict, metodo: str, ruta: str, cuerpo: dict | None = None, cabeceras: dict | None = None) -> dict:
    clave = _clave(opts)
    if not clave:
        raise ErrorCli(
            "Falta la clave del agente. Usa --clave, la variable AUDITORIA_AGENTE_CLAVE "
            "o guarda una con: python cli/agente.py configurar --url URL --clave ag_..."
        )
    url = _url(opts) + ruta
    datos = json.dumps(cuerpo).encode("utf-8") if cuerpo is not None else None
    headers = {"Authorization": f"Bearer {clave}", "Accept": "application/json", **(cabeceras or {})}
    if datos is not None:
        headers["Content-Type"] = "application/json"
    peticion = urllib.request.Request(url, data=datos, method=metodo, headers=headers)
    try:
        with urllib.request.urlopen(peticion, timeout=40) as respuesta:
            texto = respuesta.read().decode("utf-8")
            return json.loads(texto) if texto else {}
    except urllib.error.HTTPError as error:
        detalle: object
        try:
            cuerpo_error = json.loads(error.read().decode("utf-8"))
            detalle = cuerpo_error.get("detail", cuerpo_error)
        except Exception:  # noqa: BLE001
            detalle = str(error)
        if isinstance(detalle, list):
            detalle = "; ".join(str(x.get("msg", x)) for x in detalle)
        raise ErrorCli(f"HTTP {error.code}: {detalle}") from None
    except urllib.error.URLError as error:
        raise ErrorCli(f"No se pudo conectar con {url}: {error.reason}") from None


def _imprimir(opts: dict, datos: dict, texto: str) -> None:
    if opts.get("json"):
        print(json.dumps(datos, ensure_ascii=False, indent=2))
    else:
        print(texto)


def _linea_factura(f: dict) -> str:
    return (
        f"{f.get('fecha', '')[:10]}  {f.get('uuid_cfdi', '')}  "
        f"{f.get('rfc_emisor', '')} {str(f.get('nombre_emisor') or '')[:32]:32}  "
        f"{f.get('total', '')} {f.get('moneda', '')}  {f.get('estado_auditoria', '')}  {f.get('estatus_sat', '')}"
    )


def _cmd_configurar(opts: dict) -> int:
    ruta = _ruta_config()
    url = _url(opts)
    clave = _clave(opts)
    if not clave:
        raise ErrorCli("Falta --clave (o la variable AUDITORIA_AGENTE_CLAVE) para guardar la configuración.")
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(json.dumps({"url": url, "clave": clave}, ensure_ascii=False), encoding="utf-8")
    try:
        os.chmod(ruta, 0o600)
    except OSError:
        pass
    print(f"Configuración guardada en {ruta} (URL {url}). Mantén ese archivo privado: contiene la clave del agente.")
    return 0


def _cmd_perfil(opts: dict, _args) -> int:
    datos = _peticion(opts, "GET", "/api/v1/agente/yo")
    agente = datos.get("agente", {})
    empresa = datos.get("empresa") or {}
    _imprimir(
        opts, datos,
        f"Agente: {agente.get('nombre')} · permisos: {', '.join(agente.get('permisos') or [])}\n"
        f"Empresa: {empresa.get('nombre')} (RFC {empresa.get('rfc')})",
    )
    return 0


def _cmd_facturas(opts: dict, args) -> int:
    consulta = f"/api/v1/agente/facturas?limite={args.limite}&offset={args.offset}"
    if args.anio is not None:
        consulta += f"&anio={args.anio}"
    if args.mes is not None:
        consulta += f"&mes={args.mes}"
    datos = _peticion(opts, "GET", consulta)
    facturas = datos.get("facturas") or []
    if opts.get("json"):
        print(json.dumps(datos, ensure_ascii=False, indent=2))
    else:
        print(f"Facturas: {len(facturas)} de {datos.get('total', len(facturas))}")
        for f in facturas:
            print("  " + _linea_factura(f))
        if not facturas:
            print("  (sin facturas para este filtro)")
    return 0


def _cmd_factura(opts: dict, args) -> int:
    datos = _peticion(opts, "GET", f"/api/v1/agente/facturas/{args.uuid}")
    if opts.get("json"):
        print(json.dumps(datos, ensure_ascii=False, indent=2))
        return 0
    f = datos.get("factura", {})
    print(f"Factura {f.get('uuid_cfdi')} ({f.get('tipo')}) · {f.get('fecha', '')[:10]}")
    print(f"  Emisor: {f.get('rfc_emisor')} {f.get('nombre_emisor')}")
    print(f"  Receptor: {f.get('rfc_receptor')}")
    print(f"  Subtotal {f.get('subtotal')} + IVA {f.get('iva_trasladado')} = Total {f.get('total')} {f.get('moneda')}")
    print(f"  Estatus SAT: {f.get('estatus_sat')} · Auditoría: {f.get('estado_auditoria')}")
    for c in datos.get("conceptos") or []:
        print(f"  - {c.get('clave_prod_serv')} {c.get('descripcion')} x {c.get('cantidad')} = {c.get('importe')} (IVA {c.get('tasa_iva')})")
    return 0


def _cmd_verdad(opts: dict, args) -> int:
    datos = _peticion(opts, "GET", f"/api/v1/agente/verdad/{args.uuid}")
    if opts.get("json"):
        print(json.dumps(datos, ensure_ascii=False, indent=2))
        return 0
    exp = datos.get("expediente", {})
    print(f"Expediente de verdad · {exp.get('factura_uuid')} · veredicto: {exp.get('veredicto')}")
    if "total_hechos" in exp:
        print(
            f"Hechos: {exp.get('total_hechos')} · confirmados {exp.get('confirmados')} · "
            f"consistentes {exp.get('consistentes')}"
        )
    for h in exp.get("hechos") or []:
        print(
            f"  - {h.get('clave')}: {h.get('veredicto')} "
            f"(verdad={h.get('valor_verdad')!r}, afirmado={h.get('valor_afirmado')!r})"
            + (" [descartado]" if h.get("descartado") else "")
        )
    return 0


def _cmd_acciones(opts: dict, _args) -> int:
    datos = _peticion(opts, "GET", "/api/v1/agente/acciones")
    if opts.get("json"):
        print(json.dumps(datos, ensure_ascii=False, indent=2))
        return 0
    for a in datos.get("acciones") or []:
        print(f"{a.get('codigo')}: {a.get('descripcion')}")
        print(f"  recurso: {a.get('recurso')}")
        print(f"  datos: {json.dumps(a.get('datos', {}), ensure_ascii=False)}")
    return 0


def _cmd_solicitar(opts: dict, args) -> int:
    cuerpo = {
        "accion": args.accion,
        "recurso": args.recurso,
        "descripcion": args.descripcion,
        "datos": json.loads(args.datos) if args.datos else {},
    }
    datos = _peticion(opts, "POST", "/api/v1/agente/solicitudes", cuerpo)
    if opts.get("json"):
        print(json.dumps(datos, ensure_ascii=False, indent=2))
    else:
        s = datos.get("solicitud", {})
        print(f"Solicitud creada: {s.get('id')} (estado {s.get('estado')}, vence {s.get('expira_en')})")
        print("Requiere aprobación de un responsable humano en la PWA de aprobaciones.")
        print(f"Luego: python cli/agente.py esperar {s.get('id')} && python cli/agente.py ejecutar {s.get('id')}")
    return 0


def _estado_solicitud(opts: dict, solicitud_id: str) -> dict:
    return _peticion(opts, "GET", f"/api/v1/agente/solicitudes/{solicitud_id}").get("solicitud", {})


def _cmd_estado(opts: dict, args) -> int:
    s = _estado_solicitud(opts, args.solicitud_id)
    if opts.get("json"):
        print(json.dumps({"solicitud": s}, ensure_ascii=False, indent=2))
    else:
        print(f"Solicitud {s.get('id')}: {s.get('estado')} · {s.get('accion')} · recurso {s.get('recurso')}")
        if s.get("motivo_rechazo"):
            print(f"Motivo del rechazo: {s.get('motivo_rechazo')}")
    return 0


def _cmd_esperar(opts: dict, args) -> int:
    limite = max(1, int(args.tiempo_limite))
    intervalo = max(1, int(args.intervalo))
    inicio = time.monotonic()
    while True:
        s = _estado_solicitud(opts, args.solicitud_id)
        estado = s.get("estado")
        if estado != "pendiente":
            break
        if time.monotonic() - inicio >= limite:
            if opts.get("json"):
                print(json.dumps({"solicitud": s, "tiempo_agotado": True}, ensure_ascii=False, indent=2))
            else:
                print(f"La solicitud {s.get('id')} sigue pendiente tras {limite} s. Un administrador debe aprobarla en la PWA.")
            return 2
        time.sleep(min(intervalo, max(0.2, limite - (time.monotonic() - inicio))))
    if opts.get("json"):
        print(json.dumps({"solicitud": s}, ensure_ascii=False, indent=2))
    else:
        print(f"Solicitud {s.get('id')}: {estado}")
        if estado == "aprobada":
            print(f"Ejecuta: python cli/agente.py ejecutar {s.get('id')}")
        elif estado == "rechazada":
            print(f"Motivo: {s.get('motivo_rechazo') or '(sin motivo)'}")
    return 0 if estado in ("aprobada", "usada") else 3


def _cmd_ejecutar(opts: dict, args) -> int:
    s = _estado_solicitud(opts, args.solicitud_id)
    if s.get("estado") != "aprobada":
        raise ErrorCli(
            f"La solicitud está en estado '{s.get('estado')}'. Solo se ejecuta una solicitud aprobada por un humano."
        )
    accion = s.get("accion")
    datos = _peticion(
        opts, "POST", f"/api/v1/agente/acciones/{accion}", {}, {"X-Solicitud": s.get("id")}
    )
    if opts.get("json"):
        print(json.dumps(datos, ensure_ascii=False, indent=2))
    else:
        print(f"Acción '{accion}' ejecutada con la solicitud {s.get('id')} (consumida, no se puede reusar).")
        exp = (datos.get("resultado") or {}).get("expediente") or {}
        hecho = (datos.get("resultado") or {}).get("hecho") or {}
        if hecho:
            print(f"  Hecho {hecho.get('clave')}: {hecho.get('veredicto')}")
        if exp.get("veredicto"):
            print(f"  Expediente: veredicto {exp.get('veredicto')}")
    return 0


def _extraer_globales(argv: list[str]) -> tuple[dict, list[str]]:
    opts = {"url": None, "clave": None, "json": False}
    resto: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--url", "--clave") and i + 1 < len(argv):
            opts[a[2:]] = argv[i + 1]
            i += 2
        elif a.startswith("--url="):
            opts["url"] = a.split("=", 1)[1]
            i += 1
        elif a.startswith("--clave="):
            opts["clave"] = a.split("=", 1)[1]
            i += 1
        elif a == "--json":
            opts["json"] = True
            i += 1
        else:
            resto.append(a)
            i += 1
    return opts, resto


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    opts, resto = _extraer_globales(list(sys.argv[1:] if argv is None else argv))
    analizador = argparse.ArgumentParser(
        prog="agente.py",
        description="CLI de agente con aprobación humana. Opciones globales: --url URL --clave CLAVE --json",
    )
    ordenes = analizador.add_subparsers(dest="orden", required=True)
    ordenes.add_parser("configurar", help="Guardar URL y clave del agente en el archivo de configuración")
    ordenes.add_parser("perfil", help="Ver empresa, agente y permisos")
    p_facturas = ordenes.add_parser("facturas", help="Listar facturas")
    p_facturas.add_argument("--limite", type=int, default=50)
    p_facturas.add_argument("--offset", type=int, default=0)
    p_facturas.add_argument("--anio", type=int)
    p_facturas.add_argument("--mes", type=int)
    p_factura = ordenes.add_parser("factura", help="Detalle de una factura")
    p_factura.add_argument("uuid")
    p_verdad = ordenes.add_parser("verdad", help="Expediente de la fuente de verdad de una factura")
    p_verdad.add_argument("uuid")
    ordenes.add_parser("acciones", help="Catálogo de acciones que el agente puede solicitar")
    p_solicitar = ordenes.add_parser("solicitar", help="Pedir una acción que un humano debe aprobar")
    p_solicitar.add_argument("accion")
    p_solicitar.add_argument("--recurso", required=True)
    p_solicitar.add_argument("--descripcion", default=None)
    p_solicitar.add_argument("--datos", default=None, help="Objeto JSON con los datos de la acción")
    p_estado = ordenes.add_parser("estado", help="Consultar una solicitud")
    p_estado.add_argument("solicitud_id")
    p_esperar = ordenes.add_parser("esperar", help="Esperar a que un humano resuelva la solicitud")
    p_esperar.add_argument("solicitud_id")
    p_esperar.add_argument("--tiempo-limite", type=int, default=300)
    p_esperar.add_argument("--intervalo", type=int, default=3)
    p_ejecutar = ordenes.add_parser("ejecutar", help="Ejecutar la acción de una solicitud ya aprobada")
    p_ejecutar.add_argument("solicitud_id")

    args = analizador.parse_args(resto)
    try:
        if args.orden == "configurar":
            return _cmd_configurar(opts)
        if args.orden == "perfil":
            return _cmd_perfil(opts, args)
        if args.orden == "facturas":
            return _cmd_facturas(opts, args)
        if args.orden == "factura":
            return _cmd_factura(opts, args)
        if args.orden == "verdad":
            return _cmd_verdad(opts, args)
        if args.orden == "acciones":
            return _cmd_acciones(opts, args)
        if args.orden == "solicitar":
            return _cmd_solicitar(opts, args)
        if args.orden == "estado":
            return _cmd_estado(opts, args)
        if args.orden == "esperar":
            return _cmd_esperar(opts, args)
        if args.orden == "ejecutar":
            return _cmd_ejecutar(opts, args)
    except ErrorCli as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
