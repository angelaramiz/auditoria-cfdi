"""Verificación local previa a publicar: corre toda la suite del backend y del escritorio.

Uso (desde la raíz del repo, con el Python del proyecto):

    .venv\\Scripts\\python.exe scripts\\verificar.py
    .venv\\Scripts\\python.exe scripts\\verificar.py --solo flujo
    .venv\\Scripts\\python.exe scripts\\verificar.py --e2e

Por omisión:
  * ejecuta `engine/pruebas.py` y todos los `engine/pruebas_*.py` en orden;
  * corre el simulador base y el calificador de referencia fiscal
    (`engine/referencia_eval.py`) contra `engine/referencia/manifiesto_v0.json`;
  * corre los escenarios del Libro de IVA (`engine/iva_libro_eval.py`) contra
    `engine/referencia/iva_libro_escenarios_v0.json`, como paso aparte del
    calificador por factura;
  * con `--solo`, solo corre las pruebas cuyo nombre contiene el filtro y,
    si el filtro coincide con `referencia_fiscal`, también ese paso; un filtro
    que no selecciona ningún paso sale con código distinto de cero;
  * usa la base local de `.env` (o DATABASE_URL si ya está definida);
  * ejecuta en `escritorio/` los chequeos `npm run typecheck`, `npm run test:ota`,
    `npm run test:seguridad` y `npm run build` cuando existen las dependencias
    instaladas;
  * guarda la salida completa de cada paso en una carpeta temporal y muestra
    el resumen al final.

Las E2E de Playwright solo se ejecutan con `--e2e` porque necesitan los
backends locales levantados en los puertos 8080 y 8081.
"""

from __future__ import annotations

import argparse
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time

sys.stdout.reconfigure(encoding="utf-8")
RAIZ = pathlib.Path(__file__).resolve().parent.parent
ESCRITORIO = RAIZ / "escritorio"


def _leer_env_local(ruta: pathlib.Path) -> dict[str, str]:
    valores: dict[str, str] = {}
    if not ruta.exists():
        return valores
    for linea in ruta.read_text(encoding="utf-8", errors="replace").splitlines():
        limpia = linea.strip()
        if not limpia or limpia.startswith("#") or "=" not in limpia:
            continue
        clave, valor = limpia.split("=", 1)
        valores[clave.strip()] = valor.strip().strip('"').strip("'")
    return valores


def _entorno_base() -> dict[str, str]:
    entorno = dict(os.environ)
    # Cada prueba fija su propio servicio y modo; que no herede valores de la terminal.
    for clave in ("AUDITORIA_WORKER_EN_HILO", "AUDITORIA_SERVICIO", "AUDITORIA_PAC_MODO", "AUDITORIA_PAC_SIMULADO_DIR"):
        entorno.pop(clave, None)
    local = _leer_env_local(RAIZ / ".env")
    clave_pg = local.get("POSTGRES_PASSWORD") or entorno.get("POSTGRES_PASSWORD") or ""
    if not entorno.get("POSTGRES_PASSWORD") and clave_pg:
        entorno["POSTGRES_PASSWORD"] = clave_pg
    if not entorno.get("DATABASE_URL") and clave_pg:
        entorno["DATABASE_URL"] = f"postgresql://auditoria:{clave_pg}@127.0.0.1:5433/auditoria"
    entorno.setdefault("PYTHONUTF8", "1")
    entorno.setdefault("PYTHONIOENCODING", "utf-8")
    return entorno


