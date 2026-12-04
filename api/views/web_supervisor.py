import json
from datetime import timedelta

from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.utils import timezone
from django.views.decorators.http import require_POST

from ..models import InformeFalla, Medicion, AlertaGenerada
from ..permissions import es_administrador, es_supervisor
from ..services.auditoria import registrar_auditoria


def render_dashboard_supervisor(request):
    usuario_actual = request.user
    dias_param = request.GET.get('dias', '')
    dias_filtro = int(dias_param) if dias_param in ('1', '7', '30') else None

    informes = InformeFalla.objects.filter(
        supervisor_asignado=usuario_actual,
        estado='PENDIENTE'
    ).select_related('dispositivo', 'dispositivo__usuario_encargado', 'administrador_creador')

    informes_resueltos = InformeFalla.objects.filter(
        supervisor_asignado=usuario_actual,
        estado='RESUELTO'
    ).select_related('dispositivo').order_by('-fecha_resolucion')[:15]

    # Tiempo promedio de resolución en horas
    tiempos = [
        (inf.fecha_resolucion - inf.fecha_creacion).total_seconds() / 3600
        for inf in informes_resueltos
        if inf.fecha_resolucion and inf.fecha_creacion
    ]
    tiempo_promedio_hrs = round(sum(tiempos) / len(tiempos), 1) if tiempos else 0.0

    # Alertas activas en los dispositivos asignados al supervisor
    dispositivos_ids = list(informes.values_list('dispositivo_id', flat=True).distinct())
    alertas_activas = AlertaGenerada.objects.filter(
        medicion__dispositivo_id__in=dispositivos_ids,
        resuelta=False
    ).select_related('medicion__dispositivo').order_by('-fecha_alerta')[:10]

    datos_graficos = {}
    for informe in informes:
        qs = Medicion.objects.filter(dispositivo=informe.dispositivo)
        if dias_filtro:
            qs = qs.filter(timestamp__gte=timezone.now() - timedelta(days=dias_filtro))
            mediciones = list(qs.order_by('-timestamp')[:30])
        else:
            mediciones = list(qs.order_by('-timestamp')[:15])
        mediciones.reverse()

        datos_graficos[informe.id] = {
            'etiquetas': [m.timestamp.strftime('%d/%m %H:%M') if dias_filtro else m.timestamp.strftime('%H:%M') for m in mediciones],
            'temperatura': [m.temperatura if m.temperatura is not None else 0 for m in mediciones],
            'ph': [m.ph if m.ph is not None else 0 for m in mediciones],
            'agua': [m.nivel_agua if m.nivel_agua is not None else 0 for m in mediciones],
            'nutriente_a': [m.nutriente_a if m.nutriente_a is not None else 0 for m in mediciones],
            'nutriente_b': [m.nutriente_b if m.nutriente_b is not None else 0 for m in mediciones],
        }

    contexto = {
        'rol': 'Supervisor',
        'informes_pendientes': informes,
        'informes_resueltos': informes_resueltos,
        'alertas_activas': alertas_activas,
        'total_pendientes': informes.count(),
        'total_resueltos': InformeFalla.objects.filter(supervisor_asignado=usuario_actual, estado='RESUELTO').count(),
        'tiempo_promedio_hrs': tiempo_promedio_hrs,
        'dias_filtro': dias_param,
        'datos_graficos_json': json.dumps(datos_graficos),
    }
    return render(request, 'api/dashboard_supervisor.html', contexto)


@login_required(login_url='login_web')
@require_POST
def resolver_informe(request):
    if not (es_supervisor(request.user) or es_administrador(request.user)):
        messages.error(request, 'No tienes permisos para resolver tickets.')
        return redirect('login_web')

    informe_id = request.POST.get('informe_id')
    comentario = request.POST.get('comentario', '').strip() or 'Resuelto sin comentarios adicionales.'

    informe = get_object_or_404(InformeFalla, id=informe_id, estado='PENDIENTE')

    if not es_administrador(request.user) and informe.supervisor_asignado_id != request.user.id:
        messages.error(request, 'Solo puedes resolver tickets asignados a tu cuenta.')
        return redirect('dashboard_admin')

    informe.estado = 'RESUELTO'
    informe.comentario_resolucion = comentario
    informe.fecha_resolucion = timezone.now()
    informe.save(update_fields=['estado', 'comentario_resolucion', 'fecha_resolucion'])

    registrar_auditoria(
        accion='UPDATE',
        modelo='InformeFalla',
        objeto_id=informe.id,
        detalle=f'Ticket #{informe.id} resuelto por @{request.user.username}: {comentario[:120]}',
        request=request,
    )

    messages.success(request, '¡Ticket cerrado exitosamente con tu feedback guardado!')
    return redirect('dashboard_admin')