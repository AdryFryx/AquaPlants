import math
import logging
from datetime import datetime, timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework import viewsets, status
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.throttling import ScopedRateThrottle
from rest_framework_simplejwt.views import TokenObtainPairView
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from django.contrib.auth.forms import PasswordResetForm
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError

from ..models import Dispositivo, Medicion, ReglaUmbral, AlertaGenerada, InformeFalla, Cultivo
from ..serializers import DispositivoSerializer, MedicionSerializer, RegistroSerializer
from ..services.alertas import procesar_medicion_y_alertas
from ..services.auditoria import registrar_auditoria
from ..services.seguridad import verificar_bloqueo, registrar_fallo_login, limpiar_fallos_login, verificar_limite_reset
from ..permissions import SoloLecturaOAdministrador

logger = logging.getLogger(__name__)


class DispositivoViewSet(viewsets.ModelViewSet):
    serializer_class = DispositivoSerializer
    permission_classes = [IsAuthenticated, SoloLecturaOAdministrador]

    def get_queryset(self):
        usuario = self.request.user
        if usuario.is_superuser or usuario.is_staff:
            return Dispositivo.objects.all()
        return Dispositivo.objects.filter(usuario_encargado=usuario)


class MedicionViewSet(viewsets.ModelViewSet):
    serializer_class = MedicionSerializer
    permission_classes = [IsAuthenticated, SoloLecturaOAdministrador]

    def get_queryset(self):
        usuario = self.request.user
        if usuario.is_superuser or usuario.is_staff:
            queryset = Medicion.objects.all()
        else:
            queryset = Medicion.objects.filter(dispositivo__usuario_encargado=usuario)

        dispositivo_id = self.request.query_params.get('dispositivo_id')
        if dispositivo_id:
            queryset = queryset.filter(dispositivo_id=dispositivo_id)

        fecha = self.request.query_params.get('fecha')
        dias = self.request.query_params.get('dias')

        if fecha:
            try:
                fecha_obj = datetime.strptime(fecha.strip(), '%Y-%m-%d').date()
                queryset = queryset.filter(timestamp__date=fecha_obj)
            except (ValueError, TypeError):
                return queryset.none()
        elif dias:
            try:
                cantidad_dias = int(dias)
                if cantidad_dias < 0:
                    return queryset.none()
                fecha_inicio = timezone.now() - timedelta(days=cantidad_dias)
                queryset = queryset.filter(timestamp__gte=fecha_inicio)
            except (ValueError, TypeError):
                pass

        if not dias and not fecha and self.action == 'list':
            return queryset.order_by('-timestamp')[:20]

        return queryset.order_by('-timestamp')

    def perform_create(self, serializer):
        medicion = serializer.save()
        procesar_medicion_y_alertas(medicion)


class LoginJWTView(TokenObtainPairView):
    """Login JWT con bloqueo parametrizable por el Admin, throttling y auditoría."""
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'login'

    def post(self, request, *args, **kwargs):
        username = str(request.data.get('username', '')).strip()
        bloqueado, minutos = verificar_bloqueo(username)
        if bloqueado:
            return Response(
                {'detail': f'Cuenta bloqueada temporalmente. Intenta en {minutos} minuto(s).'},
                status=status.HTTP_423_LOCKED,
            )

        try:
            response = super().post(request, *args, **kwargs)
        except (AuthenticationFailed, InvalidToken, TokenError):
            se_bloqueo, dato = registrar_fallo_login(username)
            registrar_auditoria(
                accion='LOGIN_FAIL',
                modelo='AuthJWT',
                objeto_id=username,
                detalle=f'Intento fallido JWT para @{username} (bloqueado={se_bloqueo})',
                request=request,
            )
            if se_bloqueo:
                return Response(
                    {'detail': f'Cuenta bloqueada por {dato} minuto(s) por exceso de intentos fallidos.'},
                    status=status.HTTP_423_LOCKED,
                )
            raise

        limpiar_fallos_login(username)
        registrar_auditoria(
            accion='LOGIN_OK',
            modelo='AuthJWT',
            objeto_id=username,
            detalle=f'Inicio de sesión JWT exitoso para @{username}',
            request=request,
        )
        return response


