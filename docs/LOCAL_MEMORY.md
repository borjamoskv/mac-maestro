# Memoria local de Mac Maestro

La memoria es opcional. Al omitir `--memory`, Mac Maestro no importa el motor CORTEX ni abre una base de recibos. Los registros sirven para revisar una ejecución. Una aprobación anterior nunca autoriza otro paso.

## Preparar el entorno

Usa el mismo entorno virtual de Mac Maestro y una instalación local de confianza que proporcione `babylon60.bft.cortex_persist_ledger`. El motor es una dependencia externa y no se distribuye con Mac Maestro. No hay un instalador automático ni un servicio MCP que iniciar.

Si tienes el proyecto local del motor y todas sus dependencias de ejecución y compilación en un directorio de ruedas, puedes instalarlo sin consultar índices externos. Desde la raíz de Mac Maestro, adapta ambas rutas.

```sh
.venv/bin/python -m pip install --no-index --find-links /ruta/ruedas /ruta/proyecto-local
```

También se puede usar la ruta a la rueda del motor en lugar de la carpeta de su proyecto. La opción `--doctor` detecta la presencia del paquete. La prueba siguiente confirma que la API de persistencia funciona.

## Probar la escritura y la verificación

Elige una carpeta del usuario en un volumen local, fuera de carpetas sincronizadas y de repositorios. El ejemplo usa una carpeta privada nueva para distinguir el resultado de pruebas anteriores.

```sh
carpeta="$(mktemp -d "$HOME/maestro-prueba.XXXXXXXX")"
base="$carpeta/recibos.sqlite"
.venv/bin/mac-maestro-local --demo --memory "$base"
.venv/bin/mac-maestro-local --verify-memory "$base"
```

La demo del contador de dos pasos registra cuatro eventos en una base nueva. La segunda invocación debe indicar `Eventos comprobados · 4`. Ejecutar la demo de nuevo crea otra ejecución con un identificador nuevo. Reintentar el mismo evento con idéntico identificador, receta, paso y estado es idempotente.

Para usar la memoria en una vista previa, añade `--memory "$base"` al comando de catálogo sin `--execute`. Se muestran hasta ocho estados de esa receta, del más reciente al más antiguo. La vista previa puede inicializar una base vacía, pero no registra pasos. Las huellas de la demo y del panel de prueba llevan prefijos distintos antes del cálculo final. Sus eventos suman en el total de la base y se mantienen separados del historial de una receta real. Usa una base distinta para pruebas y trabajo diario si necesitas contadores independientes.

## Qué se conserva

| Campo | Contenido |
| --- | --- |
| `run_id` | UUID v4 en hexadecimal para una ejecución. |
| `skill_id` | Huella SHA-256 de la receta, con separación para los modos de prueba, de 64 caracteres hexadecimales. |
| `step` | Número de paso de 1 a 8. |
| `status` | Uno de `approved`, `cancelled`, `verified` o `stopped`. |

El motor añade sus metadatos de integridad, tipo de evento, agente, dominio local, orden e instante. Quedan fuera del recibo las peticiones, alias, rutas, nombres de aplicación, textos de pantalla, capturas, audio, transcripciones y claves. La huella permite reconocer ejecuciones de la misma receta y comparar recetas conocidas. Los horarios y frecuencias pueden revelar hábitos.

`approved` se escribe antes de intentar la acción. `verified` indica que se comprobó el resultado del paso. Si falta el resultado tras una aprobación, inspecciona el estado de la aplicación antes de repetir. La escritura de un recibo y la modificación del escritorio son operaciones distintas.

## Límites operativos

- El adaptador solo usa el registro síncrono local de CORTEX. El adaptador no consulta llaves ni abre conexiones. Tampoco descarga modelos ni solicita publicación externa. El CLI instala sus restricciones de red antes de cargar el motor opcional. La clase Python por separado no instala esas restricciones.
- El archivo SQLite se crea con permisos `0600`. La carpeta inmediata debe pertenecer al usuario y estar protegida contra escritura de terceros. Se rechazan archivos compartidos, enlaces, bases ajenas y archivos auxiliares huérfanos. SQLite puede crear ficheros auxiliares WAL y SHM.
- Se verifica la cadena al abrir, antes de añadir eventos bajo el bloqueo de escritura y antes de mostrar estados recientes. `--verify-memory` requiere una base ya inicializada. Si falta el motor o la verificación falla, la operación se detiene sin recurrir a otro almacenamiento.
- La verificación comprueba la coherencia de la cadena conservada. Sin una referencia de confianza externa, no acredita que el fichero completo sea la última versión ni identifica quién pudo reemplazarlo.
- La base carece de cifrado propio y caducidad automática. Para eliminar una sesión de prueba, cierra los procesos que puedan usarla y retira su carpeta privada completa, incluidos los auxiliares y las copias que hayas creado.
