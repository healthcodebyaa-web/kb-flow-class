# Kettlebell Flow · HealthCode

Inscripciones para el domingo **20 de diciembre de 2026**, en **Parque Santa Paula, Cra. 14A #110-08, Bogotá**. Hay dos clases: **9:00–10:00 y 10:00–11:00**, con **18 cupos por horario**. Valor: **$10.000 COP**, sin camiseta ni hidratación.

El diseño incorpora el cerebro de HealthCode grabado en la kettlebell y un bloque de alianza con ROUTE · Fitness & Well-being Studio, con las tres franjas de color del flyer final.

La página incluye el formulario público y un panel privado para revisar datos y comprobantes, confirmar cupos, cambiar horarios, eliminar inscripciones y restaurarlas cuando haya disponibilidad. Los cupos se actualizan cada 15 segundos; confirmar una inscripción no descuenta dos veces el mismo cupo.

## Ejecutar en tu computador

Requiere **Python 3.10 o superior**. Para el modo local no necesitas instalar paquetes.

```bash
cd /ruta/a/kb-flow
python3 server.py
```

También puedes hacer doble clic en `iniciar.command` en Mac.

- Página pública: **http://127.0.0.1:4173/**
- Página privada: **http://127.0.0.1:4173/admin**

Para abrir la página privada, primero deja el servidor ejecutándose y luego abre esa dirección en el navegador. No abras `admin.html` directamente: el panel necesita el servidor para iniciar sesión y consultar los datos.

Al iniciar por primera vez, se crea una contraseña aleatoria en **`data/admin-access.txt`**. Abre ese archivo localmente, copia la contraseña e inicia sesión. Usa **Cambiar contraseña** dentro del panel para elegir la tuya; se eliminará el archivo de acceso inicial. El formulario público no tiene un enlace al panel.

Si olvidaste tu contraseña local:

```bash
python3 server.py --set-admin-password
```

El comando pide la nueva contraseña sin mostrarla en pantalla. Después entra de nuevo a `/admin`. Si cambias el código Python o `event.json`, detén el servidor con `Ctrl+C` y vuelve a ejecutarlo.

## Comprobantes: un solo pantallazo PNG

Se admite **exactamente un archivo PNG de hasta 3 MB**, tanto localmente como en Vercel. No se admiten JPG, WebP, PDF ni PNG animados. Cambiar el nombre o la extensión de otro archivo no permite subirlo.

La validación comprueba firma PNG, estructura, CRC de los bloques, dimensiones, filtros y datos comprimidos. El máximo es **6000 píxeles por lado y 16 megapíxeles**. La descompresión se verifica en bloques de 64 KiB; no se crea en memoria un mapa de bits completo. Si el pantallazo pesa más de 3 MB, recórtalo o guarda una versión PNG más pequeña.

El servidor rechaza múltiples archivos, archivos dañados y envíos excesivos antes de guardar la inscripción. El formulario también aplica el límite, pero la validación del servidor es la que decide. Subir un comprobante no valida el pago: queda pendiente de revisión por ti.

