# Selector local con MLX

El selector opcional usa un Qwen3 denso preparado para MLX en Apple Silicon. Con el extra de MLX instalado, indica la ruta absoluta de una carpeta ya disponible en disco. La selección por alias exacto sigue disponible sin cargar pesos.

## Carpeta del modelo

- `config.json` con `model_type` igual a `qwen3`. Se rechazan `model_file`, `auto_map` y `trust_remote_code`.
- `tokenizer.json` con los delimitadores de Qwen3.
- Uno o varios archivos `model*.safetensors` con todos los pesos necesarios.
- Se aceptan los enlaces de un snapshot de Hugging Face que apuntan a los blobs del mismo modelo. Los archivos deben estar presentes. Usa almacenamiento local de confianza y evita volúmenes de red y archivos pendientes de sincronización.

La validación preliminar comprueba la estructura. La carga de MLX comprueba la compatibilidad de los pesos. Ninguna de las dos operaciones acredita el origen del modelo.

## Qué procesa el modelo

La plantilla fija solo incluye la petición y la lista ordenada de alias. El selector rechaza marcadores comunes de credenciales, caracteres de control y delimitadores de ChatML. Ese filtro es parcial. Evita introducir credenciales o información privada.

Se permiten hasta 8192 tokens de entrada y 64 de salida. La respuesta debe terminar con un token de fin y contener un objeto JSON con una única propiedad `choice`. El valor puede ser un índice entero empezando en cero o `null` para abstenerse. Una respuesta truncada, ambigua o con campos adicionales impide la selección.

## Límites de privacidad

La implementación usa [load_model](https://github.com/ml-explore/mlx-lm/blob/v0.31.3/mlx_lm/utils.py#L282-L334) y [generate_step](https://github.com/ml-explore/mlx-lm/blob/v0.31.3/mlx_lm/generate.py#L307-L322) de MLX-LM 0.31.3. Carga el tokenizador desde archivo y fija la arquitectura. Así evita la resolución de repositorios, las plantillas suministradas por el modelo y los archivos Python de la carpeta de pesos.

MLX-LM [importa internamente Hugging Face Hub](https://github.com/ml-explore/mlx-lm/blob/v0.31.3/mlx_lm/utils.py#L27-L33). El selector establece modo offline, desactiva la telemetría y el uso implícito de tokens antes de importar esa dependencia. Durante la selección, las variables de entorno y la supresión de diagnósticos de Python se aplican al proceso completo. Se restauran al salir. Esta ruta está pensada para el comando local en un proceso dedicado.

La llamada no arranca un servidor, no abre conexiones de red por cuenta propia y no cambia a un proveedor remoto ante un fallo. Estas medidas no constituyen un aislamiento de red del sistema operativo. Las dependencias instaladas se ejecutan con los permisos del proceso.
