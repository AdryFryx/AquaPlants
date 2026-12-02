# AquaPlants — Plataforma IoT de Monitoreo Hidropónico

Sistema integral para el monitoreo, gestión de alertas y soporte técnico de torres hidropónicas y aeropónicas. Combina telemetría en tiempo real desde microcontroladores **ESP32**, un backend **Django REST Framework** conectado a **PostgreSQL (Supabase)**, un panel web administrativo y una aplicación móvil en **Flutter**.

---

## Arquitectura y Stack Tecnológico

| Capa | Tecnología | Propósito |
| :--- | :--- | :--- |
| **Backend & API** | Python 3, Django 6, Django REST Framework, SimpleJWT | API REST, ingesta IoT, motor de alertas y panel web |
| **Base de Datos** | PostgreSQL (Supabase) | Persistencia relacional normalizada (3FN) con índices compuestos |
| **App Móvil** | Flutter / Dart | Monitoreo de cultivos, alertas y reporte de fallas para clientes |
| **Hardware IoT** | ESP32 | Envío de telemetría (temperatura, pH, nivel de agua, nutrientes A/B) |
| **Despliegue & CI/CD** | Render + GitHub Actions | Despliegue continuo, pruebas automatizadas, cobertura y SAST (Bandit) |

---

## Características Principales

- **Ingesta IoT Segura e Idempotente (`POST /datos-esp32/`):** Autenticación por `X-API-KEY`, validación estricta de formato MAC y rangos físicos, y control de duplicados mediante `idempotency_key` ante reintentos offline.
- **Motor de Alertas Centralizado:** Evalúa automáticamente las 5 variables (`TEMP`, `PH`, `AGUA`, `NUT_A`, `NUT_B`) contra las reglas activas de cada cultivo sin consultas N+1.
- **Aislamiento por Roles (JWT):** Separación estricta de acceso entre `CLIENTE`, `SUPERVISOR` y `ADMINISTRADOR`.
- **Trazabilidad y Borrado Lógico:** Bitácora centralizada (`BitacoraAuditoria`), cierre lógico de ciclos de cultivo (`fecha_fin`) y resolución auditable de alertas (`resuelta_por`, `fecha_resolucion`).
- **Optimización SQL:** Índices compuestos (`idx_medicion_disp_ts`, `idx_alerta_resuelta_fecha`, entre otros), restricciones `CHECK`/`UNIQUE` a nivel de motor y conexiones persistentes (`CONN_MAX_AGE = 60`).

---

## Instalación y Ejecución Local

### 1. Clonar el repositorio y crear entorno virtual
```bash
git clone [https://github.com/AdryFryx/AquaPlants.git](https://github.com/AdryFryx/AquaPlants.git)
cd AquaPlants
python -m venv venv
# Windows (PowerShell):
.\venv\Scripts\Activate.ps1
# Linux / macOS:
source venv/bin/activate
```

### 2. Instalar dependencias
```bash
pip install -r requirements.txt
pip install python-dotenv
```

### 3. Configurar variables de entorno
Copia `.env.example` a `.env` y completa tus credenciales:
```bash
cp .env.example .env
```

### 4. Aplicar migraciones y levantar el servidor
```bash
python manage.py migrate
python manage.py runserver
```

---

## Calidad, Seguridad y Rendimiento

### Suite de Pruebas Automatizadas y Cobertura
```bash
python -m coverage run --source='api' manage.py test api --verbosity=2
python -m coverage report -m
```
- **Resultado:** 15/15 pruebas aprobadas (`OK`).
- **Cobertura:** 64% global (95% en `api_iot.py` y `alertas.py`, 92% en `models.py`).

### Análisis Estático de Seguridad (SAST)
```bash
bandit -r api/ -ll --exclude api/tests.py,api/migrations
```
- **Resultado:** 0 vulnerabilidades de severidad Alta o Media sobre 1.428 líneas escaneadas.

### Métricas de Rendimiento Verificadas
- **Optimización SQL (`EXPLAIN ANALYZE` sobre 10.012 mediciones):** Reducción de lecturas de buffers de 137 a 7 (**-94.9%**) y eliminación del nodo `Sort`.
- **Prueba de Carga (Locust):** **93.3 RPS** sostenidos en backend aislado (6.355 peticiones, p50 = 8 ms, p95 = 22 ms, 0% errores) y **39 RPS** contra Supabase con `CONN_MAX_AGE = 60` (+236% frente a conexiones sin pooling).

---

## Integración Continua (CI/CD)
Cada `push` o `Pull Request` hacia `main` ejecuta automáticamente el workflow `.github/workflows/ci.yml`:
1. Verificación de configuración (`python manage.py check`).
2. Ejecución de la suite de pruebas con `coverage`.
3. Escaneo de seguridad estática con `Bandit`.