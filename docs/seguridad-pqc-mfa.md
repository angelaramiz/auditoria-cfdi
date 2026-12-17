# Seguridad: criptografía híbrida post-cuántica y autorización temporal

Complemento de [arquitectura-escritorio-servidor.md](arquitectura-escritorio-servidor.md).
Aplica al backend, a la app de escritorio y a la bóveda de secretos.

## Principios

- **Híbrido primero:** cada intercambio de llaves y cada firma combina un
  algoritmo clásico probado (X25519, Ed25519) con uno post-cuántico del NIST
  (ML-KEM-768 de FIPS 203, ML-DSA-65 de FIPS 204). Si uno falla, el otro sigue
  protegiendo; si aparece un ataque cuántico, el clásico aún aguanta.
- **Nada de criptografía casera:** se usan bibliotecas y KMS reconocidos.
- **Agilidad criptográfica:** cada texto cifrado, llave y firma lleva su
  identificador de algoritmo y versión de llave. Cambiar de algoritmo no debe
  requerir reescribir datos: se descifra con el viejo y se vuelve a cifrar con
  el nuevo.
- **La e.firma ante el SAT no cambia:** el SAT valida su esquema propio. Lo que
  protegemos es la e.firma dentro de nuestro sistema y todo lo que viaja entre
  el escritorio y el servidor.
- **AES-256 y el hash de contraseñas se quedan:** AES-256 sigue siendo fuerte
  frente a cómputo cuántico conocido; las contraseñas se guardan con Argon2id o
  scrypt. Lo que se migra a post-cuántico son el intercambio de llaves y las
  firmas, no la cifra simétrica.

## Dónde entra la criptografía post-cuántica

| Capa | Qué se protege | Diseño |
|---|---|---|
| Transporte escritorio a servidor | Todo el tráfico, en especial la carga de e.firma y descargas | TLS 1.3 con intercambio híbrido X25519 + ML-KEM-768 en el proxy o en el servidor; la app lleva su propio motor TLS actualizado |
| Carga de la e.firma | El archivo .key y .cer antes de llegar al servidor | Sobre adicional a nivel de aplicación: se cifra con AES-256-GCM y la llave se envuelve con KEM híbrido contra la llave pública del servidor |
| Datos guardados | e.firma, CIEC, llaves de PAC, XML, PDF y datos por empresa | Cifrado en sobre: cada empresa tiene su llave de datos y esa llave se protege con la llave maestra del KMS; al envolver se usa KEM híbrido cuando la biblioteca lo permita |
| Integridad de la bitácora | Registro de accesos y cambios | Cada entrada se encadena por hash y se firma en híbrido Ed25519 + ML-DSA-65; así una alteración se detecta aunque llegue cómputo cuántico |
| Actualizaciones de la app | El instalador que se descarga el cliente | Firma híbrida del paquete y verificación en la app antes de instalar |

Prioridad práctica: la **confidencialidad a largo plazo** es lo urgente. Un
atacante puede guardar hoy el tráfico cifrado y descifrarlo cuando tenga un
equipo cuántico; por eso el transporte y el cifrado en reposo de la e.firma y
los XML son lo primero. Las firmas post-cuánticas pueden esperar a la bitácora.

## Autorización temporal con MFA para cambios sensibles

La sesión normal no basta para tocar lo delicado. Cada operación sensible pide
un **token de autorización temporal**, parecido a la confirmación de un banco:

1. La app pide la operación (por ejemplo, cambiar la e.firma de la empresa).
2. El servidor pide un segundo factor fresco: passkey o WebAuthn primero, app
   de códigos (TOTP) después, correo o aviso push como último recurso.
3. El servidor emite un token opaco aleatorio de 256 bits, guardado solo como
   hash, con estas ataduras:
   - usuario y sesión que lo pidieron;
   - empresa sobre la que actúa;
   - acción exacta permitida, por ejemplo `fiel:reemplazar`;
   - huella del contenido, por ejemplo el SHA-256 del nuevo paquete .cer y
     .key, para que nadie cambie el archivo a mitad del trámite;
   - vigencia de 5 minutos y un solo uso, con límite de intentos.
