# Mac Maestro Local · 0.4.0a1

El comando `mac-maestro-local` controla una aplicación abierta desde un panel nativo o una terminal. Puedes elegir un flujo por su nombre, dictarlo a Whisper o pedir a Qwen3 que seleccione un alias. Apple Vision puede comprobar el contexto antes de cada pulsación. CORTEX-PERSIST conserva recibos mínimos si lo activas.

**Empieza por la demo.** El contador en memoria no abre otras aplicaciones. La prueba nativa usa un contador temporal independiente. Los flujos para tus aplicaciones requieren una política específica y una aprobación manual por paso.

## Preparación

Desde un checkout que contenga esta versión, con Python 3.12 para Apple Silicon, sigue una de estas dos vías. Las funciones de OCR requieren macOS 14 o posterior, Swift y permisos de Accesibilidad y Grabación de pantalla. El micrófono necesita su propio permiso.

### Instalación sin conexión

Prepara en almacenamiento local el proyecto y un directorio con las ruedas de compilación y ejecución para tu versión de Python, macOS y arquitectura. Incluye Hatchling y las dependencias transitivas. Si vas a usar CORTEX, incluye también el paquete local de confianza que proporciona su motor. Sustituye las rutas de ejemplo.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
RUEDAS="$HOME/Modelos/ruedas-mac"
python -m pip --isolated install --disable-pip-version-check --no-index --find-links "$RUEDAS" '.[macos,voice,mlx]'
python -m pip --isolated install --disable-pip-version-check --no-index --find-links "$RUEDAS" /ruta/al/motor-local
python -m pip check
```

### Instalación con descarga de paquetes

Si preparas el entorno con Internet, puedes ejecutar los comandos siguientes. Para probar únicamente AX y el panel basta el extra `macos`. La instalación del motor se detalla en [CORTEX-PERSIST](LOCAL_MEMORY.md).

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install '.[macos,voice,mlx]'
python -m pip check
```

Ninguna de estas opciones incluye pesos entrenados. Coloca en disco un [modelo GGML multilingüe de Whisper](LOCAL_VOICE.md) y un [Qwen3 denso ya convertido para MLX](LOCAL_MLX.md) si quieres usar voz y selección libre. El selector usa archivos locales, sin servidor HTTP ni clave de API.

## Probar de menos a más

```sh
mac-maestro-local --doctor
mac-maestro-local --demo
mac-maestro-local --demo --panel
mac-maestro-local --fixture --panel --with-vision
```

El diagnóstico comprueba que se aplica la restricción de red e indica qué paquetes detecta. No certifica permisos, integridad de modelos ni precisión. La demo de terminal debe verificar dos pasos. El último comando deja revisar el plan de una prueba nativa sin capturar la pantalla ni pulsar.

### Una sesión con todos los componentes

Usa rutas de archivos locales ya presentes. Evita directorios sincronizados. En este ejemplo no se usa el servidor MCP.

```sh
WHISPER="$HOME/Modelos/ggml-base.bin"
QWEN="$HOME/Modelos/Qwen3-8B-4bit"
MEMORIA="$HOME/Library/Application Support/MacMaestro/prueba/recibos.sqlite"
mac-maestro-local --fixture --panel --execute --with-vision \
  --whisper "$WHISPER" --listen 5 --language es \
  --model "$QWEN" --memory "$MEMORIA"
mac-maestro-local --verify-memory "$MEMORIA"
```

1. Autoriza una toma. Espera al indicador del micrófono y di «incrementa dos veces el contador». Para una prueba sin micrófono, sustituye `--listen 5` por `--audio /ruta/orden.wav`.
2. Si el texto coincide con un alias, el selector lo usa directamente. Si requiere interpretación, Qwen3 recibe la petición y la lista de alias. Puede elegir un índice o abstenerse. Ninguna salida del modelo se interpreta como código.
3. Revisa el flujo propuesto. Al ejecutar se compila y abre una app privada de prueba. Acepta el primer paso y cancela el siguiente para comprobar la parada. En otra sesión puedes revisar ambos cambios, 0 → 1 y 1 → 2.
4. Cada paso autorizado exige el texto visible «Increment» y una transición verificable del contador. Si se completan dos pasos en una base nueva, deben aparecer cuatro eventos. Cuando falte el resultado de un paso ya autorizado, inspecciona el estado antes de repetir.

Un fallo de reconocimiento, permisos, modelo, política o memoria solicitada detiene el flujo. No se repiten pulsaciones dudosas ni se deshacen pasos anteriores. En terminal se pide escribir `PULSAR` para cada paso real. La voz nunca concede autorización.

