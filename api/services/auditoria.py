from ..models import BitacoraAuditoria


def obtener_ip_cliente(request):
    if request is None:
        return None
    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded_for:
        return x_forwarded_for.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR')


def registrar_auditoria(accion, modelo, objeto_id='', detalle='', usuario=None, request=None):
    if usuario is None and request is not None and getattr(request, 'user', None) and request.user.is_authenticated:
        usuario = request.user

    return BitacoraAuditoria.objects.create(
        usuario=usuario,
        accion=accion,
        modelo=modelo,
        objeto_id=str(objeto_id) if objeto_id is not None else '',
        detalle=detalle,
        ip_origen=obtener_ip_cliente(request),
    )