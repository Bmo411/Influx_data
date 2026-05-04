# LoRa Influx Monitor

Dashboard local para ver en tiempo real los puntos que llegan a InfluxDB desde el flujo:

```text
Raspberry/LoRa -> AWS IoT Core -> Lambda -> InfluxDB -> Dashboard local
```

El navegador no recibe el token de Influx. `server.py` consulta InfluxDB desde Python y entrega al frontend solo JSON ya filtrado.

## Despliegue en Coolify

El repo ya incluye un `Dockerfile` en la raiz para desplegar este dashboard como contenedor.

En Coolify:

```text
1. New Resource -> Application
2. Seleccionar este repo de Git
3. Build Pack: Dockerfile
4. Dockerfile Location: /Dockerfile
5. Port Exposes: 8080
6. Agregar las variables de entorno de influx_dashboard/coolify.env.example
7. Deploy
```

Variables minimas:

```text
INFLUX_URL=https://influx.blueberrieslab.com
INFLUX_TOKEN=TOKEN_DE_INFLUX_CON_READ_BUCKET
INFLUX_ORG=leandm
INFLUX_BUCKET=machine_data
INFLUX_MEASUREMENT=plc_events
PORT=8080
```

Recomendado si el dashboard tendra dominio publico:

```text
DASHBOARD_BASIC_AUTH_USER=admin
DASHBOARD_BASIC_AUTH_PASSWORD=CAMBIA_ESTA_PASSWORD
```

Coolify puede usar `/healthz` como healthcheck. Ese endpoint no exige Basic Auth y responde si el proceso esta vivo.

## Configuracion

Crear un archivo local de variables:

```powershell
Copy-Item influx_dashboard\.env.example influx_dashboard\.env
notepad influx_dashboard\.env
```

Variables necesarias:

```text
INFLUX_URL=https://influx.blueberrieslab.com
INFLUX_TOKEN=TOKEN_DE_INFLUX
INFLUX_ORG=leandm
INFLUX_BUCKET=machine_data
INFLUX_MEASUREMENT=plc_events
```

El token necesita permiso de lectura sobre el bucket `machine_data`.

## Ejecutar

Desde la raiz del repo:

```powershell
python influx_dashboard\server.py
```

Abrir:

```text
http://127.0.0.1:8080
```

Opciones utiles:

```powershell
python influx_dashboard\server.py --port 8090
python influx_dashboard\server.py --interval 1 --limit 1000
python influx_dashboard\server.py --host 0.0.0.0
```

Usa `--host 0.0.0.0` solo en una red confiable. El token se queda en el servidor, pero cualquiera con acceso a la pagina podria consultar los datos filtrados.

Tambien puedes usar variables:

```powershell
$env:PORT="8080"
$env:DASHBOARD_HOST="0.0.0.0"
python influx_dashboard\server.py
```

## Para cargas masivas

- Empieza con rango `5 min` o `15 min`.
- Deja `DASHBOARD_QUERY_LIMIT` entre `500` y `1000` mientras pruebas.
- Filtra por `hub_id` o `node_id` cuando haya muchos nodos escribiendo a la vez.
- Baja `DASHBOARD_POLL_SECONDS` a `1` si quieres una vista mas viva; subelo si Influx esta remoto o notas latencia.

El servidor usa el header `User-Agent: LoRaNodesHubDashboard/1.0` para evitar el mismo problema de proxy/Cloudflare documentado en la Lambda.

## Archivos de despliegue

```text
Dockerfile                         Imagen lista para Coolify
.dockerignore                      Evita subir secretos y archivos grandes al build context
influx_dashboard/coolify.env.example Variables sugeridas para Coolify
influx_dashboard/server.py         Servidor HTTP, proxy InfluxDB y healthcheck
```
