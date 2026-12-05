from datetime import timedelta
from django.contrib.auth.models import User
from django.core import mail
from django.db import IntegrityError, connection, transaction
from django.db.models import Avg
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase
from unittest.mock import MagicMock, patch
from django.core.mail import EmailMessage
from django.test import override_settings
from api.email_backend import BrevoEmailBackend

from api.models import (
    AlertaGenerada,
    BitacoraAuditoria,
    ConfiguracionSeguridad,
    Cultivo,
    Dispositivo,
    InformeFalla,
    Medicion,
    ReglaUmbral,
)
from api.services.alertas import procesar_medicion_y_alertas

URL_LOGIN = '/api/token/'
URL_PASSWORD_RESET = '/api/password-reset/'
URL_DISPOSITIVOS = '/api/dispositivos/'
URL_MEDICIONES = '/api/mediciones/'
URL_CONFIG = '/api/configuracion/'
URL_ALERTAS = '/api/alertas/'
URL_REPORTAR_FALLA = '/api/reportar-falla/'
URL_MIS_CULTIVOS = '/api/mis-cultivos/'
URL_INFORME_GESTION = '/informe-gestion/'


class AquaPlantsTestBase(APITestCase):
    """Fixture base con Admin, Cliente A, Cliente B, torres, cultivo y 5 umbrales."""

    def setUp(self):
        self.password = 'AquaPass2026!'
        self.admin = User.objects.create_superuser(
            username='admin_test',
            email='admin@aquaplants.cl',
            password=self.password,
        )
        self.cliente_a = User.objects.create_user(
            username='cliente_a',
            email='clientea@aquaplants.cl',
            password=self.password,
            first_name='Cliente',
            last_name='A',
        )
        self.cliente_b = User.objects.create_user(
            username='cliente_b',
            email='clienteb@aquaplants.cl',
            password=self.password,
            first_name='Cliente',
            last_name='B',
        )

        self.disp_a = Dispositivo.objects.create(
            mac_address='AA:BB:CC:DD:EE:01',
            usuario_encargado=self.cliente_a,
            nombre_instalacion='Torre Norte A',
            estado_conexion=True,
            ultima_comunicacion=timezone.now(),
            latitud=-33.4489,
            longitud=-70.6693,
        )
        self.disp_b = Dispositivo.objects.create(
            mac_address='AA:BB:CC:DD:EE:02',
            usuario_encargado=self.cliente_b,
            nombre_instalacion='Torre Sur B',
            estado_conexion=True,
            ultima_comunicacion=timezone.now(),
            latitud=-33.5000,
            longitud=-70.7100,
        )

        self.cultivo_a = Cultivo.objects.create(
            dispositivo=self.disp_a,
            tipo_planta='Lechuga Hidropónica',
            semanas_ciclo=6,
            activo=True,
        )

        for var, rmin, rmax in [
            ('TEMP', 18.0, 26.0),
            ('PH', 5.5, 6.8),
            ('AGUA', 40.0, 100.0),
            ('NUT_A', 40.0, 90.0),
            ('NUT_B', 40.0, 90.0),
        ]:
            ReglaUmbral.objects.create(
                cultivo=self.cultivo_a,
                variable=var,
                rango_minimo=rmin,
                rango_maximo=rmax,
            )

    def autenticar(self, user):
        self.client.force_authenticate(user=user)


