import json
import urllib.parse
import urllib.request

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login as auth_login, logout as auth_logout
from django.contrib.auth.forms import PasswordResetForm
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from ..models import ConfiguracionSeguridad
from ..permissions import es_staff_aquaplants
from ..services.auditoria import registrar_auditoria
from ..services.seguridad import (
    limpiar_fallos_login,
    registrar_fallo_login,
    verificar_bloqueo,
    verificar_limite_reset,
)


def _verificar_turnstile(request):
    """Valida el token de Cloudflare Turnstile si está habilitado y configurado."""
    config = ConfiguracionSeguridad.obtener()
    secret = getattr(settings, 'TURNSTILE_SECRET_KEY', '')
    if not config.captcha_habilitado or not secret:
        return True

    token = request.POST.get('cf-turnstile-response', '').strip()
    if not token:
        return False

    payload = urllib.parse.urlencode({
        'secret': secret,
        'response': token,
        'remoteip': (
            request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[0].strip()
            or request.META.get('REMOTE_ADDR', '')
        ),
    }).encode('utf-8')

    try:
        req = urllib.request.Request(
            'https://challenges.cloudflare.com/turnstile/v0/siteverify',
            data=payload, 
            method='POST',
        )
        with urllib.request.urlopen(req, timeout=5) as resp: # nosec B310
            data = json.loads(resp.read().decode('utf-8'))
            return bool(data.get('success', False))
    except Exception:
        return False


def login_web(request):
    if request.user.is_authenticated:
        return redirect('dashboard_admin')

    config_seg = ConfiguracionSeguridad.obtener()
    contexto = {
        'app_version': getattr(settings, 'APP_VERSION', 'v2.0.0 — AquaBrain II'),
        'turnstile_site_key': (
            getattr(settings, 'TURNSTILE_SITE_KEY', '')
            if config_seg.captcha_habilitado
            else ''
        ),
    }

    if request.method == 'POST':
        usuario = request.POST.get('username', '').strip()
        contrasena = request.POST.get('password', '')

        if not _verificar_turnstile(request):
            registrar_auditoria(
                accion='LOGIN_FAIL',
                modelo='AuthWeb',
                objeto_id=usuario or 'anonimo',
                detalle=f'Verificación CAPTCHA/Turnstile fallida para @{usuario}',
                request=request,
            )
            messages.error(request, 'Por favor completa la verificación de seguridad (CAPTCHA).')
            return render(request, 'api/login_web.html', contexto)

        bloqueado, minutos = verificar_bloqueo(usuario)
        if bloqueado:
            messages.error(request, f'Cuenta bloqueada temporalmente. Intenta en {minutos} minuto(s).')
            return render(request, 'api/login_web.html', contexto)

        user = authenticate(request, username=usuario, password=contrasena)

        if user is not None:
            if es_staff_aquaplants(user):
                limpiar_fallos_login(usuario)
                auth_login(request, user)
                registrar_auditoria(
                    accion='LOGIN_OK',
                    modelo='AuthWeb',
                    objeto_id=user.id,
                    detalle=f'Ingreso web exitoso de @{user.username}',
                    usuario=user,
                    request=request,
                )
                return redirect('dashboard_admin')
            else:
                registrar_auditoria(
                    accion='LOGIN_FAIL',
                    modelo='AuthWeb',
                    objeto_id=user.id,
                    detalle=f'Intento de acceso web sin rol autorizado: @{user.username}',
                    usuario=user,
                    request=request,
                )
                messages.error(request, 'No tienes permisos de Administrador, Supervisor o Técnico para entrar aquí.')
        else:
            se_bloqueo, dato = registrar_fallo_login(usuario)
            registrar_auditoria(
                accion='LOGIN_FAIL',
                modelo='AuthWeb',
                objeto_id=usuario or 'anonimo',
                detalle=f'Credenciales inválidas en panel web para @{usuario} (bloqueado={se_bloqueo})',
                request=request,
            )
            if se_bloqueo:
                messages.error(request, f'Cuenta bloqueada por {dato} minuto(s) por demasiados intentos fallidos.')
            else:
                messages.error(request, 'Usuario o contraseña incorrectos.')

    return render(request, 'api/login_web.html', contexto)


@require_POST
def solicitar_reset_password(request):
    """Endpoint AJAX blindado para restablecimiento de contraseña desde el login web."""
    form = PasswordResetForm(request.POST)
    if not form.is_valid():
        return JsonResponse(
            {'ok': False, 'error': 'Ingresa un correo electrónico válido.'},
            status=400,
        )

    email = form.cleaned_data['email'].strip().lower()
    ip = (
        request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[0].strip()
        or request.META.get('REMOTE_ADDR', '')
    )

    if not verificar_limite_reset(ip, email):
        registrar_auditoria(
            accion='PASSWORD_RESET_BLOCKED',
            modelo='AuthWeb',
            objeto_id=email,
            detalle=f'Límite de solicitudes de restablecimiento excedido desde IP {ip}',
            request=request,
        )
        return JsonResponse(
            {'ok': False, 'error': 'Has realizado demasiadas solicitudes. Intenta nuevamente en 15 minutos.'},
            status=429,
        )

    try:
        form.save(
            request=request,
            use_https=request.is_secure() or not settings.DEBUG,
            from_email=settings.DEFAULT_FROM_EMAIL,
        )
    except Exception:
        return JsonResponse(
            {'ok': False, 'error': 'No pudimos enviar el correo en este momento. Intenta más tarde.'},
            status=503,
        )

    registrar_auditoria(
        accion='PASSWORD_RESET_REQ',
        modelo='AuthWeb',
        objeto_id=email,
        detalle=f'Solicitud de restablecimiento procesada para {email}',
        request=request,
    )

    return JsonResponse({
        'ok': True,
        'mensaje': 'Si el correo está registrado, recibirás un enlace para restablecer tu contraseña.',
    })


def logout_web(request):
    auth_logout(request)
    messages.success(request, 'Has cerrado sesión exitosamente.')
    return redirect('login_web')