# Una orden de voz local con Whisper

Mac Maestro usa una toma breve para proponer un flujo. La transcripción termina antes de revisar el plan. La voz no puede aprobar una pulsación. Si quieres aislar la prueba del escritorio, usa el contador en memoria con `--demo`.

## Preparar el Mac

Desde la carpeta del proyecto, en un entorno virtual con Python 3.12 para Apple Silicon, instala el extra opcional. Esta preparación puede usar la red para obtener los paquetes.

```sh
python -m pip install '.[macos,voice]'
```

Guarda en un disco local de confianza unos pesos **multilingües** de whisper.cpp en formato GGML, por ejemplo `ggml-base.bin`. El paquete no contiene pesos. Comprueba su procedencia y su integridad antes de cargarlos. El lector comprueba la cabecera y un tamaño mínimo de 512 KiB. Esos controles no autentican el fichero. Evita modelos terminados en `.en.bin` para castellano o euskera.

## Primero, un WAV

Sustituye las rutas por las de tus archivos. Usa una grabación con el alias «Sumar dos» y el idioma por defecto, castellano.

```sh
PESOS="$HOME/Modelos/ggml-base.bin"
mac-maestro-local --demo --whisper "$PESOS" --audio "$HOME/Audio/orden.wav"
```

El lector admite una sola pista mono WAV PCM de 16 bits a 16 000 Hz. El máximo son 30 segundos, 480 000 muestras, con un límite de 1 025 536 bytes para el archivo completo. La ruta WAV no carga el controlador del micrófono. Si el alias no coincide, revisa el idioma, la pronunciación y el nombre del flujo.

## Una toma con el micrófono

```sh
mac-maestro-local --demo --whisper "$PESOS" --listen 5 --language es
```

La primera vez, macOS puede pedir permiso de micrófono para la aplicación que ejecuta el comando. Espera al indicador de micrófono antes de hablar. Los pesos se cargan primero. El dispositivo de entrada predeterminado debe admitir mono PCM16 a 16 kHz. Para euskera, usa `--language eu` y un alias en euskera en tu catálogo.

- Elige una única fuente. `--listen` admite de 1 a 30 segundos enteros. Cada petición abre una toma y cierra la entrada antes de transcribir. No hay escucha permanente.
- Se detiene si falta el modelo, se deniega el acceso, la lectura queda incompleta, hay desbordamiento o el audio contiene únicamente ceros. El ruido y el habla ambigua aún pueden producir texto erróneo. Revisa cada resultado.
- Para ejecutar una receta propia por voz, revisa [la política local](LOCAL_POLICY.md) y el permiso `allow_voice`. Si también se usa un modelo selector, se aplica su permiso independiente. El reconocedor por sí solo no toma decisiones de escritorio.

## Datos y límites

El módulo llama al binding nativo de `pywhispercpp 1.5.1` con una ruta de fichero verificada. Se omite el resolvedor de modelos que puede descargar pesos. El lector WAV y `sounddevice 0.5.6` entregan PCM en memoria. NumPy lo normaliza para Whisper. El módulo no invoca FFmpeg, no abre conexiones HTTP, no emplea claves y no escribe audio, texto ni registros de usuario en disco.

La transcripción, de hasta 512 caracteres imprimibles, pasa en memoria al selector. Si se activa un segundo modelo, este puede recibir el texto de la petición. El selector, la aplicación controlada, el dispositivo de entrada, las carpetas sincronizadas y el sistema operativo tienen sus propios comportamientos. El módulo no controla el intercambio de memoria a disco ni garantiza el borrado físico de cada copia. Para aislar la transcripción, usa un archivo realmente local y la demo sin modelo selector.

## Comprobaciones

```sh
python -m pytest -q tests/test_local_voice.py
```

Las pruebas unitarias usan WAV sintéticos, micrófono simulado y respuestas controladas del binding. En Linux se verificaron además la importación real de la extensión, los parámetros de inferencia y la detección de un fichero que no es un modelo.

La comprobación adicional con Linux seccomp usó el [modelo ficticio de pruebas de whisper.cpp](https://github.com/ggml-org/whisper.cpp/blob/c331e9ca30b539cb5104150cabd654b6d6cd011c/models/for-tests-ggml-tiny.bin), de 575 451 bytes. El SHA-256 verificado fue `c486fb9f14a28b1c1dc252741a431646cc573450c900b9d9c406e10294aa01e6`. Con una senoide de 220 Hz de un segundo, el motor nativo cargó, ejecutó `whisper_full` con retorno 0, obtuvo cero segmentos y liberó el contexto. La CLI rechazó la orden vacía con código 2, sin seleccionar un flujo. El modelo ficticio no se distribuye con el proyecto.

Se confirmó la disponibilidad de paquetes para macOS arm64 con Python 3.12. La transcripción con pesos entrenados, los permisos del Mac, la entrada física y el rendimiento en Metal quedan pendientes de prueba en el equipo de destino.
