from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from ..models import Dispositivo, InformeFalla
from ..permissions import es_administrador, es_tecnico
from ..services.auditoria import registrar_auditoria


def render_dashboard_tecnico(request):
    usuario = request.user
    tickets_pendientes = InformeFalla.objects.filter(
        tecnico_asignado=usuario,
        estado__in=['PENDIENTE', 'REVISION'],
    ).select_related(
        'dispositivo', 'dispositivo__usuario_encargado', 'administrador_creador', 'operador_responsable'
    ).order_by('-fecha_creacion')

    tickets_resueltos = InformeFalla.objects.filter(
        tecnico_asignado=usuario,
        estado='RESUELTO',
    ).select_related('dispositivo', 'operador_responsable').order_by('-fecha_resolucion')[:20]

    dispositivos = Dispositivo.objects.all().select_related('usuario_encargado').prefetch_related('sensores_externos')

    contexto = {
        'rol': 'Técnico',
        'app_version': getattr(settings, 'APP_VERSION', 'v2.0.0 — AquaBrain II'),
        'tickets_pendientes': tickets_pendientes,
        'tickets_resueltos': tickets_resueltos,
        'total_pendientes': tickets_pendientes.count(),
        'total_resueltos': InformeFalla.objects.filter(tecnico_asignado=usuario, estado='RESUELTO').count(),
        'dispositivos': dispositivos,
    }
    return render(request, 'api/dashboard_tecnico.html', contexto)


@login_required(login_url='login_web')
@require_POST
def levantar_incidencia_terreno(request):
    """Permite al Técnico levantar una incidencia tras visita en terreno (sensores/bombas)."""
    if not (es_tecnico(request.user) or es_administrador(request.user)):
        messages.error(request, 'No tienes permisos para levantar incidencias en terreno.')
        return redirect('dashboard_admin')

    dispositivo_id = request.POST.get('dispositivo_id')
    tipo_incidencia = request.POST.get('tipo_incidencia', 'TECNICA')
    if tipo_incidencia not in ('TECNICA', 'PRODUCCION'):
        tipo_incidencia = 'TECNICA'
    descripcion = request.POST.get('descripcion', '').strip()

    if not descripcion:
        messages.error(request, 'Debes ingresar una descripción de la incidencia en terreno.')
        return redirect('dashboard_admin')

    dispositivo = get_object_or_404(Dispositivo, id=dispositivo_id)
    informe = InformeFalla.objects.create(
        dispositivo=dispositivo,
        tipo_incidencia=tipo_incidencia,
        operador_responsable=request.user,
        tecnico_asignado=request.user if tipo_incidencia == 'TECNICA' else None,
        descripcion=f'[Terreno @{request.user.username}] {descripcion}',
        estado='PENDIENTE' if tipo_incidencia == 'TECNICA' else 'POR_ASIGNAR',
        levantada_en_terreno=True,
    )

    registrar_auditoria(
        accion='CREATE',
        modelo='InformeFalla',
        objeto_id=informe.id,
        detalle=f'Incidencia {tipo_incidencia} levantada en terreno para {dispositivo.nombre_instalacion}',
        request=request,
    )
    messages.success(request, f'Incidencia #{informe.id} registrada correctamente desde terreno.')
    return redirect('dashboard_admin')