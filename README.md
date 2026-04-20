# Storage Audit Live

Proyecto local para escanear almacenamiento del equipo y ver el avance en vivo desde una interfaz HTML.

## Qué cambió frente a la versión anterior

La versión anterior generaba un reporte al final, pero no mostraba avance durante el proceso.

Esta versión hace esto:

- inicia el escaneo desde el navegador
- muestra progreso en vivo
- deja cancelar el proceso
- escanea varias rutas por defecto
- genera resultados en la misma interfaz
- además guarda un snapshot en:
  - `output/latest_report.json`
  - `output/latest_report.html`

## Requisitos

- Python 3.10 o superior
- Dependencias en `requirements.txt`

## Instalación

### Windows
```bash
python -m pip install -r requirements.txt
python app.py
```

### Linux / macOS
```bash
python3 -m pip install -r requirements.txt
python3 app.py
```

También puedes usar:

### Windows
```bash
start_app.bat
```

### Linux / macOS
```bash
bash start_app.sh
```

## Uso

1. Ejecuta `python app.py`
2. Abre `http://127.0.0.1:8765`
3. Revisa o ajusta las rutas a escanear
4. Pulsa **Iniciar escaneo**
5. Mira en vivo:
   - ruta actual
   - punto actual
   - archivos procesados
   - carpetas procesadas
   - tamaño acumulado
   - elementos omitidos
   - tiempo transcurrido
6. Cuando termine, revisa las tablas de resultados

## Qué muestra

- carpetas más pesadas
- archivos más pesados
- peso por extensión
- consumo estimado por aplicativo según rutas conocidas
- rutas omitidas por permisos, exclusiones o errores normales del sistema

## Nota importante sobre "aplicativos"

Esto no calcula un "tamaño oficial instalado" perfecto.

Calcula consumo estimado usando rutas típicas de cada aplicación, por ejemplo Docker, VS Code, Chrome, Firefox, Node, Python, etc.

Eso es útil para detectar quién está tragándose el disco, aunque el nombre no sea un valor oficial del instalador.

## Rutas por defecto

El sistema intenta cargar varias rutas típicas del equipo actual.

En Windows, normalmente incluirá cosas como:

- Downloads
- Documents
- Desktop
- Pictures
- Videos
- AppData local
- AppData roaming
- ProgramData
- Program Files
- Program Files (x86)

En Linux/macOS incluirá las rutas equivalentes que existan.

## Qué pasa si tarda

Eso es normal si metes rutas muy grandes como `Program Files`, `AppData` o directorios de contenedores.

La diferencia es que ahora no queda mudo: ves que sigue trabajando y en qué parte va.

## Cancelación

Puedes pulsar **Cancelar**. El proceso no se mata de forma brutal; se detiene de manera controlada en el siguiente punto seguro del recorrido.

## Snapshot de salida

Cuando termina, además de la interfaz web se guardan:

- `output/latest_report.json`
- `output/latest_report.html`

Así puedes conservar un resultado puntual sin tener que dejar la app abierta.

## Limitaciones normales

- algunas carpetas devolverán errores de permisos
- si escaneas demasiado, tardará
- seguir enlaces simbólicos puede generar recorridos más grandes o raros
- el cálculo por aplicativo es estimado, no contable al milímetro

## Siguiente mejora razonable

Si quieres llevarlo a una versión 3, lo lógico sería agregar:

- historial de escaneos
- comparación entre dos reportes
- exportación CSV
- detección de duplicados
- filtro por fecha de modificación
- limpieza de temporales