class SolicitarResetPasswordAPIView(APIView):
    """Endpoint REST blindado para recuperación de contraseña desde la app Flutter."""
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'password_reset'

    def post(self, request):
        email = str(request.data.get('email', '')).strip().lower()
        form = PasswordResetForm({'email': email})
        if not form.is_valid():
            return Response(
                {'detail': 'Ingresa un correo electrónico válido.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        ip = (
            request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[0].strip()
            or request.META.get('REMOTE_ADDR', '')
        )
        if not verificar_limite_reset(ip, email):
            registrar_auditoria(
                accion='PASSWORD_RESET_BLOCKED',
                modelo='AuthMobile',
                objeto_id=email,
                detalle=f'Límite de reset excedido en App Móvil desde IP {ip}',
                request=request,
            )
            return Response(
                {'detail': 'Demasiadas solicitudes. Intenta nuevamente en 15 minutos.'},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        try:
            form.save(
                request=request,
                use_https=request.is_secure() or not settings.DEBUG,
                from_email=settings.DEFAULT_FROM_EMAIL,
            )
        except Exception:
            return Response(
                {'detail': 'No pudimos enviar el correo en este momento. Intenta más tarde.'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        registrar_auditoria(
            accion='PASSWORD_RESET_REQ',
            modelo='AuthMobile',
            objeto_id=email,
            detalle=f'Solicitud de restablecimiento desde App Móvil para {email}',
            request=request,
        )
        return Response(
            {'detail': 'Si el correo está registrado, recibirás un enlace para restablecer tu contraseña.'},
            status=status.HTTP_200_OK,
        )


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([ScopedRateThrottle])
def registrar_usuario(request):
    serializer = RegistroSerializer(data=request.data)
    if serializer.is_valid():
        usuario = serializer.save()
        registrar_auditoria(
            accion='CREATE',
            modelo='User',
            objeto_id=usuario.id,
            detalle=f'Registro de nuevo cliente @{usuario.username}',
            usuario=usuario,
            request=request,
        )
        return Response({
            'mensaje': 'Cuenta creada exitosamente.',
            'usuario': {
                'id': usuario.id,
                'username': usuario.username,
                'nombre': usuario.first_name,
                'apellido': usuario.last_name,
                'email': usuario.email,
                'rol': 'CLIENTE'
            }
        }, status=status.HTTP_201_CREATED)

    return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


registrar_usuario.throttle_scope = 'registro'


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def actualizar_configuracion(request):
    try:
        dispositivo = request.user.dispositivos.first()
        if dispositivo is None:
            return Response({'error': 'No tienes un dispositivo asociado.'}, status=status.HTTP_400_BAD_REQUEST)

        cultivo = dispositivo.cultivos.filter(activo=True).first()
        if cultivo is None:
            return Response({'error': 'El dispositivo no tiene un cultivo activo.'}, status=status.HTTP_400_BAD_REQUEST)

        if request.method == 'GET':
            reglas = {
                regla.variable: {'minimo': regla.rango_minimo, 'maximo': regla.rango_maximo}
                for regla in cultivo.reglas.all()
            }
            return Response({
                'usuario_nombre': f"{request.user.first_name} {request.user.last_name}".strip() or request.user.username,
                'torre_nombre': dispositivo.nombre_instalacion,
                'tipo_planta': cultivo.tipo_planta,
                'esta_en_linea': dispositivo.esta_en_linea,
                'ultima_comunicacion': dispositivo.ultima_comunicacion,
                'reglas': reglas
            })

        tipo_planta = request.data.get('tipo_planta')
        if tipo_planta is not None:
            tipo_planta = str(tipo_planta).strip()
            if not tipo_planta or len(tipo_planta) > 100:
                return Response({'error': 'El nombre de la planta no es válido.'}, status=status.HTTP_400_BAD_REQUEST)
            cultivo.tipo_planta = tipo_planta

        variables = {
            'TEMP': ('temp_min', 'temp_max'),
            'PH': ('ph_min', 'ph_max'),
            'AGUA': ('agua_min', 'agua_max'),
            'NUT_A': ('nut_a_min', 'nut_a_max'),
            'NUT_B': ('nut_b_min', 'nut_b_max'),
        }

        reglas = {}
        for variable, campos in variables.items():
            campo_min, campo_max = campos
            if campo_min not in request.data and campo_max not in request.data:
                continue

            regla_actual = cultivo.reglas.filter(variable=variable).first()
            minimo = request.data.get(campo_min, regla_actual.rango_minimo if regla_actual else None)
            maximo = request.data.get(campo_max, regla_actual.rango_maximo if regla_actual else None)

            if minimo is None or maximo is None:
                return Response({'error': f'Faltan valores para {variable}.'}, status=status.HTTP_400_BAD_REQUEST)

            try:
                minimo = float(minimo)
                maximo = float(maximo)
            except (ValueError, TypeError):
                return Response({'error': f'Los valores de {variable} deben ser numéricos.'}, status=status.HTTP_400_BAD_REQUEST)

            if not math.isfinite(minimo) or not math.isfinite(maximo):
                return Response({'error': f'Los valores de {variable} no son válidos.'}, status=status.HTTP_400_BAD_REQUEST)

            if minimo >= maximo:
                return Response({'error': f'El mínimo de {variable} debe ser menor que el máximo.'}, status=status.HTTP_400_BAD_REQUEST)

            reglas[variable] = {'rango_minimo': minimo, 'rango_maximo': maximo}

        with transaction.atomic():
            cultivo.save()
            for variable, valores in reglas.items():
                ReglaUmbral.objects.update_or_create(
                    cultivo=cultivo,
                    variable=variable,
                    defaults=valores
                )

        registrar_auditoria(
            accion='CONFIG',
            modelo='Cultivo',
            objeto_id=cultivo.id,
            detalle=f'Actualización de {cultivo.tipo_planta}. Variables: {list(reglas.keys())}',
            request=request,
        )

        return Response({
            'mensaje': 'Configuración guardada exitosamente.',
            'tipo_planta': cultivo.tipo_planta,
            'reglas_actualizadas': list(reglas.keys())
        }, status=status.HTTP_200_OK)

    except Exception:
        logger.exception('Error en configuración')
        return Response({'error': 'No se pudo procesar la configuración.'}, status=status.HTTP_400_BAD_REQUEST)


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def gestionar_alertas(request):
    usuario = request.user
    if usuario.is_superuser or usuario.is_staff:
        alertas_queryset = AlertaGenerada.objects.all()
    else:
        alertas_queryset = AlertaGenerada.objects.filter(medicion__dispositivo__usuario_encargado=usuario)

    if request.method == 'GET':
        incluir_resueltas = request.query_params.get('incluir_resueltas', '').lower() == 'true'
        if not incluir_resueltas:
            alertas_queryset = alertas_queryset.filter(resuelta=False)

        alertas = alertas_queryset.select_related(
            'medicion', 'medicion__dispositivo', 'cultivo', 'resuelta_por'
        ).order_by('-fecha_alerta')[:25]

        data = [
            {
                'id': alerta.id,
                'mensaje': alerta.mensaje,
                'variable': alerta.variable,
                'resuelta': alerta.resuelta,
                'fecha_alerta': alerta.fecha_alerta,
                'fecha_resolucion': alerta.fecha_resolucion,
                'resuelta_por': alerta.resuelta_por.username if alerta.resuelta_por else None,
            }
            for alerta in alertas
        ]
        return Response(data)

    alerta_id = request.data.get('id')
    if alerta_id is None:
        return Response({'error': 'Debes proporcionar el ID de la alerta.'}, status=status.HTTP_400_BAD_REQUEST)

    alerta = alertas_queryset.filter(id=alerta_id, resuelta=False).first()
    if alerta is None:
        return Response({'error': 'No se encontró la alerta activa.'}, status=status.HTTP_404_NOT_FOUND)

    alerta.resuelta = True
    alerta.fecha_resolucion = timezone.now()
    alerta.resuelta_por = usuario
    alerta.save(update_fields=['resuelta', 'fecha_resolucion', 'resuelta_por'])

    registrar_auditoria(
        accion='ALERTA_RESUELTA',
        modelo='AlertaGenerada',
        objeto_id=alerta.id,
        detalle=f'Alerta resuelta: {alerta.mensaje}',
        request=request,
    )

    return Response({
        'mensaje': 'Alerta resuelta exitosamente.',
        'id': alerta.id,
        'fecha_resolucion': alerta.fecha_resolucion,
    })


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def reportar_falla_cliente(request):
    """Permite al cliente reportar una falla desde la app móvil hacia el Admin."""
    dispositivo = request.user.dispositivos.first()
    if dispositivo is None:
        return Response({'error': 'No tienes un dispositivo asociado.'}, status=status.HTTP_400_BAD_REQUEST)

    motivo = str(request.data.get('motivo', '')).strip()
    detalle = str(request.data.get('detalle', '')).strip()

    if not motivo:
        return Response({'error': 'Debes seleccionar un motivo.'}, status=status.HTTP_400_BAD_REQUEST)

    if motivo == 'Otro':
        if not detalle:
            return Response({'error': 'Debes describir el problema.'}, status=status.HTTP_400_BAD_REQUEST)
        texto_reporte = f"Otro: {detalle}"
    else:
        texto_reporte = motivo

    informe = InformeFalla.objects.create(
        dispositivo=dispositivo,
        reporte_cliente=texto_reporte,
        descripcion='',
        estado='POR_ASIGNAR'
    )

    registrar_auditoria(
        accion='CREATE',
        modelo='InformeFalla',
        objeto_id=informe.id,
        detalle=f'Reporte de falla cliente en {dispositivo.nombre_instalacion}: {texto_reporte}',
        request=request,
    )

    return Response({'mensaje': 'Reporte enviado al administrador correctamente.'}, status=status.HTTP_201_CREATED)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def mis_cultivos(request):
    """Devuelve todas las plantaciones asignadas a los dispositivos del usuario."""
    cultivos = Cultivo.objects.filter(
        dispositivo__usuario_encargado=request.user,
        activo=True
    ).select_related('dispositivo').prefetch_related('reglas')

    data = []
    for c in cultivos:
        reglas = {
            r.variable: {'minimo': r.rango_minimo, 'maximo': r.rango_maximo}
            for r in c.reglas.all()
        }
        data.append({
            'id': c.id,
            'tipo_planta': c.tipo_planta,
            'semanas_ciclo': c.semanas_ciclo,
            'dispositivo_id': c.dispositivo.id,
            'dispositivo_nombre': c.dispositivo.nombre_instalacion,
            'esta_en_linea': c.dispositivo.esta_en_linea,
            'reglas': reglas,
            'fecha_cosecha': c.fecha_estimada_cosecha.strftime('%d/%m/%Y'),
            'listo_para_cosechar': c.listo_para_cosechar,
            'mensaje_cosecha': c.mensaje_cosecha,
        })

    return Response(data)