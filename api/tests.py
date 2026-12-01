import os
from datetime import timedelta

from django.contrib.auth.models import User, Group
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from .models import (
    Dispositivo,
    Cultivo,
    ReglaUmbral,
    Medicion,
    AlertaGenerada,
    InformeFalla,
    BitacoraAuditoria,
)
from .services.alertas import procesar_medicion_y_alertas

IOT_KEY = os.environ.get('IOT_API_KEY', 'AQUAPLANTS_IOT_SECRET_2026')


class BaseAquaPlantsTestCase(APITestCase):
    def setUp(self):
        self.grupo_cliente, _ = Group.objects.get_or_create(name='CLIENTE')
        self.grupo_supervisor, _ = Group.objects.get_or_create(name='SUPERVISOR')

        # Admin
        self.admin = User.objects.create_superuser(
            username='admin_test',
            email='admin@aquaplants.cl',
            password='AdminPassword123!',
            first_name='Admin',
            last_name='Test',
        )

        # Cliente A y su torre
        self.cliente_a = User.objects.create_user(
            username='cliente_a',
            email='clientea@test.cl',
            password='UserPassword123!',
            first_name='Cliente',
            last_name='A',
        )
        self.cliente_a.groups.add(self.grupo_cliente)
        self.disp_a = Dispositivo.objects.create(
            mac_address='AA:BB:CC:DD:EE:01',
            usuario_encargado=self.cliente_a,
            nombre_instalacion='Torre Norte',
            estado_conexion=True,
        )
        self.cultivo_a = Cultivo.objects.create(
            dispositivo=self.disp_a,
            tipo_planta='Lechuga Milanesa',
            semanas_ciclo=5,
            activo=True,
        )
        ReglaUmbral.objects.bulk_create([
            ReglaUmbral(cultivo=self.cultivo_a, variable='TEMP', rango_minimo=18.0, rango_maximo=22.0),
            ReglaUmbral(cultivo=self.cultivo_a, variable='PH', rango_minimo=5.5, rango_maximo=6.2),
            ReglaUmbral(cultivo=self.cultivo_a, variable='AGUA', rango_minimo=70.0, rango_maximo=100.0),
            ReglaUmbral(cultivo=self.cultivo_a, variable='NUT_A', rango_minimo=1.5, rango_maximo=2.5),
            ReglaUmbral(cultivo=self.cultivo_a, variable='NUT_B', rango_minimo=1.5, rango_maximo=2.5),
        ])

        # Cliente B y su torre (para pruebas de aislamiento CP-09)
        self.cliente_b = User.objects.create_user(
            username='cliente_b',
            email='clienteb@test.cl',
            password='UserPassword123!',
            first_name='Cliente',
            last_name='B',
        )
        self.cliente_b.groups.add(self.grupo_cliente)
        self.disp_b = Dispositivo.objects.create(
            mac_address='AA:BB:CC:DD:EE:02',
            usuario_encargado=self.cliente_b,
            nombre_instalacion='Torre Sur',
            estado_conexion=True,
        )

    def autenticar(self, user):
        self.client.force_authenticate(user=user)


