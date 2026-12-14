"""Responsables simulados: quién recibe cada hallazgo y qué mensaje se le manda.

Un hallazgo que nadie recibe no sirve de nada. El motor ya dice quién es el
causante de cada falla (proveedor, interno, fiscalista, sistema) y qué hacer.
Aquí eso se convierte en un aviso en español claro, dirigido a un responsable.

En el simulador los responsables son bandejas de salida. Cuando se conecten los
agentes de OpenBot, esta misma estructura es la que se les entrega: un aviso
por hallazgo, con la factura, el dato esperado, el encontrado y la acción.
"""

from __future__ import annotations

from dataclasses import dataclass, field

ACTORES: dict[str, str] = {
    "proveedor": "Proveedor (emisor de la factura)",
    "interno": "Compras y tesorería",
    "fiscalista": "Fiscalista",
    "sistema": "Sistema",
}


@dataclass
class Aviso:
    caso: str
    uuid: str
    actor: str
    rol: str
    codigo: str
    gravedad: str
    texto: str
    accion: str

    def linea(self) -> str:
        return f"[{self.gravedad}] {self.rol} <- {self.texto} {self.accion}".strip()


@dataclass
class Bandeja:
    """Lo que recibió cada responsable en una corrida."""

    por_actor: dict[str, list[Aviso]] = field(default_factory=dict)

    def entregar(self, aviso: Aviso) -> None:
        self.por_actor.setdefault(aviso.actor, []).append(aviso)

    def total(self) -> int:
        return sum(len(avisos) for avisos in self.por_actor.values())


def avisos_de(auditoria, caso: str) -> list[Aviso]:
    """Un aviso por cada hallazgo, dirigido a quien lo puede resolver."""
    salida: list[Aviso] = []
    for hallazgo in auditoria.hallazgos:
        actor = hallazgo.causante if hallazgo.causante in ACTORES else "sistema"
        texto = (
            f"Factura {auditoria.uuid[:8]}: {hallazgo.mensaje} "
            f"Esperado: {hallazgo.esperado}. Encontrado: {hallazgo.encontrado}."
        )
        salida.append(
            Aviso(
                caso=caso,
                uuid=auditoria.uuid,
                actor=actor,
                rol=ACTORES[actor],
                codigo=hallazgo.codigo,
                gravedad=hallazgo.gravedad,
                texto=texto,
                accion=hallazgo.accion,
            )
        )
    return salida


def verificar_avisos(auditoria, avisos: list[Aviso]) -> list[str]:
    """El responsable comprueba que le avisaron bien: uno a uno, sin sobras."""
    problemas: list[str] = []
    if len(avisos) != len(auditoria.hallazgos):
        problemas.append(
            f"se generaron {len(avisos)} avisos para {len(auditoria.hallazgos)} hallazgos"
        )
    for hallazgo in auditoria.hallazgos:
        coinciden = [
            a for a in avisos if a.codigo == hallazgo.codigo and a.actor == hallazgo.causante
        ]
        if len(coinciden) != 1:
            problemas.append(
                f"{hallazgo.codigo}: {len(coinciden)} avisos para {hallazgo.causante}, se esperaba 1"
            )
        elif not coinciden[0].texto.strip():
            problemas.append(f"{hallazgo.codigo}: aviso sin texto")
    return problemas
