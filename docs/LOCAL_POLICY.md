# Política local para las pulsaciones de Mac Maestro

Al ejecutar un flujo propio con `--catalog` o `--switches`, `--policy` identifica la única receta admitida. Cada pulsación sigue necesitando aprobación humana y una comprobación del resultado. La política se evalúa en el proceso local. Este control se limita al ejecutor de flujos de la CLI. El servidor MCP y las llamadas directas a la biblioteca tienen sus propios controles.

## Revisar antes de ejecutar

En una carpeta privada, prepara un catálogo para una aplicación abierta. Elige el alias y revisa el plan. El ejemplo usa un alias ilustrativo.

```sh
umask 077
mac-maestro-local --catalog flujos.json --choose 'Modo lectura'
mac-maestro-local --catalog flujos.json --choose 'Modo lectura' --propose-policy > lectura.candidata.json
cat lectura.candidata.json
```

Comprueba el identificador de aplicación, el control exacto, la ventana y el estado previsto en cada paso. Guarda solo las propuestas que apruebes. Evita sobrescribir una política vigente con una propuesta recién generada.

```sh
mv -i lectura.candidata.json lectura.json
mac-maestro-local --catalog flujos.json --choose 'Modo lectura' --policy lectura.json --execute
```

Para una casilla, sustituye `--catalog flujos.json` por `--switches IDENTIFICADOR_DE_APP` y usa su título exacto. Al invertir el estado inicial cambia la receta. El cambio inverso requiere otra revisión y su propia política.

## Campos obligatorios de la versión 1

| Campo | Alcance |
|---|---|
| `version` | Entero `1`. |
| `bundle_id` | Identificador exacto de una aplicación. Distingue mayúsculas y minúsculas. |
| `recipe_sha256` | 64 dígitos hexadecimales en minúsculas. Incluye alias, aplicación, pasos en orden, controles, estados, plazos y texto para Vision. |
| `require_vision` | Con `true`, cada paso debe especificar `vision_text`. La propuesta activa el requisito si todos los pasos incluyen ese campo con un valor. Con `false` se conservan las comprobaciones visuales de los pasos que las tengan. |
| `allow_voice` | Permite la selección por voz. El valor inicial es `false`. |
| `allow_model` | Permite la selección mediante modelo. El valor inicial es `false`. |

Los permisos de voz y modelo son independientes. Una selección que use los dos requiere ambos permisos. Revisa los [datos que recibe el modelo](LOCAL.md) antes de habilitarlo.

El archivo debe ser un objeto JSON UTF-8 de hasta 4096 bytes, sin claves duplicadas ni campos adicionales. Se requiere un archivo regular del usuario efectivo, sin escritura para el grupo ni para otros. El último componente de la ruta no puede ser un enlace simbólico. Usa un directorio local privado y protege también sus carpetas superiores.

La huella se calcula sobre la receta validada con sus valores predeterminados explícitos. Se serializa en JSON UTF-8 con claves ordenadas, Unicode sin normalizar y sin espacios de formato. Cambiar la sangría del catálogo conserva la huella. Modificar un paso o su posición obliga a revisar el flujo. La huella comprueba la coincidencia con el archivo local. Quien pueda reemplazar la política podrá cambiar esa autorización. El identificador de la aplicación tampoco acredita la identidad del editor o del documento abierto.