def _ejecutar(
    nombre: str,
    comando: list[str],
    *,
    cwd: pathlib.Path,
    entorno: dict[str, str],
    timeout: int,
    logs: pathlib.Path,
) -> tuple[bool, float, str]:
    inicio = time.perf_counter()
    try:
        resultado = subprocess.run(
            comando,
            cwd=str(cwd),
            env=entorno,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        salida = resultado.stdout or ""
        codigo = resultado.returncode
    except subprocess.TimeoutExpired as error:
        salida = (error.stdout or "") if isinstance(error.stdout, str) else ""
        salida += f"\n[tiempo límite de {timeout}s agotado]\n"
        codigo = 124
    except OSError as error:
        salida = f"No se pudo ejecutar {comando[0]}: {error}\n"
        codigo = 127
    duracion = time.perf_counter() - inicio
    (logs / f"{nombre}.log").write_text(salida, encoding="utf-8", errors="replace")
    return codigo == 0, duracion, salida


def main(argv: list[str] | None = None) -> int:
    analizador = argparse.ArgumentParser(description="Verificación local previa a publicar.")
    analizador.add_argument("--timeout", type=int, default=600, help="Segundos máximos por prueba (omisión 600).")
    analizador.add_argument("--solo", default=None, help="Filtra las pruebas del backend y, si coincide, referencia_fiscal o libro_iva_escenarios (ej. flujo). Un filtro sin pasos o de solo espacios falla.")
    analizador.add_argument("--sin-escritorio", action="store_true", help="No ejecuta typecheck, test:ota, test:seguridad ni build.")
    analizador.add_argument("--e2e", action="store_true", help="Incluye las E2E de escritorio (requieren backends 8080/8081).")
    analizador.add_argument("--logs", default="", help="Carpeta para los registros (por omisión una temporal).")
    opciones = analizador.parse_args(argv)

    entorno = _entorno_base()
    if not entorno.get("DATABASE_URL"):
        print("Aviso: no hay DATABASE_URL ni POSTGRES_PASSWORD en .env; las pruebas con base fallarán.")
    logs = pathlib.Path(opciones.logs) if opciones.logs else pathlib.Path(tempfile.mkdtemp(prefix="auditoria_verificacion_"))
    logs.mkdir(parents=True, exist_ok=True)

    pruebas = [RAIZ / "engine" / "pruebas.py"] + sorted((RAIZ / "engine").glob("pruebas_*.py"))
    pruebas = [p for p in pruebas if p.exists()]
    filtro = ""
    if opciones.solo is not None and not opciones.solo.strip():
        print(
            f"Ningún paso coincide con --solo {opciones.solo!r}; "
            "no se ejecutó ninguna prueba.",
            file=sys.stderr,
        )
        return 1
    if opciones.solo:
        filtro = opciones.solo.strip().lower()
        pruebas = [p for p in pruebas if filtro in p.stem.lower()]

    hay_manifiesto = (RAIZ / "engine" / "referencia" / "manifiesto_v0.json").exists()
    hay_escenarios = (RAIZ / "engine" / "referencia" / "iva_libro_escenarios_v0.json").exists()
    # Con --solo, cada paso extra solo corre si el filtro coincide con su
    # nombre; sin --solo corren siempre.
    corre_referencia = hay_manifiesto and (not filtro or filtro in "referencia_fiscal")
    corre_libro = hay_escenarios and (not filtro or filtro in "libro_iva_escenarios")
    if filtro and not pruebas and not corre_referencia and not corre_libro:
        print(
            f"Ningún paso coincide con --solo {opciones.solo!r}; "
            "no se ejecutó ninguna prueba.",
            file=sys.stderr,
        )
        return 1

    resultados: list[tuple[str, bool, float]] = []
    print(f"Verificación local de auditoria-cfdi ({len(pruebas)} prueba(s) de backend)")
    print(f"Python: {sys.executable}")
    print(f"Registros: {logs}\n")
    for indice, prueba in enumerate(pruebas, 1):
        print(f"[{indice}/{len(pruebas)}] {prueba.name} ...", end=" ", flush=True)
        ok, duracion, salida = _ejecutar(
            prueba.stem,
            [sys.executable, str(prueba)],
            cwd=RAIZ,
            entorno=entorno,
            timeout=opciones.timeout,
            logs=logs,
        )
        resultados.append((prueba.name, ok, duracion))
        print(f"{'OK' if ok else 'FALLA'} ({duracion:.1f}s)", flush=True)
        if not ok:
            cola = [linea for linea in salida.splitlines() if linea.strip()][-25:]
            for linea in cola:
                print(f"    {linea}")

    # Calificador de referencia fiscal (paso 8): simulador base + manifiesto.
    if corre_referencia:
        print("\nReferencia fiscal")
        print("  referencia_fiscal ...", end=" ", flush=True)
        simulacion = logs / "referencia_simulacion.json"
        ok_sim, dur_sim, salida_sim = _ejecutar(
            "referencia_simulador",
            [sys.executable, str(RAIZ / "engine" / "simulador.py"), "--json", str(simulacion)],
            cwd=RAIZ / "engine",
            entorno=entorno,
            timeout=opciones.timeout,
            logs=logs,
        )
        if ok_sim:
            ok_ref, duracion, salida = _ejecutar(
                "referencia_fiscal",
                [
                    sys.executable,
                    str(RAIZ / "engine" / "referencia_eval.py"),
                    "--manifiesto",
                    str(RAIZ / "engine" / "referencia" / "manifiesto_v0.json"),
                    "--resultados",
                    str(simulacion),
                ],
                cwd=RAIZ / "engine",
                entorno=entorno,
                timeout=opciones.timeout,
                logs=logs,
            )
            duracion += dur_sim
        else:
            ok_ref, duracion, salida = False, dur_sim, salida_sim
        resultados.append(("referencia_fiscal", ok_ref, duracion))
        print(f"{'OK' if ok_ref else 'FALLA'} ({duracion:.1f}s)", flush=True)
        if not ok_ref:
            for linea in [l for l in salida.splitlines() if l.strip()][-25:]:
                print(f"    {linea}")

    # Escenarios del Libro de IVA (paso propio): no se mezcla con el
    # calificador por factura ni cambia el cálculo del libro.
    if corre_libro:
        print("\nLibro de IVA (escenarios)")
        print("  libro_iva_escenarios ...", end=" ", flush=True)
        ok_libro, duracion_libro, salida_libro = _ejecutar(
            "libro_iva_escenarios",
            [
                sys.executable,
                str(RAIZ / "engine" / "iva_libro_eval.py"),
                "--escenarios",
                str(RAIZ / "engine" / "referencia" / "iva_libro_escenarios_v0.json"),
            ],
            cwd=RAIZ / "engine",
            entorno=entorno,
            timeout=opciones.timeout,
            logs=logs,
        )
        resultados.append(("libro_iva_escenarios", ok_libro, duracion_libro))
        print(f"{'OK' if ok_libro else 'FALLA'} ({duracion_libro:.1f}s)", flush=True)
        if not ok_libro:
            for linea in [l for l in salida_libro.splitlines() if l.strip()][-25:]:
                print(f"    {linea}")

    pasos_escritorio: list[tuple[str, list[str]]] = []
    if not opciones.sin_escritorio and ESCRITORIO.exists():
        npm = shutil.which("npm.cmd") or shutil.which("npm")
        if npm and (ESCRITORIO / "node_modules").exists():
            pasos_escritorio = [
                ("escritorio:typecheck", [npm, "run", "typecheck"]),
                ("escritorio:test:ota", [npm, "run", "test:ota"]),
                ("escritorio:test:seguridad", [npm, "run", "test:seguridad"]),
                ("escritorio:build", [npm, "run", "build"]),
            ]
            if opciones.e2e:
                pasos_escritorio.append(("escritorio:e2e", [npm, "run", "e2e"]))
        else:
            print("\nAviso: no hay npm o node_modules en escritorio/; se omiten los chequeos del escritorio.")

    if pasos_escritorio:
        print("\nEscritorio")
        for nombre, comando in pasos_escritorio:
            print(f"  {nombre} ...", end=" ", flush=True)
            ok, duracion, salida = _ejecutar(
                nombre.replace(":", "_"),
                comando,
                cwd=ESCRITORIO,
                entorno=entorno,
                timeout=opciones.timeout,
                logs=logs,
            )
            resultados.append((nombre, ok, duracion))
            print(f"{'OK' if ok else 'FALLA'} ({duracion:.1f}s)", flush=True)
            if not ok:
                cola = [linea for linea in salida.splitlines() if linea.strip()][-20:]
                for linea in cola:
                    print(f"    {linea}")

    fallos = [nombre for nombre, ok, _ in resultados if not ok]
    if not resultados:
        print("\nNo se ejecutó ningún paso; nada que dar por aprobado.", file=sys.stderr)
        return 1
    print("\nResumen")
    for nombre, ok, duracion in resultados:
        print(f"  {'ok   ' if ok else 'FALLA'} {nombre:<42} {duracion:6.1f}s")
    print(f"\n{len(resultados) - len(fallos)}/{len(resultados)} paso(s) en verde.")
    print(f"Registros completos en: {logs}")
    if fallos:
        print("Fallaron: " + ", ".join(fallos))
        return 1
    print("Verificación completa en verde.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