class AutenticacionYSeguridadTests(BaseAquaPlantsTestCase):
    def test_cp01_login_jwt_valido(self):
        resp = self.client.post(
            reverse('token_obtain_pair'),
            {'username': 'cliente_a', 'password': 'UserPassword123!'},
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIn('access', resp.data)
        self.assertIn('refresh', resp.data)

    def test_cp02_login_jwt_invalido(self):
        resp = self.client.post(
            reverse('token_obtain_pair'),
            {'username': 'cliente_a', 'password': 'clave_incorrecta'},
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_cp03_acceso_mediciones_sin_token_401(self):
        resp = self.client.get('/api/mediciones/')
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_cp09_aislamiento_entre_clientes(self):
        med_b = Medicion.objects.create(
            dispositivo=self.disp_b, temperatura=20.0, nivel_agua=80.0, ph=6.0, nutriente_a=2.0, nutriente_b=2.0
        )
        alerta_b = AlertaGenerada.objects.create(medicion=med_b, mensaje='Alerta privada B')

        self.autenticar(self.cliente_a)

        # Cliente A solo ve su propio dispositivo
        resp_disp = self.client.get('/api/dispositivos/')
        self.assertEqual(resp_disp.status_code, status.HTTP_200_OK)
        ids_disp = [d['id'] for d in resp_disp.data]
        self.assertIn(self.disp_a.id, ids_disp)
        self.assertNotIn(self.disp_b.id, ids_disp)

        # Cliente A no puede consultar detalle de torre ajena
        resp_detalle_b = self.client.get(f'/api/dispositivos/{self.disp_b.id}/')
        self.assertEqual(resp_detalle_b.status_code, status.HTTP_404_NOT_FOUND)

        # Cliente A no puede resolver alerta del Cliente B
        resp_alerta = self.client.post(reverse('gestionar_alertas'), {'id': alerta_b.id}, format='json')
        self.assertEqual(resp_alerta.status_code, status.HTTP_404_NOT_FOUND)
        alerta_b.refresh_from_db()
        self.assertFalse(alerta_b.resuelta)


class TelemetriaIoTYAlertasTests(BaseAquaPlantsTestCase):
    def test_cp04_ingesta_iot_valida_crea_medicion_y_actualiza_conexion(self):
        payload = {
            'mac_address': 'AA:BB:CC:DD:EE:01',
            'temperatura': 20.0,
            'nivel_agua': 85.0,
            'ph': 6.0,
            'nutriente_a': 2.0,
            'nutriente_b': 2.0,
        }
        resp = self.client.post(
            reverse('recibir_datos_esp32'),
            payload,
            format='json',
            HTTP_X_API_KEY=IOT_KEY,
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data['alertas_generadas'], 0)
        self.disp_a.refresh_from_db()
        self.assertIsNotNone(self.disp_a.ultima_comunicacion)
        self.assertTrue(self.disp_a.esta_en_linea)

    def test_cp05_ingesta_iot_sin_api_key_401_y_auditoria(self):
        resp = self.client.post(
            reverse('recibir_datos_esp32'),
            {'mac_address': 'AA:BB:CC:DD:EE:01', 'temperatura': 20.0},
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertTrue(
            BitacoraAuditoria.objects.filter(accion='LOGIN_FAIL', modelo='TelemetriaIoT').exists()
        )

    def test_cp06_ingesta_iot_payload_invalido_400(self):
        payload_invalido = {
            'mac_address': 'MAC-INVALIDA',
            'temperatura': 'no-es-numero',
            'nivel_agua': 150.0,  # fuera de 0-100
            'ph': 6.0,
            'nutriente_a': 2.0,
            'nutriente_b': 2.0,
        }
        resp = self.client.post(
            reverse('recibir_datos_esp32'),
            payload_invalido,
            format='json',
            HTTP_X_API_KEY=IOT_KEY,
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(Medicion.objects.count(), 0)

    def test_cp07_disparo_alertas_5_variables(self):
        payload = {
            'mac_address': 'AA:BB:CC:DD:EE:01',
            'temperatura': 35.0,  # fuera de 18-22
            'nivel_agua': 85.0,
            'ph': 6.0,
            'nutriente_a': 5.0,   # fuera de 1.5-2.5
            'nutriente_b': 2.0,
        }
        resp = self.client.post(
            reverse('recibir_datos_esp32'),
            payload,
            format='json',
            HTTP_X_API_KEY=IOT_KEY,
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data['alertas_generadas'], 2)
        variables_alertadas = set(AlertaGenerada.objects.values_list('variable', flat=True))
        self.assertEqual(variables_alertadas, {'TEMP', 'NUT_A'})

    def test_cp10_resolucion_alerta_borrado_logico(self):
        med = Medicion.objects.create(
            dispositivo=self.disp_a, temperatura=34.0, nivel_agua=80.0, ph=6.0, nutriente_a=2.0, nutriente_b=2.0
        )
        alertas = procesar_medicion_y_alertas(med)
        alerta = alertas[0]

        self.autenticar(self.cliente_a)
        resp = self.client.post(reverse('gestionar_alertas'), {'id': alerta.id}, format='json')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        # Sigue existiendo en BD pero marcada como resuelta
        alerta.refresh_from_db()
        self.assertTrue(alerta.resuelta)
        self.assertIsNotNone(alerta.fecha_resolucion)
        self.assertEqual(alerta.resuelta_por, self.cliente_a)

        # GET normal ya no la muestra, pero ?incluir_resueltas=true sí
        resp_activas = self.client.get(reverse('gestionar_alertas'))
        self.assertEqual(len(resp_activas.data), 0)
        resp_historial = self.client.get(reverse('gestionar_alertas') + '?incluir_resueltas=true')
        self.assertEqual(len(resp_historial.data), 1)

    def test_cp12_idempotencia_reintento_offline(self):
        payload = {
            'mac_address': 'AA:BB:CC:DD:EE:01',
            'temperatura': 20.5,
            'nivel_agua': 85.0,
            'ph': 6.0,
            'nutriente_a': 2.0,
            'nutriente_b': 2.0,
            'idempotency_key': 'esp32-pkg-0001',
        }
        r1 = self.client.post(reverse('recibir_datos_esp32'), payload, format='json', HTTP_X_API_KEY=IOT_KEY)
        r2 = self.client.post(reverse('recibir_datos_esp32'), payload, format='json', HTTP_X_API_KEY=IOT_KEY)

        self.assertEqual(r1.status_code, status.HTTP_201_CREATED)
        self.assertEqual(r2.status_code, status.HTTP_200_OK)
        self.assertTrue(r2.data['duplicado'])
        self.assertEqual(Medicion.objects.filter(idempotency_key='esp32-pkg-0001').count(), 1)


class IntegridadBDYConfiguracionTests(BaseAquaPlantsTestCase):
    def test_cp08_bd_rechaza_umbral_min_mayor_o_igual_max(self):
        with self.assertRaises(IntegrityError):
            ReglaUmbral.objects.create(
                cultivo=self.cultivo_a,
                variable='TEMP',
                rango_minimo=30.0,
                rango_maximo=20.0,
            )

    def test_cp08_api_rechaza_umbral_inconsistente_y_acepta_nutrientes(self):
        self.autenticar(self.cliente_a)

        resp_err = self.client.post(
            reverse('actualizar_configuracion'),
            {'temp_min': 28.0, 'temp_max': 20.0},
            format='json',
        )
        self.assertEqual(resp_err.status_code, status.HTTP_400_BAD_REQUEST)

        resp_ok = self.client.post(
            reverse('actualizar_configuracion'),
            {'nut_a_min': 1.8, 'nut_a_max': 2.8, 'nut_b_min': 1.7, 'nut_b_max': 2.7},
            format='json',
        )
        self.assertEqual(resp_ok.status_code, status.HTTP_200_OK)
        self.assertIn('NUT_A', resp_ok.data['reglas_actualizadas'])
        self.assertIn('NUT_B', resp_ok.data['reglas_actualizadas'])

    def test_deteccion_automatica_dispositivo_desconectado(self):
        self.disp_a.ultima_comunicacion = timezone.now() - timedelta(minutes=15)
        self.disp_a.save(update_fields=['ultima_comunicacion'])
        self.assertFalse(self.disp_a.esta_en_linea)

        self.disp_a.ultima_comunicacion = timezone.now() - timedelta(minutes=2)
        self.disp_a.save(update_fields=['ultima_comunicacion'])
        self.assertTrue(self.disp_a.esta_en_linea)


class FlujoWebYReportesTests(BaseAquaPlantsTestCase):
    def test_admin_asigna_variedad_y_cierra_cultivo_logico(self):
        self.client.force_login(self.admin)

        # Asignar variedad de Acelga Roja
        resp_add = self.client.post(
            reverse('agregar_cultivo_web'),
            {'dispositivo_id': self.disp_a.id, 'tipo_planta': 'Acelga Roja'},
        )
        self.assertEqual(resp_add.status_code, status.HTTP_302_FOUND)
        cultivo_acelga = Cultivo.objects.get(dispositivo=self.disp_a, tipo_planta='Acelga Roja')
        self.assertEqual(cultivo_acelga.reglas.count(), 5)

        # Cierre lógico (no borra el registro)
        resp_del = self.client.post(
            reverse('eliminar_cultivo_web'),
            {'cultivo_id': cultivo_acelga.id},
        )
        self.assertEqual(resp_del.status_code, status.HTTP_302_FOUND)
        cultivo_acelga.refresh_from_db()
        self.assertFalse(cultivo_acelga.activo)
        self.assertIsNotNone(cultivo_acelga.fecha_fin)

    def test_cliente_reporta_falla_crea_ticket_por_asignar(self):
        self.autenticar(self.cliente_a)
        resp = self.client.post(
            reverse('reportar_falla_cliente'),
            {'motivo': 'Otro', 'detalle': 'Bomba hace ruido extraño'},
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertTrue(
            InformeFalla.objects.filter(dispositivo=self.disp_a, estado='POR_ASIGNAR').exists()
        )