## Controlar una aplicación

- `mac-maestro-local --vision com.apple.TextEdit` muestra hasta 12 líneas de una ventana en un panel. El texto puede incluir información privada. [Condiciones de captura y visibilidad](LOCAL_VISION.md).
- `mac-maestro-local --switches com.apple.TextEdit --panel` intenta descubrir casillas visibles únicas y verificables en una ventana abierta. Una ventana sin casillas compatibles se rechaza. Los nombres de controles en vivo nunca se pasan al modelo. El árbol AX se lee incluso en la vista previa.
- `mac-maestro-local --example > flujos.json` crea una plantilla para un contador ficticio. Sustituye los nombres de prueba por los del destino. Carga la plantilla con `mac-maestro-local --catalog flujos.json --panel`.

| Campo | Qué definir |
|---|---|
| `label` | Alias corto, único y sin datos privados. |
| `bundle_id` | Una aplicación por flujo. |
| `role`, `button` | AXButton o AXCheckBox y título exacto del control. |
| `observe` | Para botones, AXDescription de un AXStaticText único de la misma ventana. Para casillas, el título de la propia casilla. |
| `before`, `after` | Dos valores de AXValue distintos en formato de texto. |
| `vision_text` | Línea de OCR exacta opcional. Con `--with-vision` se usa el título si no la defines. |
| `timeout_ms` | De 1 a 10 000 ms para verificar el resultado. Por defecto 2000. |

El archivo admite 64 KiB, 32 flujos y 8 pasos por flujo como máximo. Cada paso vuelve a identificar la aplicación y vincula su comprobación a una ventana concreta durante ese paso. Evita cambiar de documento entre pasos. El filtro por palabras para acciones delicadas es parcial.

### Autorizar una receta

Para `--catalog` o `--switches` con `--execute`, genera y revisa una [política local](LOCAL_POLICY.md). El ejemplo asume que has definido el alias «Modo lectura» en el catálogo.

```sh
umask 077
mac-maestro-local --catalog flujos.json --choose 'Modo lectura' --with-vision
mac-maestro-local --catalog flujos.json --choose 'Modo lectura' --with-vision \
  --propose-policy > lectura.candidata.json
cat lectura.candidata.json
```

Comprueba la aplicación, la huella y los permisos. Solo si los apruebas, conserva la política en un lugar privado. Para dictar o usar Qwen, habilita expresamente `allow_voice` o `allow_model` según corresponda. La propuesta deja ambos en falso.

```sh
mv -i lectura.candidata.json lectura.json
mac-maestro-local --catalog flujos.json --with-vision --panel --execute --policy lectura.json
```

Cada política cubre un flujo exacto. Se comprueba de nuevo después de cada aprobación. La memoria es optativa. En una vista previa con `--memory` puedes consultar los últimos estados del flujo sin reutilizar aprobaciones.

## Alcance del modo local

- El comando instala una restricción de red de proceso antes de acceder al micrófono, la pantalla, la memoria opcional o los pesos. En macOS usa Seatbelt con `deny network*`. Si la interfaz del sistema no está disponible o se puede abrir un puerto de escucha de prueba en loopback, el comando se detiene. La interfaz de Seatbelt puede variar entre versiones de macOS.
- En Linux la demo portátil necesita libseccomp y bloquea las llamadas a `socket` y `connect`. Los controles adicionales de CPython rechazan consultas de red y aperturas de archivos con nombre `.env` y `.netrc`. Por separado, esos controles de Python no son una barrera contra código malicioso.
- Utiliza un entorno limpio de confianza. La instalación de paquetes, el arranque de Python, los archivos sincronizados, los servicios del sistema, los dispositivos de audio virtuales y las aplicaciones controladas quedan fuera de esta garantía. Una aplicación ya abierta podría sincronizar los cambios que apruebes. Si necesitas aislamiento de toda la máquina, desconéctala de la red durante el uso y controla la sincronización posterior.
- El servidor MCP original, sus clientes y los usos directos de la biblioteca son independientes. No se les aplica el aislamiento del comando. No conectes el servidor a un cliente remoto si el contenido del escritorio debe quedarse en el Mac.

## Pruebas

```sh
python -m pip install '.[macos,dev]'
python -m pytest -q -rs
ruff check .
python -m mypy src/mac_maestro
```

La suite portátil usa datos de prueba, un proceso aislado y dobles de voz, modelo, ventana y AX. Las pruebas del motor real requieren el paquete local de CORTEX. La receta combinada anterior es la prueba de aceptación en el equipo de destino. Revisa los permisos y el foco con el contador privado antes de usar una app real.
