import hmac
import os

from django.db import transaction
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
    api_key_esperada = os.environ.get('IOT_API_KEY', 'AQUAPLANTS_IOT_SECRET_2026')
    api_key_recibida = request.headers.get('X-API-KEY', '')

    if not api_key_recibida or not hmac.compare_digest(api_key_recibida, api_key_esperada):
        registrar_auditoria(
            accion='LOGIN_FAIL',
            modelo='TelemetriaIoT',
            detalle='Intento de ingesta IoT con X-API-KEY inválida o ausente.',
            request=request,
        )
        return Response(
            {'error': 'No autorizado. API Key incorrecta.'},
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
        medicion = Medicion.objects.create(
            dispositivo=dispositivo,
            temperatura=datos['temperatura'],
            ph=datos['ph'],
            nivel_agua=datos['nivel_agua'],
            nutriente_a=datos['nutriente_a'],
            nutriente_b=datos['nutriente_b'],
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