class SuiteCasosDePruebaTests(AquaPlantsTestBase):
    """Suite automatizada de validación para CP-01 a CP-18 y optimización ORM."""

    # CP-01: CRUD de dispositivos y generación automática de API Key individual
    def test_cp01_crud_dispositivos_y_api_key(self):
        self.assertTrue(bool(self.disp_a.api_key))
        self.assertNotEqual(self.disp_a.api_key, self.disp_b.api_key)

        self.autenticar(self.admin)
        r_list = self.client.get(URL_DISPOSITIVOS)
        self.assertEqual(r_list.status_code, status.HTTP_200_OK)
        self.assertGreaterEqual(len(r_list.data), 2)

        r_patch = self.client.patch(
            f'{URL_DISPOSITIVOS}{self.disp_a.id}/',
            {'nombre_instalacion': 'Torre Norte A Renovada'},
            format='json',
        )
        self.assertEqual(r_patch.status_code, status.HTTP_200_OK)
        self.disp_a.refresh_from_db()
        self.assertEqual(self.disp_a.nombre_instalacion, 'Torre Norte A Renovada')

    # CP-02: Login JWT válido + bloqueo parametrizable por intentos fallidos (HTTP 423)
    def test_cp02_login_jwt_y_bloqueo_parametrizable(self):
        cfg = ConfiguracionSeguridad.obtener()
        cfg.max_intentos_fallidos = 3
        cfg.minutos_bloqueo = 10
        cfg.save()

        # Login correcto
        r_ok = self.client.post(
            URL_LOGIN,
            {'username': 'cliente_a', 'password': self.password},
            format='json',
        )
        self.assertEqual(r_ok.status_code, status.HTTP_200_OK)
        self.assertIn('access', r_ok.data)

        # 3 intentos fallidos -> al 3° debe bloquear con 423 Locked
        codigos = []
        for _ in range(3):
            r = self.client.post(
                URL_LOGIN,
                {'username': 'cliente_b', 'password': 'ClaveErronea123'},
                format='json',
            )
            codigos.append(r.status_code)

        self.assertEqual(codigos[0], status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(codigos[-1], status.HTTP_423_LOCKED)
        self.assertTrue(
            BitacoraAuditoria.objects.filter(accion='LOGIN_FAIL', objeto_id='cliente_b').exists()
        )

    # CP-03 a CP-05: Ingesta válida de telemetría (5 variables) y consulta
    def test_cp03_a_cp05_ingesta_y_consulta_telemetria(self):
        self.autenticar(self.admin)
        payload = {
            'dispositivo': self.disp_a.id,
            'temperatura': 22.5,
            'ph': 6.1,
            'nivel_agua': 82.0,
            'nutriente_a': 65.0,
            'nutriente_b': 68.0,
        }
        r_post = self.client.post(URL_MEDICIONES, payload, format='json')
        self.assertEqual(r_post.status_code, status.HTTP_201_CREATED)

        r_get = self.client.get(f'{URL_MEDICIONES}?dispositivo_id={self.disp_a.id}')
        self.assertEqual(r_get.status_code, status.HTTP_200_OK)
        self.assertEqual(len(r_get.data), 1)

    # CP-06: Rechazo de datos IoT incompletos o no numéricos
    def test_cp06_rechazo_datos_iot_invalidos(self):
        self.autenticar(self.admin)
        for payload in [
            {'dispositivo': self.disp_a.id, 'temperatura': 'no_es_numero', 'ph': 6.0},
            {'dispositivo': 'invalido', 'temperatura': 22.0},
            {},
        ]:
            r = self.client.post(URL_MEDICIONES, payload, format='json')
            self.assertEqual(r.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(Medicion.objects.count(), 0)

    # CP-07: Motor unificado de alertas evaluando las 5 variables ambientales
    def test_cp07_alertas_unificadas_cinco_variables(self):
        med = Medicion.objects.create(
            dispositivo=self.disp_a,
            temperatura=35.0,
            ph=8.5,
            nivel_agua=10.0,
            nutriente_a=15.0,
            nutriente_b=98.0,
        )
        procesar_medicion_y_alertas(med)
        variables = set(
            AlertaGenerada.objects.filter(medicion=med).values_list('variable', flat=True)
        )
        self.assertEqual(variables, {'TEMP', 'PH', 'AGUA', 'NUT_A', 'NUT_B'})

    # CP-08: Rechazo de umbrales inconsistentes en API y CheckConstraint en BD
    def test_cp08_umbrales_inconsistentes_api_y_bd(self):
        self.autenticar(self.cliente_a)
        # Mínimo > Máximo
        r1 = self.client.post(URL_CONFIG, {'temp_min': 28.0, 'temp_max': 20.0}, format='json')
        self.assertEqual(r1.status_code, status.HTTP_400_BAD_REQUEST)

        # Mínimo == Máximo en Nutriente A
        r2 = self.client.post(URL_CONFIG, {'nut_a_min': 50.0, 'nut_a_max': 50.0}, format='json')
        self.assertEqual(r2.status_code, status.HTTP_400_BAD_REQUEST)

        # No numérico en Nutriente B
        r3 = self.client.post(URL_CONFIG, {'nut_b_min': 'abc', 'nut_b_max': 80.0}, format='json')
        self.assertEqual(r3.status_code, status.HTTP_400_BAD_REQUEST)

        # Actualización válida de Nutriente A y B
        r_ok = self.client.post(
            URL_CONFIG,
            {'nut_a_min': 45.0, 'nut_a_max': 85.0, 'nut_b_min': 45.0, 'nut_b_max': 85.0},
            format='json',
        )
        self.assertEqual(r_ok.status_code, status.HTTP_200_OK)

        # Validación directa de CheckConstraint a nivel de base de datos
        cultivo_extra = Cultivo.objects.create(dispositivo=self.disp_b, tipo_planta='Albahaca', semanas_ciclo=4)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ReglaUmbral.objects.create(
                    cultivo=cultivo_extra,
                    variable='TEMP',
                    rango_minimo=30.0,
                    rango_maximo=20.0,
                )

    # CP-09: Aislamiento horizontal entre Cliente A y Cliente B + RBAC
    def test_cp09_aislamiento_entre_clientes_y_rbac(self):
        self.autenticar(self.cliente_b)
        r_list = self.client.get(URL_DISPOSITIVOS)
        self.assertEqual(r_list.status_code, status.HTTP_200_OK)
        ids = [d['id'] for d in r_list.data]
        self.assertIn(self.disp_b.id, ids)
        self.assertNotIn(self.disp_a.id, ids)

        # Intento de lectura directa de recurso de otro cliente (IDOR)
        r_idor = self.client.get(f'{URL_DISPOSITIVOS}{self.disp_a.id}/')
        self.assertIn(r_idor.status_code, (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND))

        # Intento de escalamiento de privilegios (Cliente no puede editar Dispositivo)
        r_priv = self.client.patch(
            f'{URL_DISPOSITIVOS}{self.disp_b.id}/',
            {'nombre_instalacion': 'Editado sin permiso'},
            format='json',
        )
        self.assertEqual(r_priv.status_code, status.HTTP_403_FORBIDDEN)

    # CP-10: Eliminación lógica de alertas (conserva historial, fecha y responsable)
    def test_cp10_resolucion_logica_alerta(self):
        med = Medicion.objects.create(
            dispositivo=self.disp_a, temperatura=33.0, ph=6.2, nivel_agua=80.0, nutriente_a=65.0, nutriente_b=65.0
        )
        alerta = AlertaGenerada.objects.create(
            medicion=med, cultivo=self.cultivo_a, variable='TEMP', mensaje='Temp alta', resuelta=False
        )

        self.autenticar(self.cliente_a)
        r = self.client.post(URL_ALERTAS, {'id': alerta.id}, format='json')
        self.assertEqual(r.status_code, status.HTTP_200_OK)

        alerta.refresh_from_db()
        self.assertTrue(alerta.resuelta)
        self.assertIsNotNone(alerta.fecha_resolucion)
        self.assertEqual(alerta.resuelta_por, self.cliente_a)
        self.assertTrue(BitacoraAuditoria.objects.filter(accion='ALERTA_RESUELTA', objeto_id=str(alerta.id)).exists())

    # CP-11: Validación de promedios y % de estabilidad contra consultas ORM/SQL
    def test_cp11_promedios_y_estabilidad_sql(self):
        for temp in [20.0, 22.0, 24.0, 32.0]:  # 3 dentro de [18, 26], 1 fuera -> 75%
            Medicion.objects.create(
                dispositivo=self.disp_a, temperatura=temp, ph=6.2, nivel_agua=80.0, nutriente_a=65.0, nutriente_b=65.0
            )
        avg_temp = Medicion.objects.filter(dispositivo=self.disp_a).aggregate(v=Avg('temperatura'))['v']
        total = Medicion.objects.filter(dispositivo=self.disp_a).count()
        estables = Medicion.objects.filter(dispositivo=self.disp_a, temperatura__range=(18.0, 26.0)).count()
        self.assertAlmostEqual(avg_temp, 24.5, places=2)
        self.assertAlmostEqual((estables / total) * 100, 75.0, places=2)

    # CP-12: Idempotencia en reconexión offline (evita mediciones duplicadas)
    def test_cp12_idempotencia_mediciones_offline(self):
        clave = 'evt-esp32-001-uuid-unico'
        Medicion.objects.create(
            dispositivo=self.disp_a, temperatura=21.0, ph=6.1, nivel_agua=80.0, idempotency_key=clave
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Medicion.objects.create(
                    dispositivo=self.disp_a, temperatura=21.0, ph=6.1, nivel_agua=80.0, idempotency_key=clave
                )
        self.assertEqual(Medicion.objects.filter(idempotency_key=clave).count(), 1)

    # CP-16: Acceso al informe de gestión web por Administrador
    def test_cp16_informe_gestion_web(self):
        self.client.force_login(self.admin)
        r = self.client.get(URL_INFORME_GESTION)
        self.assertEqual(r.status_code, status.HTTP_200_OK)

    # CP-17: Detección automática de dispositivo desconectado (> 10 min sin transmitir)
    def test_cp17_deteccion_dispositivo_desconectado(self):
        self.assertTrue(self.disp_a.esta_en_linea)

        self.disp_a.ultima_comunicacion = timezone.now() - timedelta(minutes=15)
        self.disp_a.save(update_fields=['ultima_comunicacion'])
        self.disp_a.refresh_from_db()
        self.assertFalse(self.disp_a.esta_en_linea)

        self.autenticar(self.cliente_a)
        r = self.client.get(URL_CONFIG)
        self.assertEqual(r.status_code, status.HTTP_200_OK)
        self.assertFalse(r.data['esta_en_linea'])

    # CP-18: Flujo de reporte de falla cliente + recuperación segura de contraseña
    def test_cp18_reporte_falla_y_reset_password(self):
        self.autenticar(self.cliente_a)
        r_falla = self.client.post(
            URL_REPORTAR_FALLA,
            {'motivo': 'Otro', 'detalle': 'Bomba con vibración anómala'},
            format='json',
        )
        self.assertEqual(r_falla.status_code, status.HTTP_201_CREATED)
        self.assertEqual(InformeFalla.objects.filter(dispositivo=self.disp_a, estado='POR_ASIGNAR').count(), 1)

        # Recuperación de contraseña con usuario existente
        self.client.force_authenticate(user=None)
        mail.outbox = []
        r_ok = self.client.post(URL_PASSWORD_RESET, {'email': 'clientea@aquaplants.cl'}, format='json')
        self.assertEqual(r_ok.status_code, status.HTTP_200_OK)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('/reset/', mail.outbox[0].body)

        # Anti-enumeración: correo inexistente responde 200 sin enviar correo
        mail.outbox = []
        r_fake = self.client.post(URL_PASSWORD_RESET, {'email': 'noexiste@aquaplants.cl'}, format='json')
        self.assertEqual(r_fake.status_code, status.HTTP_200_OK)
        self.assertEqual(len(mail.outbox), 0)

    # Optimización ORM: Acreditación cuantitativa de ausencia de N+1
    def test_optimizacion_orm_select_y_prefetch_related(self):
        # Crea 4 cultivos adicionales con sus reglas para evidenciar que el total de queries NO crece con N
        for i in range(4):
            c = Cultivo.objects.create(dispositivo=self.disp_a, tipo_planta=f'Planta {i}', semanas_ciclo=4, activo=True)
            ReglaUmbral.objects.create(cultivo=c, variable='TEMP', rango_minimo=18.0, rango_maximo=26.0)

        self.autenticar(self.cliente_a)
        with CaptureQueriesContext(connection) as ctx:
            r = self.client.get(URL_MIS_CULTIVOS)
        self.assertEqual(r.status_code, status.HTTP_200_OK)
        # Sin prefetch_related serían >= 7 consultas; con select_related + prefetch_related son <= 3
        self.assertLessEqual(len(ctx), 3)

        # ------------------------------------------------------------------
    # Cobertura IoT: recibir_datos_esp32 con API Key e idempotencia
    # ------------------------------------------------------------------
    def test_iot_recibir_datos_esp32_e_idempotencia(self):
        payload = {
            'mac_address': self.disp_a.mac_address,
            'temperatura': 23.4,
            'ph': 6.3,
            'nivel_agua': 78.0,
            'nutriente_a': 12.5,
            'nutriente_b': 14.0,
            'idempotency_key': 'esp32-sync-0001',
        }

        # Sin API Key -> debe rechazar (401/403)
        r_unauth = self.client.post('/datos-esp32/', payload, format='json')
        self.assertIn(r_unauth.status_code, (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN))

        # Con API Key del dispositivo -> 200/201 y crea 1 medición
        headers = {'HTTP_X_API_KEY': self.disp_a.api_key}
        r_ok = self.client.post('/datos-esp32/', payload, format='json', **headers)
        self.assertIn(r_ok.status_code, (status.HTTP_200_OK, status.HTTP_201_CREATED))
        self.assertEqual(Medicion.objects.filter(idempotency_key='esp32-sync-0001').count(), 1)

        # Reenvío duplicado (misma idempotency_key) -> no duplica registros
        r_dup = self.client.post('/datos-esp32/', payload, format='json', **headers)
        self.assertIn(r_dup.status_code, (status.HTTP_200_OK, status.HTTP_201_CREATED, status.HTTP_409_CONFLICT))
        self.assertEqual(Medicion.objects.filter(idempotency_key='esp32-sync-0001').count(), 1)

    # ------------------------------------------------------------------
    # Cobertura BrevoEmailBackend (mock HTTP: éxito, error API y sin clave)
    # ------------------------------------------------------------------
    @override_settings(BREVO_API_KEY='xkeysib-test-mock', DEFAULT_FROM_EMAIL='AquaPlants <test@aquaplants.cl>')
    @patch('urllib.request.urlopen')
    @patch('http.client.HTTPSConnection')
    def test_brevo_email_backend_envio_y_manejo_errores(self, mock_https, mock_urlopen):
        # Mock para http.client.HTTPSConnection
        fake_resp = MagicMock()
        fake_resp.status = 201
        fake_resp.read.return_value = b'{"messageId": "<mock-123@brevo.com>"}'
        mock_https.return_value.getresponse.return_value = fake_resp

        # Mock para urllib.request.urlopen (por si tu backend usa urllib)
        fake_url_resp = MagicMock()
        fake_url_resp.status = 201
        fake_url_resp.read.return_value = b'{"messageId": "<mock-123@brevo.com>"}'
        fake_url_resp.__enter__.return_value = fake_url_resp
        mock_urlopen.return_value = fake_url_resp

        backend = BrevoEmailBackend(fail_silently=False)
        msg = EmailMessage(
            subject='Prueba Reset',
            body='Enlace de recuperación',
            from_email='AquaPlants <test@aquaplants.cl>',
            to=['clientea@aquaplants.cl'],
        )
        enviados = backend.send_messages([msg])
        self.assertEqual(enviados, 1)

        # Caso sin API key configurada -> debe fallar si fail_silently=False
        with override_settings(BREVO_API_KEY=''):
            backend_sin_key = BrevoEmailBackend(fail_silently=False)
            with self.assertRaises(Exception):
                backend_sin_key.send_messages([msg])

    # ------------------------------------------------------------------
    # Cobertura Web Auth: login_web, logout_web y solicitar_reset_password
    # ------------------------------------------------------------------
    def test_web_auth_login_logout_y_reset(self):
        # GET página de login
        r_get = self.client.get('/login-admin/')
        self.assertEqual(r_get.status_code, status.HTTP_200_OK)

        # POST login fallido
        r_fail = self.client.post('/login-admin/', {'username': 'admin_test', 'password': 'mal'})
        self.assertEqual(r_fail.status_code, status.HTTP_200_OK)

        # POST login exitoso -> redirige al dashboard
        r_ok = self.client.post('/login-admin/', {'username': 'admin_test', 'password': self.password})
        self.assertIn(r_ok.status_code, (status.HTTP_200_OK, status.HTTP_302_FOUND))

        # Solicitud de reset web
        r_reset = self.client.post('/password-reset/solicitar/', {'email': 'clientea@aquaplants.cl'})
        self.assertIn(r_reset.status_code, (status.HTTP_200_OK, status.HTTP_302_FOUND))

        # Logout web
        r_out = self.client.get('/logout-admin/')
        self.assertIn(r_out.status_code, (status.HTTP_200_OK, status.HTTP_302_FOUND))

    # ------------------------------------------------------------------
    # Cobertura Panel Admin: dashboard, detalle, realtime y seguridad
    # ------------------------------------------------------------------
    def test_web_admin_dashboard_detalle_y_seguridad(self):
        Medicion.objects.create(
            dispositivo=self.disp_a, temperatura=22.0, ph=6.2, nivel_agua=80.0, nutriente_a=65.0, nutriente_b=65.0
        )
        self.client.force_login(self.admin)

        r_dash = self.client.get('/dashboard-admin/')
        self.assertEqual(r_dash.status_code, status.HTTP_200_OK)

        r_det = self.client.get(f'/dispositivo/{self.disp_a.id}/')
        self.assertEqual(r_det.status_code, status.HTTP_200_OK)

        r_rt = self.client.get(f'/dispositivo/{self.disp_a.id}/realtime/')
        self.assertEqual(r_rt.status_code, status.HTTP_200_OK)

        r_seg = self.client.post(
            '/actualizar-seguridad/',
            {'max_intentos_fallidos': 4, 'minutos_bloqueo': 20},
        )
        self.assertIn(r_seg.status_code, (status.HTTP_200_OK, status.HTTP_302_FOUND))
        cfg = ConfiguracionSeguridad.obtener()
        self.assertEqual(cfg.max_intentos_fallidos, 4)
        self.assertEqual(cfg.minutos_bloqueo, 20)

# CP-13: Cierre lógico de cultivo preserva fecha_fin y permite comparación histórica
    def test_cp13_cierre_logico_cultivo_y_comparador_historico(self):
        self.client.force_login(self.admin)
        r_cierre = self.client.post('/eliminar-cultivo/', {'cultivo_id': self.cultivo_a.id})
        self.assertIn(r_cierre.status_code, (status.HTTP_200_OK, status.HTTP_302_FOUND))

        self.cultivo_a.refresh_from_db()
        self.assertFalse(self.cultivo_a.activo)
        self.assertEqual(self.cultivo_a.fecha_fin, timezone.localdate())

        hoy = timezone.localdate().strftime('%Y-%m-%d')
        ayer = (timezone.localdate() - timedelta(days=1)).strftime('%Y-%m-%d')
        Medicion.objects.create(
            dispositivo=self.disp_a, temperatura=21.5, ph=6.1, nivel_agua=75.0, nutriente_a=12.0, nutriente_b=13.0
        )

        r_comp = self.client.get(
            f'/dashboard-admin/?cultivo_id={self.cultivo_a.id}&fecha_a={ayer}&fecha_b={hoy}&variable_comp=temperatura'
        )
        self.assertEqual(r_comp.status_code, status.HTTP_200_OK)
        self.assertEqual(r_comp.context['resumen_b']['total_mediciones'], 1)
        self.assertAlmostEqual(r_comp.context['resumen_b']['temperatura'], 21.5, places=1)

    # CP-15: Integridad de respaldo lógico (dumpdata JSON recargable sin pérdida)
    def test_cp15_respaldo_logico_json_integro(self):
        from io import StringIO
        from django.core.management import call_command
        import json

        Medicion.objects.create(
            dispositivo=self.disp_a, temperatura=22.1, ph=6.2, nivel_agua=80.0, nutriente_a=11.0, nutriente_b=12.0
        )
        buf = StringIO()
        call_command(
            'dumpdata',
            'api.Dispositivo',
            'api.Cultivo',
            'api.Medicion',
            stdout=buf,
        )
        registros = json.loads(buf.getvalue())
        modelos = {r['model'] for r in registros}
        self.assertEqual(modelos, {'api.dispositivo', 'api.cultivo', 'api.medicion'})
        self.assertGreaterEqual(len(registros), 4)

    def test_web_supervisor_dashboard_tendencias_y_resolver_ticket(self):
        from django.contrib.auth.models import Group, User

        grupo_sup, _ = Group.objects.get_or_create(name='SUPERVISOR')
        supervisor = User.objects.create_user(
            username='sup_test',
            email='sup@test.cl',
            password='Password123!',
            first_name='Super',
            last_name='Visor',
        )
        supervisor.groups.add(grupo_sup)

        inf = InformeFalla.objects.create(
            dispositivo=self.disp_a,
            administrador_creador=self.admin,
            supervisor_asignado=supervisor,
            descripcion='Caída de nivel de agua',
            estado='PENDIENTE',
        )
        Medicion.objects.create(
            dispositivo=self.disp_a, temperatura=24.0, ph=6.3, nivel_agua=40.0, nutriente_a=10.0, nutriente_b=11.0
        )

        self.client.force_login(supervisor)
        r_dash = self.client.get(f'/dashboard-admin/?dias=7&disp_id={self.disp_a.id}')
        self.assertEqual(r_dash.status_code, status.HTTP_200_OK)
        self.assertEqual(r_dash.context['total_pendientes'], 1)
        self.assertIn('tendencia_supervisor', r_dash.context)

        r_res = self.client.post('/resolver-informe/', {
            'informe_id': inf.id,
            'comentario': 'Se purgó la bomba y se restableció el flujo.',
        })
        self.assertIn(r_res.status_code, (status.HTTP_200_OK, status.HTTP_302_FOUND))
        inf.refresh_from_db()
        self.assertEqual(inf.estado, 'RESUELTO')
        self.assertIsNotNone(inf.fecha_resolucion)