Este límite deja margen por debajo de los **4,5 MB por solicitud** del funcionamiento estándar de Vercel. Véase [límites de Vercel Functions](https://vercel.com/docs/functions/limitations#request-body-size). Los controles reducen el consumo de memoria; la disponibilidad también depende de Vercel y la base de datos.

## Subir a Vercel

El proyecto ya incluye `vercel.json`, la función Python `api/index.py`, dependencias y reglas de exclusión de archivos privados. No requiere un frontend Node ni compilar JavaScript.

**Para Vercel se usa PostgreSQL persistente.** Allí se guardan las inscripciones, los PNG, la contraseña derivada, las sesiones y los intentos de acceso. No se usa SQLite ni `/tmp` para guardar datos de producción; los datos continúan disponibles al reiniciar o cambiar de instancia.

### 1. Preparar tu acceso privado

Desde la carpeta del proyecto:

```bash
python3 scripts/prepare_vercel.py
```

Se crea **`data/vercel.env`**, con permisos de solo propietario. Contiene el hash de tu contraseña local y un espacio para la conexión PostgreSQL. No se imprime la contraseña ni se modifica el acceso local. Si ya existe, el comando conserva el archivo.

**No subas `data/vercel.env`, `data/`, `.env` ni comprobantes al repositorio.** Están excluidos de Git y del despliegue. El contenido de ese archivo se configura como variables privadas de Vercel.

### 2. Crear el proyecto y conectar PostgreSQL

1. Sube el código a tu repositorio Git e impórtalo en Vercel.
2. Selecciona **Framework Preset: Other** y usa la raíz de este repositorio. La configuración de build y salida está en `vercel.json`.
3. En **Storage / Marketplace**, conecta una base PostgreSQL, por ejemplo Neon. Usa una conexión con pooling y TLS. [Integraciones de almacenamiento de Vercel](https://vercel.com/docs/marketplace-storage).
4. En **Settings → Environment Variables**, configura las variables siguientes en el entorno de producción antes de desplegar o vuelve a desplegar después de configurarlas.

| Variable | Valor |
| --- | --- |
| `DATABASE_URL` | URL PostgreSQL del proveedor, con `sslmode=require` o `sslmode=verify-full`. Preferiblemente la conexión con pooling. |
| `ADMIN_PASSWORD_HASH` | Copia el JSON completo que aparece después de `ADMIN_PASSWORD_HASH=` en tu archivo privado `data/vercel.env`, sin agregar comillas externas. |

`ADMIN_PASSWORD_HASH` establece la contraseña inicial solo cuando la base aún no tiene administrador. Si cambias la contraseña desde el panel, queda guardada en PostgreSQL y se conserva al volver a desplegar.

Usa bases independientes para **Preview** y **Production** si habilitas vistas previas. Así las pruebas no cambian los cupos de producción. No configures secretos con prefijos públicos como `NEXT_PUBLIC_`.

### 3. Desplegar y abrir el panel privado

Pulsa **Deploy** en Vercel. La primera solicitud prepara el esquema de PostgreSQL automáticamente; las siguientes usan los datos guardados. Si faltan variables o la conexión no está disponible, el sitio responde con un error temporal y no guarda datos en un almacenamiento efímero.

Una vez publicado:

- Página pública: **`https://TU-PROYECTO.vercel.app/`**
- Página privada: **`https://TU-PROYECTO.vercel.app/admin`**

Para ejecutar el panel privado publicado **no necesitas mantener tu computador ni `server.py` encendidos**. Abre `/admin` en tu dominio, inicia sesión con la contraseña que preparaste y revisa la lista. Las cookies del panel publicado requieren HTTPS. Nunca compartas la contraseña ni el archivo de variables.

Este trabajo prepara el despliegue; no crea una base remota ni publica automáticamente en tu cuenta de Vercel.

### 4. Datos anteriores y comprobación de la base

Si ya tienes inscripciones guardadas localmente, instálate las dependencias en un entorno virtual y configura `DATABASE_URL` y `ADMIN_PASSWORD_HASH` como variables de entorno de tu terminal. No pegues credenciales en comandos que vayas a compartir.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 scripts/cloud_data.py
python3 scripts/cloud_data.py --import-local data
```

La importación requiere una base de destino sin inscripciones y es una sola transacción: no sobrescribe registros existentes ni modifica la copia local. Conserva nombres, códigos, horarios, precios originales y estados. Si hay comprobantes antiguos que no son PNG o superan los límites, rechaza la importación completa para que los revises primero.

Para restablecer la contraseña **publicada** si la olvidas, configura las variables de producción en tu terminal y ejecuta:

```bash
python3 scripts/cloud_data.py --reset-password
```

El comando pide la nueva contraseña y cierra todas las sesiones del panel publicado. El comando `server.py --set-admin-password` solo cambia la contraseña de tu modo local.

## Uso del panel y cupos

- **Revisar:** muestra nombre, celular, código, horario, fecha, valor registrado, estado y el comprobante. El PNG se puede ver dentro del detalle o abrir en otra pestaña protegida.
- **Confirmar y reservar cupo:** úsalo cuando hayas revisado el pago. Las pendientes ya reservan un cupo, por lo que confirmarlas no ocupa otro.
- **Guardar horario:** permite cambiar una persona a otra clase si tiene espacio.
- **Eliminar y liberar cupo:** requiere confirmación. El registro pasa a Eliminadas y libera su lugar; su comprobante se conserva.
- **Restaurar y confirmar:** recupera una inscripción eliminada solo si hay cupo y la clase no comenzó.

Un mismo celular puede usarse en varias inscripciones, incluso para el mismo horario. Cada envío crea una inscripción independiente, con su propio código y comprobante, y ocupa un cupo. Las inscripciones canceladas se pueden restaurar desde el panel o se puede crear una nueva desde el formulario. Los cambios se comprueban dentro de transacciones para impedir sobrecupos incluso con solicitudes simultáneas. Las inscripciones antiguas sin horario se pueden asignar desde el panel.

Al iniciar el servidor local o atender la primera visita después de desplegar en Vercel, se elimina automáticamente la restricción anterior de celular por fecha. Se conservan las inscripciones y los comprobantes existentes.

Las sesiones duran ocho horas. Cerrar sesión o cambiar la contraseña revoca el acceso a datos y comprobantes. En Vercel las sesiones se comparten entre instancias; en el modo local, reiniciar el servidor cierra las sesiones.

## Datos locales y exportación

El modo local conserva SQLite en `data/registrations.sqlite3` y los PNG en `data/receipts/`. Para respaldar el modo local, detén el servidor y copia toda `data/`. El modo Vercel necesita los respaldos de tu proveedor PostgreSQL, ya que el contenido de producción está allí.

Para exportar las inscripciones locales a CSV:

```bash
python3 server.py --export exports/inscripciones.csv
```

Los registros y comprobantes nunca se sirven como archivos públicos. El endpoint que muestra un comprobante exige una sesión privada activa y usa `Cache-Control: no-store`.

## Configuración del encuentro

`event.json` define fecha, zona horaria, precio y capacidad. `payment_instructions` contiene las instrucciones para transferir por Bre-B a la llave `healthcodebyaa@gmail.com`. Se muestran antes de adjuntar el comprobante y también están visibles sin JavaScript. Si cambias datos del evento, actualiza también los textos de `index.html`, y reinicia el servidor local o vuelve a desplegar en Vercel.

## Pruebas

Pruebas locales sin dependencias ni acceso a la base real:

```bash
python3 -m unittest discover -s tests -v
node --check src/main.js
node --check src/admin.js
```

Para ejecutar también las pruebas PostgreSQL instala `requirements.txt` y configura **`TEST_POSTGRES_URL`** con una base temporal llamada `healthcode_test`, accesible solo en `127.0.0.1` o `localhost`. Las pruebas crean y eliminan esquemas aislados; no uses la base de producción. Luego ejecuta el mismo comando de unittest con el Python del entorno virtual.

Las pruebas cubren PNG dañados, múltiples archivos, límite de 3 MB, dimensiones excesivas y archivos comprimidos maliciosos. También comprueban que validar una imagen de 16 megapíxeles usa menos de 2 MB adicionales en las asignaciones que mide `tracemalloc`, además de sesiones entre instancias, CSRF, persistencia y reservas concurrentes. Esto mide la validación PNG, no la memoria total del proceso ni garantiza la disponibilidad de los proveedores.
