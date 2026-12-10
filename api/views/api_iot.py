import hmac
import os

from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from ..models import Dispositivo, Medicion
from ..serializers import TelemetriaIoTSerializer
from ..services.alertas import procesar_medicion_y_alertas
from ..services.auditoria import registrar_auditoria


@api_view(['POST'])
@permission_classes([AllowAny])
def recibir_datos_esp32(request):
    api_key_recibida = request.headers.get('X-API-KEY', '').strip()
    if not api_key_recibida:
        registrar_auditoria(
            accion='LOGIN_FAIL',
            modelo='TelemetriaIoT',
            detalle='Intento de ingesta IoT sin cabecera X-API-KEY.',
            request=request,
        )
        return Response(
            {'error': 'No autorizado. API Key ausente.'},
            status=status.HTTP_401_UNAUTHORIZED
        )

    serializer = TelemetriaIoTSerializer(data=request.data)
    if not serializer.is_valid():
        return Response(
            {'error': 'Payload de telemetría inválido.', 'detalles': serializer.errors},
            status=status.HTTP_400_BAD_REQUEST
        )

    datos = serializer.validated_data
    mac = datos['mac_address']

    try:
        dispositivo = Dispositivo.objects.get(mac_address__iexact=mac)
    except Dispositivo.DoesNotExist:
        return Response(
            {'error': f'Dispositivo con MAC {mac} no encontrado.'},
            status=status.HTTP_404_NOT_FOUND
        )

    # Valida la clave API individual del dispositivo (con respaldo en IOT_API_KEY de entorno)
    api_key_global = os.environ.get('IOT_API_KEY', '')
    clave_individual_ok = bool(dispositivo.api_key) and hmac.compare_digest(
        api_key_recibida, dispositivo.api_key
    )
    clave_global_ok = bool(api_key_global) and hmac.compare_digest(
        api_key_recibida, api_key_global
    )

    if not (clave_individual_ok or clave_global_ok):
        registrar_auditoria(
            accion='LOGIN_FAIL',
            modelo='TelemetriaIoT',
            objeto_id=str(dispositivo.id),
            detalle=f'Intento de ingesta IoT con X-API-KEY inválida para MAC {mac}.',
            request=request,
        )
        return Response(
            {'error': 'No autorizado. API Key incorrecta.'},
            status=status.HTTP_401_UNAUTHORIZED
        )

    # Idempotencia: si el paquete ya fue procesado en un reintento offline, no se duplica
    idempotency_key = datos.get('idempotency_key')
    if idempotency_key:
        existente = Medicion.objects.filter(idempotency_key=idempotency_key).first()
        if existente:
            return Response(
                {
                    'mensaje': 'Medición ya registrada previamente (idempotente).',
                    'medicion_id': existente.id,
                    'duplicado': True,
                },
                status=status.HTTP_200_OK
            )

    with transaction.atomic():
        dispositivo.ultima_comunicacion = timezone.now()
        dispositivo.estado_conexion = True
        campos_disp = ['ultima_comunicacion', 'estado_conexion']
        if datos.get('latitud') is not None and datos.get('longitud') is not None:
            dispositivo.latitud = datos['latitud']
            dispositivo.longitud = datos['longitud']
            campos_disp.extend(['latitud', 'longitud'])
        dispositivo.save(update_fields=campos_disp)

        medicion = Medicion.objects.create(
            dispositivo=dispositivo,
            temperatura=datos['temperatura'],
            humedad_ambiente=datos.get('humedad_ambiente'),
            nivel_agua=datos['nivel_agua'],
            latitud=datos.get('latitud'),
            longitud=datos.get('longitud'),
            ph=datos.get('ph'),
            nutriente_a=datos.get('nutriente_a'),
            nutriente_b=datos.get('nutriente_b'),
            lecturas_extra=datos.get('lecturas_extra') or {},
            idempotency_key=idempotency_key,
        )
        alertas = procesar_medicion_y_alertas(medicion)

    return Response(
        {
            'mensaje': 'Datos guardados correctamente',
            'medicion_id': medicion.id,
            'alertas_generadas': len(alertas),
        },
        status=status.HTTP_201_CREATED
    )