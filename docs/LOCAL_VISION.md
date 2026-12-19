# Comprobación visual local

La opción Vision permite leer texto de una ventana y exigir que una línea concreta siga visible antes de pulsar un control. La lectura no concede autorización. El flujo sigue resolviendo el control por Accesibilidad (AX) y comprobando su estado antes y después de la pulsación.

## Prueba en macOS

Se necesitan macOS 14 o posterior, PyObjC, las herramientas de Swift y los permisos de Accesibilidad y Grabación de pantalla para el proceso que ejecuta Mac Maestro. El asistente Swift comprueba el permiso de captura y se detiene si falta.

Para inspeccionar texto, deja un solo documento de prueba de TextEdit en pantalla y despeja su ventana. Ejecuta el comando con el identificador de la aplicación.

```sh
mac-maestro-local --vision com.apple.TextEdit --panel
```

El panel muestra como máximo doce líneas de hasta 128 caracteres, con confianza de al menos 0,90. **El texto puede incluir información privada sin censurar.** Usa un documento sin secretos. Esta operación solo lee la ventana.

Para probar la comprobación previa con el contador de prueba, elige «Sumar uno» y revisa el paso antes de aceptarlo.

```sh
mac-maestro-local --fixture --panel --with-vision --execute
```

En un catálogo se puede indicar la línea exigida en cada paso mediante `vision_text`. Con `--with-vision`, los pasos sin ese campo usan el título del control. Al ejecutar un catálogo o usar `--switches`, prepara la [política local](LOCAL_POLICY.md) con las mismas opciones de Vision. Este ejemplo exige que Vision lea «Increment» y que AX observe el cambio del contador de cero a uno.

```json
{
  "button": "Increment",
  "observe": "Fixture count",
  "before": "0",
  "after": "1",
  "vision_text": "Increment"
}
```

## Cuándo se detiene un paso

1. Tras la aprobación, Mac Maestro comprueba el proceso, la ventana AX y sus dimensiones. Exige una sola ventana normal visible de esa aplicación en el escritorio actual. Si la aplicación está en segundo plano, la línea requerida debe quedar al descubierto.
2. ScreenCaptureKit captura la ventana por identificador y PID. Apple Vision devuelve regiones de texto. Se admiten hasta 256 regiones de entre 1 y 512 caracteres imprimibles. La línea esperada debe tener de 1 a 128 caracteres, sin espacios iniciales ni finales. La comparación usa Unicode NFC y distingue mayúsculas. Se exige una única coincidencia completa con confianza mínima de 0,90. Una segunda coincidencia invalida el paso incluso si tiene poca confianza.
3. Se comprueba que las esquinas y el centro de la línea estén en pantalla y que ninguna ventana superior detectada por Quartz se solape con el rectángulo. Una segunda captura sin OCR debe producir un PNG idéntico. Una animación, un reloj o un cursor de texto intermitente pueden impedir la pulsación.
4. Antes de `AXPress` se vuelve a comprobar la identidad de la ventana, el foco y la visibilidad de la línea. La comprobación sirve para una sola pulsación y caduca a los tres segundos desde el inicio de la segunda captura. Si falla, se detiene el paso. Los pasos anteriores no se deshacen.

El OCR puede omitir texto o agrupar varias palabras. La línea confirma el contexto de la ventana y puede encontrarse lejos del botón. Quartz estima la visibilidad mediante rectángulos. La interfaz todavía puede cambiar entre la última comprobación y la pulsación.

## Recorrido de los datos

El asistente Swift existente limita la captura a una ventana, con un máximo de 1600 píxeles por eje. ScreenCaptureKit puede leer incluso zonas cubiertas de esa ventana. El filtrado de visibilidad se aplica **después** del reconocimiento. El PNG y las regiones OCR pasan por una tubería local del asistente a Python. La comparación entre capturas usa SHA-256 en memoria.

Esta ruta no guarda imágenes ni resultados OCR, no crea identificadores de captura y no envía estos datos al modelo ni por red. El ejecutable Swift compilado sí puede quedar en la caché temporal privada. Se descartan las referencias a la imagen al procesar cada captura, sin garantía de borrado seguro de la memoria. El texto configurado en `vision_text` sí forma parte del catálogo. La aplicación controlada puede hacer sus propias conexiones al ejecutar una acción.

## Pruebas

```sh
python -m pytest -q tests/test_local_vision.py
```

Las pruebas aisladas simulan AX, Quartz y la captura. Para validar los permisos reales, la detección de texto y la integración nativa, ejecuta las dos pruebas manuales anteriores en un Mac.