4. La operación se ejecuta solo con ese token, y cada solicitud, aprobación y
   rechazo queda en la bitácora.
5. Para e.firma, CIEC y borrado de datos se agrega **regla de cuatro ojos**:
   un administrador solicita y otro distinto aprueba con su propio MFA.

| Operación sensible | MFA fresco | Segundo aprobador | Vigencia |
|---|---|---|---|
| Alta, cambio o baja de e.firma | Sí | Sí | 5 minutos, un uso |
| Alta o cambio de CIEC o llaves de PAC | Sí | Sí | 5 minutos, un uso |
| Respaldo cifrado de la e.firma para custodia del cliente | Sí, con motivo escrito | Sí | 5 minutos, un uso |
| Exportación masiva de XML o PDF | Sí, con motivo escrito | No | 5 minutos |
| Cambiar reglas contables, tolerancias o Setup | Sí | Opcional: fiscalista y administrador | 10 minutos |
| Crear usuarios o cambiar permisos | Sí | No | 10 minutos |
| Desactivar bitácora, rotar llaves, borrar empresa | Sí | Sí | 5 minutos, un uso |

- El desbloqueo con huella o llavero del sistema operativo en el escritorio es
  comodidad local, no sustituye el MFA del servidor.
- La llave privada de la e.firma nunca se muestra ni se descarga al escritorio
  en el flujo normal; solo el worker de descarga la descifra en memoria.
- Procedimiento de emergencia con dos responsables, registro y aviso al
  cliente, probado cada trimestre.

## Orden de implementación

1. **Autorización temporal y MFA** junto con la API real de usuarios y
   permisos. No depende de la criptografía post-cuántica y es lo que más
   protege desde el primer día.
2. **Cifrado en reposo con agilidad criptográfica** y envoltura híbrida de
   llaves cuando la biblioteca y el KMS elegidos lo soporten.
3. **TLS híbrido** en el proxy y en la app; verificar compatibilidad con un
   servidor de pruebas antes de prometerlo en el contrato.
4. **Firma híbrida de la bitácora** y del instalador.
5. **Revisión anual** de bibliotecas, estándares NIST y soporte del proveedor.

## Estado real

La autorización temporal con MFA (TOTP y passkeys WebAuthn ES256), el bloqueo
por intentos fallidos, la recuperación de contraseña y la bitácora ya funcionan
en la API (`engine/api.py`, ver [api-identidad.md](api-identidad.md)). Las
sesiones usan tokens opacos y las contraseñas scrypt.

Avance de M5 ya implementado y probado (`engine/pruebas_boveda.py`):

- **Bóveda de secretos** (`/api/v1/boveda/secretos`): e.firma, CIEC y llaves
  del PAC se guardan cifradas con el sobre híbrido X25519+ML-KEM-768 /
  AES-256-GCM. La API solo devuelve metadatos y huella SHA-256; guardar o
  borrar exige token temporal `X-Autorizacion` atado a `boveda:<tipo>` y regla
  de cuatro ojos. La e.firma que usa la descarga directa del SAT se guarda en
  el secreto `fiel` como paquete JSON con `.cer`, `.key` y contraseña; el
  servidor lo descifra y valida al vuelo sin exponerlo en la API ni en la
  bitácora (ver [modulo-sat.md](modulo-sat.md)).
- **Bitácora encadenada y firmada**: cada evento nuevo guarda `hash_previo`,
  `hash` y firma híbrida Ed25519+ML-DSA-65; `GET /api/v1/bitacora/verificar`
  recalcula la cadena y detecta alteraciones.
- Configuración de canales cifrada con la misma bóveda (M4).

Falta de M5: TLS híbrido verificado en el proxy real, rotación de llaves con
re-cifrado masivo, llave maestra en KMS/HSM externo al servidor y firma de los
instaladores de escritorio. La bóveda usa la llave de `AUDITORIA_BOVEDA_LLAVE`
(o la derivada local en desarrollo).
