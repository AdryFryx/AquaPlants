from datetime import timedelta
from django.utils import timezone
from ..models import ConfiguracionSeguridad, ControlBloqueoLogin


def verificar_bloqueo(username):
    """Retorna (esta_bloqueado: bool, minutos_restantes: int)."""
    if not username:
        return False, 0
    registro = ControlBloqueoLogin.objects.filter(username=username).first()
    if registro and registro.bloqueado_hasta:
        ahora = timezone.now()
        if registro.bloqueado_hasta > ahora:
            restantes = int((registro.bloqueado_hasta - ahora).total_seconds() // 60) + 1
            return True, restantes
        # Si ya expiró el bloqueo, reiniciamos el contador
        registro.intentos_fallidos = 0
        registro.bloqueado_hasta = None
        registro.save(update_fields=['intentos_fallidos', 'bloqueado_hasta'])
    return False, 0


def registrar_fallo_login(username):
    """Suma un intento fallido y bloquea si alcanza el límite configurado por el Admin."""
    if not username:
        return False, 0
    config = ConfiguracionSeguridad.obtener()
    registro, _ = ControlBloqueoLogin.objects.get_or_create(username=username)
    registro.intentos_fallidos += 1

    if registro.intentos_fallidos >= config.max_intentos_fallidos:
        registro.bloqueado_hasta = timezone.now() + timedelta(minutes=config.minutos_bloqueo)
        registro.save(update_fields=['intentos_fallidos', 'bloqueado_hasta', 'ultimo_intento'])
        return True, config.minutos_bloqueo

    registro.save(update_fields=['intentos_fallidos', 'ultimo_intento'])
    return False, config.max_intentos_fallidos - registro.intentos_fallidos


def limpiar_fallos_login(username):
    """Reinicia el contador cuando el usuario inicia sesión correctamente."""
    if not username:
        return
    ControlBloqueoLogin.objects.filter(username=username).update(
        intentos_fallidos=0,
        bloqueado_hasta=None
    )