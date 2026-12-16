# Canales e integraciones

La app de escritorio no debe ser la única puerta. La empresa recibe facturas
por correo, por su sistema, en Excel, en una carpeta compartida o por WhatsApp.
Todos esos caminos entran por un **contrato único de ingesta** y pasan por el
mismo cargador, el mismo motor y la misma bitácora.

```
Correo  ─────┐
API / webhook ─┤
Excel / CSV ──┼──▶ Contrato único de ingesta ──▶ Cargador ──▶ Motor de auditoría
Carpeta / SFTP ┤     (archivo + origen + empresa)   dedup y    y trazabilidad
Drive / SharePoint ┘                                procedencia
WhatsApp ─────┘
```

## Reglas de la casa

- **Ningún canal se salta la auditoría.** Cada archivo que llega se registra con
  su origen, empresa, fecha de recepción y huella SHA-256, y sigue el mismo
  camino que si se hubiera subido desde el escritorio.
- **El remitente propone, el XML decide.** Que un correo diga que viene de tal
  proveedor no lo convierte en verdadero; se comprueba RFC, XML y totales.
- **Credenciales solo en el servidor y en la bóveda.** La app de escritorio
  configura el canal, pero nunca guarda la contraseña del correo ni el token
  del sistema externo.
- **Idempotencia por huella.** El mismo archivo que llega dos veces por dos
  canales distintos se procesa una vez y se marca el duplicado.
- **Los trabajos van a la cola.** Correos, descargas de adjuntos y llamadas a
  sistemas externos corren en el worker, con reintentos y registro de errores.

## Canales de entrada

| Canal | Qué entra | Cómo se conecta | Primera versión |
|---|---|---|---|
| Carga desde el escritorio | XML, ZIP, PDF, Excel, CSV | Arrastrar o elegir carpeta; ya existe | Sí |
| Correo | Adjuntos XML, PDF, ZIP, Excel; cuerpo con datos cuando no hay adjunto | Buzón dedicado por empresa o reglas de reenvío; OAuth2 para Gmail y Microsoft 365, IMAP con contraseña de aplicación como respaldo | Sí |
| API y webhooks | XML o PDF en JSON/base64 o multipart; lotes | Clave de API por empresa u OAuth de cliente; webhook firmado con HMAC; clave de idempotencia | Sí |
| Excel y CSV | Facturas, órdenes de compra, pagos, estados de cuenta | Carga manual o carpeta vigilada; mapeo de columnas guardado por empresa y formato | Sí |
| Carpeta compartida o SFTP | Lotes de XML/PDF del ERP o del proveedor | El servidor vigila la carpeta en red; o un agente local mínimo sube lo nuevo | Fase 2 |
| Drive, OneDrive, SharePoint | Archivos en una carpeta en la nube | OAuth con permisos mínimos, lectura de la carpeta elegida | Fase 2 |
| WhatsApp Business | Fotos o PDF de facturas | API oficial con webhook | Fase 3 |
| Conector SAT | CFDI emitidos y recibidos, estatus y complementos | Descarga masiva con e.firma o CIEC de la empresa | Módulo aparte |

Detalles de correo:

- Un buzón por empresa (por ejemplo `facturas@empresa.com`) o una regla que
  reenvíe ahí lo que hoy llega a cada empleado.
- Se leen solo los adjuntos y las cabeceras necesarias; no se guarda el buzón
  completo.
- Remitentes desconocidos entran en cuarentena visible, no se procesan solos.
- Los archivos con macros o ejecutables se rechazan; los Excel se leen como
  datos, nunca se ejecutan.

## Salidas e integraciones

| Salida | Uso |
|---|---|
| API de consulta | El sistema contable o el ERP pregunta estado, hallazgos y detalle de cada factura |
| Webhooks de salida | Avisar al ERP cuando una factura queda lista, bloqueada o cambia de estado |
| Excel, CSV y PDF | Reportes descargables con detalle; formatos de layout para el despacho |
| Correo | Notificaciones internas y, con aprobación previa, avisos a proveedores |
| Exportación contable | Pólizas y balanza al sistema que use el contador, antes de sustituirlo |

## En la app de escritorio

- Pantalla **Canales** con una tarjeta por canal: estado de la conexión, última
  recepción, errores recientes y botón de probar conexión.
- Bandeja de **archivos recibidos** con su origen y resultado; los rechazados
  explican el motivo.
- Asistente para **mapear columnas de Excel** con vista previa de las primeras
  filas y validación antes de confirmar.
- Para correo y Drive: autorizar desde la app en una ventana del navegador del
  sistema y volver al escritorio; el token queda en el servidor.

## Orden de implementación

1. **Contrato único de ingesta** y bitácora de origen (base para todo lo demás).
2. **API de entrada y salida** con claves por empresa y webhook firmado.
3. **Correo** con OAuth2 y un buzón de pruebas, más cuarentena de desconocidos.
4. **Excel y CSV** con plantillas de mapeo guardadas.
5. **Carpetas vigiladas y Drive** para empresas que ya tienen flujo en carpeta
   compartida.
6. **Webhooks de salida y notificaciones** por correo.

## Estado real

Hoy existe la carga de archivos y carpetas desde la consola y el escritorio
futuro (`cargador.py`, con XML, PDF, Excel, CSV y ZIP). No existen aún el
contrato único con bitácora de origen, ni correo, ni API de entrada, ni
webhooks. Este documento fija el diseño para construirlos sobre el cargador
actual.
