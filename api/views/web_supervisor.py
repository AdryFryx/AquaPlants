import json
from datetime import datetime, timedelta

from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.db.models import Count
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.conf import settings

from ..models import InformeFalla, Medicion, AlertaGenerada, Dispositivo, SensorExterno
from ..permissions import es_administrador, es_supervisor, es_tecnico
from ..services.auditoria import registrar_auditoria


def render_dashboard_supervisor(request):
    usuario_actual = request.user
    hoy = timezone.localdate()
    hoy_str = hoy.strftime('%Y-%m-%d')

    dias_param = request.GET.get('dias', '')
    dias_filtro = int(dias_param) if dias_param in ('1', '7', '30') else None
    fecha_desde = request.GET.get('fecha_desde', '').strip()
    fecha_hasta = request.GET.get('fecha_hasta', '').strip()

    informes = InformeFalla.objects.filter(
        supervisor_asignado=usuario_actual,
        estado='PENDIENTE'
    ).select_related('dispositivo', 'dispositivo__usuario_encargado', 'administrador_creador')

    informes_resueltos_qs = InformeFalla.objects.filter(
        supervisor_asignado=usuario_actual,
        estado='RESUELTO'
    ).select_related('dispositivo').order_by('-fecha_resolucion')

    informes_resueltos = list(informes_resueltos_qs[:15])
    total_pendientes = informes.count()
    total_resueltos = informes_resueltos_qs.count()
    total_tickets = total_pendientes + total_resueltos
    tasa_resolucion = round((total_resueltos / total_tickets) * 100, 1) if total_tickets else 100.0

    # Tiempo promedio de resolución en horas
    tiempos = [
        (inf.fecha_resolucion - inf.fecha_creacion).total_seconds() / 3600
        for inf in informes_resueltos
        if inf.fecha_resolucion and inf.fecha_creacion
    ]
    tiempo_promedio_hrs = round(sum(tiempos) / len(tiempos), 1) if tiempos else 0.0

    # Dispositivos históricos + pendientes asignados al supervisor
    dispositivos_ids = list(
        InformeFalla.objects.filter(supervisor_asignado=usuario_actual)
        .values_list('dispositivo_id', flat=True)
        .distinct()
    )
    dispositivos_asignados = list(Dispositivo.objects.filter(id__in=dispositivos_ids).prefetch_related('sensores_externos'))

    alertas_activas = AlertaGenerada.objects.filter(
        medicion__dispositivo_id__in=dispositivos_ids,
        resuelta=False
    ).select_related('medicion__dispositivo').order_by('-fecha_alerta')[:10]

    # Distribución de alertas por variable (para decisiones de mantenimiento preventivo)
    alertas_por_var_qs = (
        AlertaGenerada.objects.filter(medicion__dispositivo_id__in=dispositivos_ids)
        .values('variable')
        .annotate(total=Count('id'))
        .order_by('-total')
    )
    mapa_vars = {
        'TEMP': 'Temperatura',
        'PH': 'pH',
        'AGUA': 'Nivel Agua',
        'NUT_A': 'Nutriente A',
        'NUT_B': 'Nutriente B',
        'HUM_AMB': 'Humedad Ambiente'
    }
    alertas_var_labels = [mapa_vars.get(a['variable'], a['variable']) for a in alertas_por_var_qs]
    alertas_var_data = [a['total'] for a in alertas_por_var_qs]

    # Filtro de fechas personalizadas (sin permitir fechas futuras)
    dt_desde = dt_hasta = None
    fecha_futura_ajustada = False
    try:
        if fecha_desde:
            dt_desde = datetime.strptime(fecha_desde, '%Y-%m-%d').date()
            if dt_desde > hoy:
                dt_desde = hoy
                fecha_futura_ajustada = True
            fecha_desde = dt_desde.strftime('%Y-%m-%d')
        if fecha_hasta:
            dt_hasta = datetime.strptime(fecha_hasta, '%Y-%m-%d').date()
            if dt_hasta > hoy:
                dt_hasta = hoy
                fecha_futura_ajustada = True
            fecha_hasta = dt_hasta.strftime('%Y-%m-%d')
    except ValueError:
        dt_desde = dt_hasta = None

    if fecha_futura_ajustada:
        messages.warning(request, 'No se permiten fechas futuras; se ajustaron a la fecha actual.')

    def _filtrar_mediciones(dispositivo, limite=30):
        qs = Medicion.objects.filter(dispositivo=dispositivo)
        if dt_desde:
            qs = qs.filter(timestamp__date__gte=dt_desde)
        if dt_hasta:
            qs = qs.filter(timestamp__date__lte=dt_hasta)
        if not dt_desde and not dt_hasta:
            if dias_filtro:
                qs = qs.filter(timestamp__gte=timezone.now() - timedelta(days=dias_filtro))
            else:
                limite = 15
        meds = list(qs.order_by('-timestamp')[:limite])
        meds.reverse()
        return meds

    # Datos para los modales de análisis por ticket
    datos_graficos = {}
    for informe in informes:
        mediciones = _filtrar_mediciones(informe.dispositivo)
        datos_graficos[str(informe.id)] = {
            'etiquetas': [m.timestamp.strftime('%d/%m %H:%M') for m in mediciones],
            'temperatura': [m.temperatura if m.temperatura is not None else 0 for m in mediciones],
            'ph': [m.ph if m.ph is not None else 0 for m in mediciones],
            'agua': [m.nivel_agua if m.nivel_agua is not None else 0 for m in mediciones],
            'nutriente_a': [m.nutriente_a if m.nutriente_a is not None else 0 for m in mediciones],
            'nutriente_b': [m.nutriente_b if m.nutriente_b is not None else 0 for m in mediciones],
        }

    # Tendencia consolidada de la torre seleccionada en el panel principal
    disp_sel_id = request.GET.get('disp_id')
    disp_sel = next((d for d in dispositivos_asignados if str(d.id) == str(disp_sel_id)), None)
    if disp_sel is None and dispositivos_asignados:
        disp_sel = dispositivos_asignados[0]

    meds_tendencia = _filtrar_mediciones(disp_sel, limite=40) if disp_sel else []
    tendencia_supervisor = {
        'dispositivo': disp_sel.nombre_instalacion if disp_sel else 'Sin torre asignada',
        'etiquetas': [m.timestamp.strftime('%d/%m %H:%M') for m in meds_tendencia],
        'temperatura': [m.temperatura if m.temperatura is not None else 0 for m in meds_tendencia],
        'ph': [m.ph if m.ph is not None else 0 for m in meds_tendencia],
        'agua': [m.nivel_agua if m.nivel_agua is not None else 0 for m in meds_tendencia],
        'alertas_labels': alertas_var_labels,
        'alertas_data': alertas_var_data,
    }

    contexto = {
        'rol': 'Supervisor',
        'hoy_str': hoy_str,
        'informes_pendientes': informes,
        'informes_resueltos': informes_resueltos,
        'alertas_activas': alertas_activas,
        'dispositivos_asignados': dispositivos_asignados,
        'disp_sel': disp_sel,
        'total_pendientes': total_pendientes,
        'total_resueltos': total_resueltos,
        'tasa_resolucion': tasa_resolucion,
        'tiempo_promedio_hrs': tiempo_promedio_hrs,
        'dias_filtro': dias_param,
        'fecha_desde': fecha_desde,
        'fecha_hasta': fecha_hasta,
        'datos_graficos': datos_graficos,
        'tendencia_supervisor': tendencia_supervisor,
        'app_version': getattr(settings, 'APP_VERSION', 'v2.0.0 — AquaBrain II'),
        'puertos_jack': SensorExterno.PUERTOS_JACK,
        'tipos_sensor_jack': SensorExterno.TIPOS_SENSOR,
    }
    return render(request, 'api/dashboard_supervisor.html', contexto)


@login_required(login_url='login_web')
@require_POST
def resolver_informe(request):
    if not (es_supervisor(request.user) or es_tecnico(request.user) or es_administrador(request.user)):
        messages.error(request, 'No tienes permisos para resolver tickets.')
        return redirect('login_web')

    informe_id = request.POST.get('informe_id')
    comentario = request.POST.get('comentario', '').strip() or 'Resuelto sin comentarios adicionales.'

    informe = get_object_or_404(InformeFalla, id=informe_id, estado__in=['PENDIENTE', 'REVISION'])

    es_asignado = (
        informe.supervisor_asignado_id == request.user.id
        or informe.tecnico_asignado_id == request.user.id
    )
    if not es_administrador(request.user) and not es_asignado:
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