import json
from datetime import datetime, timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import Group, User
from django.db.models import Avg, Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from ..models import (
    AlertaGenerada,
    ConfiguracionSeguridad,
    Cultivo,
    Dispositivo,
    InformeFalla,
    Medicion,
    ParametroSistema,
    SensorExterno,
)
from ..permissions import es_administrador, es_supervisor, es_tecnico
from ..services.auditoria import registrar_auditoria
from .presets import PLANTACIONES_PRESETS, aplicar_preset_a_cultivo, obtener_especie_base
from .web_supervisor import render_dashboard_supervisor
from .web_tecnico import render_dashboard_tecnico


def _resumen_dia_cultivo(cultivo, fecha_obj):
    """Calcula KPIs diarios, estabilidad y serie por hora (00:00-23:00) para una fecha exacta."""
    mediciones = list(
        Medicion.objects.filter(
            dispositivo=cultivo.dispositivo,
            timestamp__date=fecha_obj,
        ).order_by('timestamp')
    )
    total = len(mediciones)
    alertas_dia = AlertaGenerada.objects.filter(
        medicion__dispositivo=cultivo.dispositivo,
        fecha_alerta__date=fecha_obj,
    ).count()

    reglas = {r.variable: (r.rango_minimo, r.rango_maximo) for r in cultivo.reglas.all()}
    horas = {h: {'temperatura': [], 'ph': [], 'nivel_agua': [], 'nutriente_a': [], 'nutriente_b': []} for h in range(24)}

    estables = 0
    for m in mediciones:
        hora = timezone.localtime(m.timestamp).hour if timezone.is_aware(m.timestamp) else m.timestamp.hour
        for campo in ('temperatura', 'ph', 'nivel_agua', 'nutriente_a', 'nutriente_b'):
            val = getattr(m, campo)
            if val is not None:
                horas[hora][campo].append(val)

        ok = True
        mapeo = [
            ('TEMP', m.temperatura),
            ('PH', m.ph),
            ('AGUA', m.nivel_agua),
            ('NUT_A', m.nutriente_a),
            ('NUT_B', m.nutriente_b),
        ]
        for cod, val in mapeo:
            if cod in reglas and val is not None:
                rmin, rmax = reglas[cod]
                if not (rmin <= val <= rmax):
                    ok = False
                    break
        if ok:
            estables += 1

    def prom(campo):
        vals = [getattr(m, campo) for m in mediciones if getattr(m, campo) is not None]
        return round(sum(vals) / len(vals), 2) if vals else None

    series_horarias = {}
    for campo in ('temperatura', 'ph', 'nivel_agua', 'nutriente_a', 'nutriente_b'):
        series_horarias[campo] = [
            round(sum(horas[h][campo]) / len(horas[h][campo]), 2) if horas[h][campo] else None
            for h in range(24)
        ]

    return {
        'fecha': fecha_obj.strftime('%Y-%m-%d'),
        'fecha_display': fecha_obj.strftime('%d/%m/%Y'),
        'total_mediciones': total,
        'temperatura': prom('temperatura'),
        'ph': prom('ph'),
        'nivel_agua': prom('nivel_agua'),
        'nutriente_a': prom('nutriente_a'),
        'nutriente_b': prom('nutriente_b'),
        'alertas': alertas_dia,
        'estabilidad': round((estables / total) * 100, 1) if total else None,
        'series_horarias': series_horarias,
    }


@login_required(login_url='login_web')
def dashboard_admin(request):
    usuario_actual = request.user

    if not (es_administrador(usuario_actual) or es_supervisor(usuario_actual) or es_tecnico(usuario_actual)):
        return redirect('login_web')

    if es_administrador(usuario_actual):
        clientes = User.objects.filter(groups__name='CLIENTE').select_related('perfil')
        dispositivos = list(
            Dispositivo.objects.all()
            .select_related('usuario_encargado', 'usuario_encargado__perfil')
            .prefetch_related('sensores_externos', 'cultivos')
        )
        supervisores = User.objects.filter(groups__name='SUPERVISOR')
        tecnicos = User.objects.filter(groups__name='TECNICO')
        administradores = User.objects.filter(is_superuser=True)
        parametros_sistema = ParametroSistema.objects.all()
        reportes_por_asignar = InformeFalla.objects.filter(
            estado='POR_ASIGNAR'
        ).select_related(
            'dispositivo', 'dispositivo__usuario_encargado', 'operador_responsable'
        ).order_by('-fecha_creacion')

        # KPIs Generales del Dashboard
        total_dispositivos = len(dispositivos)
        dispositivos_online = sum(1 for d in dispositivos if d.esta_en_linea)
        dispositivos_offline = total_dispositivos - dispositivos_online

        cultivos_activos_qs = Cultivo.objects.filter(activo=True)
        total_cultivos_activos = cultivos_activos_qs.count()
        cultivos_por_tipo = list(
            cultivos_activos_qs.values('tipo_planta')
            .annotate(total=Count('id'))
            .order_by('-total')
        )

        # Mapa RM por Comunas: estado de la red de agua por dispositivo
        alertas_agua_map = dict(
            AlertaGenerada.objects.filter(variable='AGUA', resuelta=False)
            .values_list('medicion__dispositivo_id')
            .annotate(total=Count('id'))
        )
        mapa_rm_dispositivos = []
        for d in dispositivos:
            alertas_agua = alertas_agua_map.get(d.id, 0)
            ultima = Medicion.objects.filter(dispositivo=d).order_by('-timestamp').first()
            ultimo_agua = ultima.nivel_agua if ultima else None

            if alertas_agua >= 2 or (ultimo_agua is not None and ultimo_agua < 30):
                estado_agua = 'rojo'
            elif alertas_agua == 1 or (ultimo_agua is not None and ultimo_agua < 50):
                estado_agua = 'amarillo'
            else:
                estado_agua = 'verde'

            perfil = getattr(d.usuario_encargado, 'perfil', None)
            mapa_rm_dispositivos.append({
                'id': d.id,
                'nombre': d.nombre_instalacion,
                'direccion': (perfil.direccion or '') if perfil else '',
                'lat': d.latitud,
                'lng': d.longitud,
                'alertas_agua': alertas_agua,
                'ultimo_agua': round(ultimo_agua, 1) if ultimo_agua is not None else None,
                'estado': estado_agua,
            })

        # Comparador Histórico de Cultivos (Fecha A vs. Fecha B, sin fechas futuras)
        todos_cultivos = list(
            Cultivo.objects.select_related('dispositivo')
            .prefetch_related('reglas')
            .order_by('-activo', '-fecha_inicio')
        )
        hoy = timezone.localdate()
        hoy_str = hoy.strftime('%Y-%m-%d')
        fecha_a_str = request.GET.get('fecha_a') or (hoy - timedelta(days=7)).strftime('%Y-%m-%d')
        fecha_b_str = request.GET.get('fecha_b') or hoy_str
        variable_comp = request.GET.get('variable_comp', 'temperatura')
        if variable_comp not in ('temperatura', 'ph', 'nivel_agua', 'nutriente_a', 'nutriente_b'):
            variable_comp = 'temperatura'

        try:
            fecha_a_obj = datetime.strptime(fecha_a_str, '%Y-%m-%d').date()
        except ValueError:
            fecha_a_obj = hoy - timedelta(days=7)

        try:
            fecha_b_obj = datetime.strptime(fecha_b_str, '%Y-%m-%d').date()
        except ValueError:
            fecha_b_obj = hoy

        fecha_futura_ajustada = False
        if fecha_a_obj > hoy:
            fecha_a_obj = hoy
            fecha_futura_ajustada = True
        if fecha_b_obj > hoy:
            fecha_b_obj = hoy
            fecha_futura_ajustada = True

        if fecha_futura_ajustada:
            messages.warning(request, 'No se permiten fechas futuras; se ajustaron a la fecha actual.')

        fecha_a_str = fecha_a_obj.strftime('%Y-%m-%d')
        fecha_b_str = fecha_b_obj.strftime('%Y-%m-%d')

        cultivo_sel = None
        cultivo_id_param = request.GET.get('cultivo_id')
        if cultivo_id_param:
            cultivo_sel = next((c for c in todos_cultivos if str(c.id) == str(cultivo_id_param)), None)
        if cultivo_sel is None and todos_cultivos:
            cultivo_sel = todos_cultivos[0]

        resumen_a = _resumen_dia_cultivo(cultivo_sel, fecha_a_obj) if cultivo_sel else None
        resumen_b = _resumen_dia_cultivo(cultivo_sel, fecha_b_obj) if cultivo_sel else None

        def _delta(va, vb):
            if va is None or vb is None:
                return None
            return round(vb - va, 2)

        deltas = {}
        if resumen_a and resumen_b:
            for k in ('temperatura', 'ph', 'nivel_agua', 'nutriente_a', 'nutriente_b', 'estabilidad', 'alertas'):
                deltas[k] = _delta(resumen_a[k], resumen_b[k])

        comparador_data = {
            'variable': variable_comp,
            'labels_horas': [f'{h:02d}:00' for h in range(24)],
            'fecha_a': resumen_a['fecha_display'] if resumen_a else fecha_a_str,
            'fecha_b': resumen_b['fecha_display'] if resumen_b else fecha_b_str,
            'serie_a': resumen_a['series_horarias'][variable_comp] if resumen_a else [],
            'serie_b': resumen_b['series_horarias'][variable_comp] if resumen_b else [],
        }

        cultivos_cosecha = sorted(
            cultivos_activos_qs.select_related('dispositivo'),
            key=lambda c: c.dias_para_cosecha
        )

        alertas_activas = AlertaGenerada.objects.filter(resuelta=False).count()
        alertas_resueltas = AlertaGenerada.objects.filter(resuelta=True).count()
        tickets_pendientes = InformeFalla.objects.filter(estado='PENDIENTE').count()
        tickets_resueltos = InformeFalla.objects.filter(estado='RESUELTO').count()

        graficos_admin = {
            'cultivos_labels': [c['tipo_planta'] for c in cultivos_por_tipo],
            'cultivos_data': [c['total'] for c in cultivos_por_tipo],
            'tickets_data': [reportes_por_asignar.count(), tickets_pendientes, tickets_resueltos],
            'alertas_data': [alertas_activas, alertas_resueltas],
        }

        contexto = {
            'rol': 'Administrador',
            'app_version': getattr(settings, 'APP_VERSION', 'v2.0.0 — AquaBrain II'),
            'dispositivos': dispositivos,
            'clientes': clientes,
            'supervisores': supervisores,
            'tecnicos': tecnicos,
            'administradores': administradores,
            'parametros_sistema': parametros_sistema,
            'puertos_jack': SensorExterno.PUERTOS_JACK,
            'tipos_sensor_jack': SensorExterno.TIPOS_SENSOR,
            'reportes_por_asignar': reportes_por_asignar,
            'plantas_disponibles': list(PLANTACIONES_PRESETS.keys()),
            'kpi_total_dispositivos': total_dispositivos,
            'kpi_online': dispositivos_online,
            'kpi_offline': dispositivos_offline,
            'kpi_cultivos_activos': total_cultivos_activos,
            'kpi_alertas_activas': alertas_activas,
            'kpi_alertas_resueltas': alertas_resueltas,
            'graficos_admin_json': json.dumps(graficos_admin),
            'mapa_rm_dispositivos': mapa_rm_dispositivos,
            'todos_cultivos': todos_cultivos,
            'cultivo_sel': cultivo_sel,
            'fecha_a_str': fecha_a_str,
            'fecha_b_str': fecha_b_str,
            'hoy_str': hoy_str,
            'variable_comp': variable_comp,
            'resumen_a': resumen_a,
            'resumen_b': resumen_b,
            'deltas': deltas,
            'comparador_data': comparador_data,
            'cultivos_cosecha': cultivos_cosecha,
            'config_seguridad': ConfiguracionSeguridad.obtener(),
            'carto_api_key': getattr(settings, 'CARTO_API_KEY', ''),
        }
        return render(request, 'api/dashboard_admin.html', contexto)

    elif es_supervisor(usuario_actual):
        return render_dashboard_supervisor(request)

    elif es_tecnico(usuario_actual):
        return render_dashboard_tecnico(request)

    return redirect('login_web')


@login_required(login_url='login_web')
def detalle_dispositivo_web(request, dispositivo_id):
    """Página dedicada con las 5 gráficas en tiempo real separadas por plantación."""
    if not (es_administrador(request.user) or es_supervisor(request.user) or es_tecnico(request.user)):
        return redirect('dashboard_admin')

    dispositivo = get_object_or_404(
        Dispositivo.objects.select_related('usuario_encargado', 'usuario_encargado__perfil')
        .prefetch_related('cultivos__reglas', 'sensores_externos'),
        id=dispositivo_id
    )
    es_admin = es_administrador(request.user)
    supervisores = User.objects.filter(groups__name='SUPERVISOR') if es_admin else []
    tecnicos = User.objects.filter(groups__name='TECNICO') if es_admin else []

    cultivos_activos = dispositivo.cultivos.filter(activo=True)
    cultivos_data = []
    for c in cultivos_activos:
        reglas = {
            r.variable: {'min': r.rango_minimo, 'max': r.rango_maximo}
            for r in c.reglas.all()
        }
        cultivos_data.append({
            'id': c.id,
            'tipo_planta': c.tipo_planta,
            'semanas_ciclo': c.semanas_ciclo,
            'reglas': reglas,
        })

    rol_texto = 'Administrador' if es_admin else ('Supervisor' if es_supervisor(request.user) else 'Técnico')

    return render(request, 'api/detalle_dispositivo.html', {
        'rol': rol_texto,
        'app_version': getattr(settings, 'APP_VERSION', 'v2.0.0 — AquaBrain II'),
        'es_admin': es_admin,
        'disp': dispositivo,
        'cultivos_activos': cultivos_activos,
        'supervisores': supervisores,
        'tecnicos': tecnicos,
        'plantas_disponibles': list(PLANTACIONES_PRESETS.keys()),
        'cultivos_json': json.dumps(cultivos_data),
    })


@login_required(login_url='login_web')
def datos_dispositivo_realtime(request, dispositivo_id):
    """Endpoint JSON que consulta el JS cada 10 segundos."""
    if not (es_administrador(request.user) or es_supervisor(request.user) or es_tecnico(request.user)):
        return JsonResponse({'error': 'No autorizado'}, status=403)

    dispositivo = get_object_or_404(Dispositivo, id=dispositivo_id)
    mediciones = list(Medicion.objects.filter(dispositivo=dispositivo).order_by('-timestamp')[:15])
    mediciones.reverse()

    return JsonResponse({
        'estado_conexion': dispositivo.estado_conexion,
        'esta_en_linea': dispositivo.esta_en_linea,
        'etiquetas': [m.timestamp.strftime('%H:%M:%S') for m in mediciones],
        'temperatura': [m.temperatura if m.temperatura is not None else 0 for m in mediciones],
        'humedad_ambiente': [m.humedad_ambiente if m.humedad_ambiente is not None else 0 for m in mediciones],
        'agua': [m.nivel_agua if m.nivel_agua is not None else 0 for m in mediciones],
        'ph': [m.ph if m.ph is not None else 0 for m in mediciones],
        'nutriente_a': [m.nutriente_a if m.nutriente_a is not None else 0 for m in mediciones],
        'nutriente_b': [m.nutriente_b if m.nutriente_b is not None else 0 for m in mediciones],
    })


@login_required(login_url='login_web')
@require_POST
def asignar_reporte_cliente(request):
    """El Admin detalla el reporte del cliente y lo deriva a Técnico (falla técnica) o Supervisor (producción)."""
    if not es_administrador(request.user):
        return redirect('dashboard_admin')

    informe_id = request.POST.get('informe_id')
    tipo_incidencia = request.POST.get('tipo_incidencia', 'TECNICA')
    supervisor_id = request.POST.get('supervisor_id')
    tecnico_id = request.POST.get('tecnico_id')
    descripcion_admin = request.POST.get('descripcion', '').strip()

    try:
        informe = InformeFalla.objects.get(id=informe_id, estado='POR_ASIGNAR')
        informe.administrador_creador = request.user
        informe.tipo_incidencia = tipo_incidencia if tipo_incidencia in ('TECNICA', 'PRODUCCION') else 'TECNICA'

        if tecnico_id:
            tecnico = User.objects.get(id=tecnico_id, groups__name='TECNICO')
            informe.tecnico_asignado = tecnico
            destino = f'técnico @{tecnico.username}'
        elif supervisor_id:
            supervisor = User.objects.get(id=supervisor_id, groups__name='SUPERVISOR')
            informe.supervisor_asignado = supervisor
            destino = f'supervisor @{supervisor.username}'
        else:
            messages.error(request, 'Debes seleccionar un Técnico o un Supervisor.')
            return redirect('dashboard_admin')

        informe.descripcion = f"[Reporte Cliente: {informe.reporte_cliente}] — Detalle Admin: {descripcion_admin}"
        informe.estado = 'PENDIENTE'
        informe.save()

        registrar_auditoria(
            accion='UPDATE',
            modelo='InformeFalla',
            objeto_id=informe.id,
            detalle=f'Reporte ({informe.tipo_incidencia}) derivado a {destino}',
            request=request,
        )
        messages.success(request, f"Reporte derivado a {destino} correctamente.")
    except (InformeFalla.DoesNotExist, User.DoesNotExist):
        messages.error(request, "Error al asignar el reporte.")

    return redirect('dashboard_admin')


@login_required(login_url='login_web')
@require_POST
def crear_informe_falla(request):
    if not es_administrador(request.user):
        messages.error(request, 'No tienes permisos para realizar esta acción.')
        return redirect('dashboard_admin')

    dispositivo_id = request.POST.get('dispositivo_id')
    tipo_incidencia = request.POST.get('tipo_incidencia', 'TECNICA')
    supervisor_id = request.POST.get('supervisor_id')
    tecnico_id = request.POST.get('tecnico_id')
    descripcion = request.POST.get('descripcion', '').strip()

    try:
        dispositivo = Dispositivo.objects.get(id=dispositivo_id)
        supervisor = User.objects.get(id=supervisor_id, groups__name='SUPERVISOR') if supervisor_id else None
        tecnico = User.objects.get(id=tecnico_id, groups__name='TECNICO') if tecnico_id else None

        if not supervisor and not tecnico:
            messages.error(request, 'Debes asignar el informe a un Técnico o a un Supervisor.')
            return redirect(request.META.get('HTTP_REFERER', 'dashboard_admin'))

        informe = InformeFalla.objects.create(
            dispositivo=dispositivo,
            tipo_incidencia=tipo_incidencia if tipo_incidencia in ('TECNICA', 'PRODUCCION') else 'TECNICA',
            operador_responsable=request.user,
            administrador_creador=request.user,
            supervisor_asignado=supervisor,
            tecnico_asignado=tecnico,
            descripcion=descripcion,
            estado='PENDIENTE',
        )
        destino = tecnico or supervisor
        registrar_auditoria(
            accion='CREATE',
            modelo='InformeFalla',
            objeto_id=informe.id,
            detalle=f'Incidencia {informe.tipo_incidencia} creada para {dispositivo.nombre_instalacion} asignada a @{destino.username}',
            request=request,
        )
        messages.success(request, f'Informe enviado a {destino.first_name or destino.username} exitosamente.')
    except (Dispositivo.DoesNotExist, User.DoesNotExist):
        messages.error(request, 'Error al crear el informe. Datos inválidos.')

    return redirect(request.META.get('HTTP_REFERER', 'dashboard_admin'))


@login_required(login_url='login_web')
@require_POST
def crear_cliente_web(request):
    if not es_administrador(request.user):
        return redirect('dashboard_admin')

    username = request.POST.get('username')
    nombre = request.POST.get('nombre')
    apellido = request.POST.get('apellido')
    email = request.POST.get('email')
    password = request.POST.get('password')
    mac_address = request.POST.get('mac_address')
    nombre_instalacion = request.POST.get('nombre_instalacion')

    if User.objects.filter(username=username).exists():
        messages.error(request, "Ese usuario ya está registrado.")
        return redirect('dashboard_admin')

    if Dispositivo.objects.filter(mac_address=mac_address).exists():
        messages.error(request, "Esa MAC Address ya está en uso.")
        return redirect('dashboard_admin')

    nuevo_user = User.objects.create_user(
        username=username, email=email, password=password,
        first_name=nombre, last_name=apellido
    )
    grupo_cliente, _ = Group.objects.get_or_create(name='CLIENTE')
    nuevo_user.groups.add(grupo_cliente)

    nuevo_disp = Dispositivo.objects.create(
        mac_address=mac_address,
        usuario_encargado=nuevo_user,
        nombre_instalacion=nombre_instalacion
    )
    cultivo_inicial = Cultivo.objects.create(dispositivo=nuevo_disp, tipo_planta='Lechuga', semanas_ciclo=5)
    aplicar_preset_a_cultivo(cultivo_inicial)

    registrar_auditoria(
        accion='CREATE',
        modelo='User/Dispositivo',
        objeto_id=nuevo_disp.id,
        detalle=f'Cliente @{nuevo_user.username} y torre {nuevo_disp.mac_address} creados',
        request=request,
    )

    messages.success(request, f"¡Cliente {nombre} y su dispositivo {mac_address} creados con éxito!")
    return redirect('dashboard_admin')


@login_required(login_url='login_web')
@require_POST
def crear_empleado_web(request):
    if not es_administrador(request.user):
        return redirect('dashboard_admin')

    username = request.POST.get('username')
    nombre = request.POST.get('nombre')
    apellido = request.POST.get('apellido')
    email = request.POST.get('email')
    password = request.POST.get('password')
    rol = request.POST.get('rol')

    if User.objects.filter(username=username).exists():
        messages.error(request, "Ese usuario ya existe.")
        return redirect('dashboard_admin')

    nuevo_user = User.objects.create_user(
        username=username, email=email, password=password,
        first_name=nombre, last_name=apellido
    )

    if rol == 'ADMIN':
        nuevo_user.is_superuser = True
        nuevo_user.is_staff = True
        nuevo_user.save()
    elif rol == 'SUPERVISOR':
        grupo, _ = Group.objects.get_or_create(name='SUPERVISOR')
        nuevo_user.groups.add(grupo)
    elif rol == 'TECNICO':
        grupo, _ = Group.objects.get_or_create(name='TECNICO')
        nuevo_user.groups.add(grupo)

    registrar_auditoria(
        accion='CREATE',
        modelo='User',
        objeto_id=nuevo_user.id,
        detalle=f'Empleado @{nuevo_user.username} creado con rol {rol}',
        request=request,
    )

    messages.success(request, f"¡Empleado {nombre} registrado como {rol} exitosamente!")
    return redirect('dashboard_admin')


@login_required(login_url='login_web')
@require_POST
def editar_usuario_web(request):
    if not es_administrador(request.user):
        return redirect('dashboard_admin')

    user_id = request.POST.get('usuario_id')
    user = get_object_or_404(User, id=user_id)
    user.first_name = request.POST.get('nombre')
    user.last_name = request.POST.get('apellido')
    user.email = request.POST.get('email')
    user.save()

    registrar_auditoria(
        accion='UPDATE',
        modelo='User',
        objeto_id=user.id,
        detalle=f'Datos actualizados para @{user.username}',
        request=request,
    )

    messages.success(request, f"Datos de @{user.username} actualizados.")
    return redirect('dashboard_admin')


@login_required(login_url='login_web')
@require_POST
def eliminar_usuario_web(request):
    if not es_administrador(request.user):
        return redirect('dashboard_admin')

    user_id = request.POST.get('usuario_id')
    user = get_object_or_404(User, id=user_id)
    nombre = user.username
    uid = user.id
    user.delete()

    registrar_auditoria(
        accion='DELETE',
        modelo='User',
        objeto_id=uid,
        detalle=f'Usuario @{nombre} eliminado del sistema',
        request=request,
    )

    messages.success(request, f"El usuario @{nombre} fue eliminado del sistema.")
    return redirect('dashboard_admin')


@login_required(login_url='login_web')
@require_POST
def cambiar_estado_dispositivo(request):
    if not es_administrador(request.user):
        return redirect('dashboard_admin')

    dispositivo_id = request.POST.get('dispositivo_id')
    try:
        dispositivo = Dispositivo.objects.get(id=dispositivo_id)
        dispositivo.estado_conexion = not dispositivo.estado_conexion
        dispositivo.save(update_fields=['estado_conexion'])
        estado_texto = "En línea" if dispositivo.estado_conexion else "Desconectado"

        registrar_auditoria(
            accion='UPDATE',
            modelo='Dispositivo',
            objeto_id=dispositivo.id,
            detalle=f'Estado manual cambiado a {estado_texto} ({dispositivo.mac_address})',
            request=request,
        )
        messages.success(request, f'Dispositivo {dispositivo.mac_address} cambiado a: {estado_texto}')
    except Dispositivo.DoesNotExist:
        messages.error(request, 'Error al cambiar el estado: Dispositivo no encontrado.')

    return redirect(request.META.get('HTTP_REFERER', 'dashboard_admin'))


@login_required(login_url='login_web')
@require_POST
def configurar_torre_web(request):
    if not es_administrador(request.user):
        return redirect('dashboard_admin')

    dispositivo_id = request.POST.get('dispositivo_id')
    latitud = request.POST.get('latitud')
    longitud = request.POST.get('longitud')
    tipo_planta = request.POST.get('tipo_planta')
    semanas_ciclo = request.POST.get('semanas_ciclo')

    dispositivo = get_object_or_404(Dispositivo, id=dispositivo_id)
    dispositivo.latitud = float(latitud) if latitud else None
    dispositivo.longitud = float(longitud) if longitud else None
    dispositivo.save(update_fields=['latitud', 'longitud'])

    cultivo = dispositivo.cultivos.filter(activo=True).first()
    if cultivo and tipo_planta:
        cultivo.tipo_planta = tipo_planta
        if semanas_ciclo:
            cultivo.semanas_ciclo = int(semanas_ciclo)
        cultivo.save()

    registrar_auditoria(
        accion='CONFIG',
        modelo='Dispositivo',
        objeto_id=dispositivo.id,
        detalle=f'Configuración actualizada para {dispositivo.nombre_instalacion} (lat={dispositivo.latitud}, lng={dispositivo.longitud})',
        request=request,
    )

    messages.success(request, f"Configuración de {dispositivo.nombre_instalacion} actualizada exitosamente.")
    return redirect('dashboard_admin')


@login_required(login_url='login_web')
@require_POST
def eliminar_dispositivo_web(request):
    if not es_administrador(request.user):
        return redirect('dashboard_admin')

    dispositivo_id = request.POST.get('dispositivo_id')
    try:
        dispositivo = Dispositivo.objects.get(id=dispositivo_id)
        mac = dispositivo.mac_address
        did = dispositivo.id
        dispositivo.delete()

        registrar_auditoria(
            accion='DELETE',
            modelo='Dispositivo',
            objeto_id=did,
            detalle=f'Torre con MAC {mac} eliminada',
            request=request,
        )
        messages.success(request, f"La torre con MAC {mac} y todo su historial fueron eliminados correctamente.")
    except Dispositivo.DoesNotExist:
        messages.error(request, "Error: El dispositivo no existe.")

    return redirect('dashboard_admin')


@login_required(login_url='login_web')
@require_POST
def agregar_cultivo_web(request):
    if not es_administrador(request.user):
        return redirect('dashboard_admin')

    dispositivo_id = request.POST.get('dispositivo_id')
    tipo_planta = (request.POST.get('tipo_planta') or '').strip()
    especie_base = obtener_especie_base(tipo_planta)

    if especie_base not in PLANTACIONES_PRESETS:
        messages.error(request, "Tipo de plantación no válido.")
        return redirect(request.META.get('HTTP_REFERER', 'dashboard_admin'))

    dispositivo = get_object_or_404(Dispositivo, id=dispositivo_id)

    if dispositivo.cultivos.filter(tipo_planta=tipo_planta, activo=True).exists():
        messages.warning(request, f"{dispositivo.nombre_instalacion} ya tiene {tipo_planta} asignada.")
        return redirect(request.META.get('HTTP_REFERER', 'dashboard_admin'))

    cultivo = Cultivo.objects.create(dispositivo=dispositivo, tipo_planta=tipo_planta)
    aplicar_preset_a_cultivo(cultivo)

    registrar_auditoria(
        accion='CREATE',
        modelo='Cultivo',
        objeto_id=cultivo.id,
        detalle=f'Plantación {tipo_planta} asignada a {dispositivo.nombre_instalacion}',
        request=request,
    )

    messages.success(request, f"Plantación de {tipo_planta} asignada a {dispositivo.nombre_instalacion} con sus umbrales automáticos.")
    return redirect(request.META.get('HTTP_REFERER', 'dashboard_admin'))


@login_required(login_url='login_web')
@require_POST
def eliminar_cultivo_web(request):
    """Cierre lógico del cultivo para preservar la trazabilidad histórica."""
    if not es_administrador(request.user):
        return redirect('dashboard_admin')

    cultivo_id = request.POST.get('cultivo_id')
    cultivo = get_object_or_404(Cultivo, id=cultivo_id)
    nombre = cultivo.tipo_planta
    torre = cultivo.dispositivo.nombre_instalacion

    cultivo.activo = False
    cultivo.fecha_fin = timezone.localdate()
    cultivo.save(update_fields=['activo', 'fecha_fin'])

    registrar_auditoria(
        accion='DELETE',
        modelo='Cultivo',
        objeto_id=cultivo.id,
        detalle=f'Cierre lógico de plantación {nombre} en {torre} (fecha_fin={cultivo.fecha_fin})',
        request=request,
    )

    messages.success(request, f"Plantación de {nombre} cerrada correctamente (historial conservado).")
    return redirect(request.META.get('HTTP_REFERER', 'dashboard_admin'))


@login_required(login_url='login_web')
def informe_gestion_web(request):
    """Genera el Informe de Gestión ejecutivo del sistema."""
    if not es_administrador(request.user):
        return redirect('dashboard_admin')

    total_clientes = User.objects.filter(groups__name='CLIENTE').count()
    total_dispositivos = Dispositivo.objects.count()
    dispositivos_online = Dispositivo.objects.filter(estado_conexion=True).count()
    dispositivos_offline = total_dispositivos - dispositivos_online

    cultivos_por_tipo = (
        Cultivo.objects.filter(activo=True)
        .values('tipo_planta')
        .annotate(total=Count('id'))
        .order_by('-total')
    )
    total_cultivos = Cultivo.objects.filter(activo=True).count()

    total_mediciones = Medicion.objects.count()
    promedios = Medicion.objects.aggregate(
        temp=Avg('temperatura'),
        hum=Avg('humedad_ambiente'),
        agua=Avg('nivel_agua'),
        ph=Avg('ph'),
        nut_a=Avg('nutriente_a'),
        nut_b=Avg('nutriente_b'),
    )
    total_alertas = AlertaGenerada.objects.count()

    total_fallas = InformeFalla.objects.count()
    fallas_por_asignar = InformeFalla.objects.filter(estado='POR_ASIGNAR').count()
    fallas_pendientes = InformeFalla.objects.filter(estado='PENDIENTE').count()
    fallas_resueltas = InformeFalla.objects.filter(estado='RESUELTO').count()
    tasa_resolucion = round((fallas_resueltas / total_fallas) * 100, 1) if total_fallas > 0 else 100.0

    ultimas_incidencias = InformeFalla.objects.select_related(
        'dispositivo',
        'operador_responsable',
        'tecnico_asignado',
        'supervisor_asignado',
        'administrador_creador',
    ).order_by('-fecha_creacion')[:20]

    dispositivos_detalle = (
        Dispositivo.objects.select_related('usuario_encargado')
        .prefetch_related('cultivos', 'sensores_externos')
        .annotate(num_mediciones=Count('mediciones', distinct=True))
    )

    contexto = {
        'app_version': getattr(settings, 'APP_VERSION', 'v2.0.0 — AquaBrain II'),
        'fecha_generacion': timezone.now(),
        'generado_por': request.user,
        'total_clientes': total_clientes,
        'total_dispositivos': total_dispositivos,
        'dispositivos_online': dispositivos_online,
        'dispositivos_offline': dispositivos_offline,
        'total_cultivos': total_cultivos,
        'cultivos_por_tipo': cultivos_por_tipo,
        'total_mediciones': total_mediciones,
        'promedios': promedios,
        'total_alertas': total_alertas,
        'total_fallas': total_fallas,
        'fallas_por_asignar': fallas_por_asignar,
        'fallas_pendientes': fallas_pendientes,
        'fallas_resueltas': fallas_resueltas,
        'tasa_resolucion': tasa_resolucion,
        'dispositivos_detalle': dispositivos_detalle,
        'ultimas_incidencias': ultimas_incidencias,
    }
    return render(request, 'api/informe_gestion.html', contexto)


@login_required(login_url='login_web')
def informe_dispositivo_web(request, dispositivo_id):
    """Genera un Informe de Gestión individual para una torre y su cliente."""
    if not (es_administrador(request.user) or es_supervisor(request.user) or es_tecnico(request.user)):
        return redirect('dashboard_admin')

    dispositivo = get_object_or_404(
        Dispositivo.objects.select_related('usuario_encargado')
        .prefetch_related('cultivos__reglas', 'sensores_externos'),
        id=dispositivo_id
    )

    mediciones_qs = Medicion.objects.filter(dispositivo=dispositivo)
    total_mediciones = mediciones_qs.count()
    promedios = mediciones_qs.aggregate(
        temp=Avg('temperatura'),
        hum=Avg('humedad_ambiente'),
        agua=Avg('nivel_agua'),
        ph=Avg('ph'),
        nut_a=Avg('nutriente_a'),
        nut_b=Avg('nutriente_b'),
    )
    ultima_medicion = mediciones_qs.order_by('-timestamp').first()

    alertas = AlertaGenerada.objects.filter(
        medicion__dispositivo=dispositivo
    ).select_related('medicion', 'resuelta_por').order_by('-id')[:10]
    total_alertas = AlertaGenerada.objects.filter(medicion__dispositivo=dispositivo).count()

    fallas = InformeFalla.objects.filter(dispositivo=dispositivo).select_related(
        'operador_responsable',
        'tecnico_asignado',
        'supervisor_asignado',
        'administrador_creador',
    ).order_by('-fecha_creacion')
    total_fallas = fallas.count()
    fallas_resueltas = fallas.filter(estado='RESUELTO').count()

    contexto = {
        'app_version': getattr(settings, 'APP_VERSION', 'v2.0.0 — AquaBrain II'),
        'fecha_generacion': timezone.now(),
        'generado_por': request.user,
        'disp': dispositivo,
        'cliente': dispositivo.usuario_encargado,
        'cultivos': dispositivo.cultivos.filter(activo=True),
        'sensores_externos': dispositivo.sensores_externos.all(),
        'total_mediciones': total_mediciones,
        'promedios': promedios,
        'ultima_medicion': ultima_medicion,
        'alertas': alertas,
        'total_alertas': total_alertas,
        'fallas': fallas,
        'total_fallas': total_fallas,
        'fallas_resueltas': fallas_resueltas,
    }
    return render(request, 'api/informe_dispositivo.html', contexto)


@login_required(login_url='login_web')
def actualizar_seguridad_web(request):
    if not es_administrador(request.user):
        messages.error(request, 'No tienes permisos para modificar la seguridad.')
        return redirect('dashboard_admin')

    if request.method == 'POST':
        try:
            max_intentos = int(request.POST.get('max_intentos_fallidos', 5))
            minutos = int(request.POST.get('minutos_bloqueo', 15))
            if max_intentos < 1 or minutos < 1:
                raise ValueError
            config = ConfiguracionSeguridad.obtener()
            config.max_intentos_fallidos = max_intentos
            config.minutos_bloqueo = minutos
            config.captcha_habilitado = request.POST.get('captcha_habilitado') == 'on'
            config.save()
            registrar_auditoria(
                accion='CONFIG',
                modelo='ConfiguracionSeguridad',
                objeto_id=config.id,
                detalle=f'Política de seguridad actualizada: {max_intentos} intentos / {minutos} min / CAPTCHA={config.captcha_habilitado}',
                request=request,
            )
            messages.success(
                request,
                f'Seguridad actualizada: máx. {max_intentos} intentos fallidos y {minutos} min de bloqueo (Web y App).',
            )
        except (ValueError, TypeError):
            messages.error(request, 'Ingresa valores numéricos válidos mayores o iguales a 1.')

    return redirect('dashboard_admin')


@login_required(login_url='login_web')
@require_POST
def gestionar_sensor_jack_web(request):
    """Permite a Administrador y Supervisor agregar o quitar hasta 6 sensores externos (Jack 1-6)."""
    if not (es_administrador(request.user) or es_supervisor(request.user)):
        messages.error(request, 'No tienes permisos para configurar sensores externos.')
        return redirect('dashboard_admin')

    accion = request.POST.get('accion', 'guardar')
    dispositivo_id = request.POST.get('dispositivo_id')
    dispositivo = get_object_or_404(Dispositivo, id=dispositivo_id)

    if accion == 'eliminar':
        sensor_id = request.POST.get('sensor_id')
        sensor = get_object_or_404(SensorExterno, id=sensor_id, dispositivo=dispositivo)
        puerto = sensor.puerto_jack
        sensor.delete()
        registrar_auditoria(
            accion='CONFIG',
            modelo='SensorExterno',
            objeto_id=dispositivo.id,
            detalle=f'Sensor eliminado del Jack {puerto} en {dispositivo.nombre_instalacion}',
            request=request,
        )
        messages.success(request, f'Sensor del puerto Jack {puerto} desconectado correctamente.')
    else:
        try:
            puerto = int(request.POST.get('puerto_jack', 0))
            if not (1 <= puerto <= 6):
                raise ValueError
        except ValueError:
            messages.error(request, 'El puerto Jack debe estar entre 1 y 6.')
            return redirect(request.META.get('HTTP_REFERER', 'dashboard_admin'))

        tipo_sensor = request.POST.get('tipo_sensor', 'PH')
        nombre_pers = request.POST.get('nombre_personalizado', '').strip()
        unidad = request.POST.get('unidad', '').strip()

        sensor, _ = SensorExterno.objects.update_or_create(
            dispositivo=dispositivo,
            puerto_jack=puerto,
            defaults={
                'tipo_sensor': tipo_sensor,
                'nombre_personalizado': nombre_pers,
                'unidad': unidad,
                'activo': True,
                'configurado_por': request.user,
            },
        )
        registrar_auditoria(
            accion='CONFIG',
            modelo='SensorExterno',
            objeto_id=sensor.id,
            detalle=f'Jack {puerto} configurado como {tipo_sensor} en {dispositivo.nombre_instalacion}',
            request=request,
        )
        messages.success(request, f'Puerto Jack {puerto} actualizado en {dispositivo.nombre_instalacion}.')

    return redirect(request.META.get('HTTP_REFERER', 'dashboard_admin'))


@login_required(login_url='login_web')
@require_POST
def guardar_parametro_sistema_web(request):
    """Permite al Admin parametrizar funciones, mensajes y alertas sin valores fijos en código."""
    if not es_administrador(request.user):
        messages.error(request, 'Solo el Administrador puede modificar parámetros del sistema.')
        return redirect('dashboard_admin')

    clave = request.POST.get('clave', '').strip().upper().replace(' ', '_')
    categoria = request.POST.get('categoria', 'FUNCION')
    valor = request.POST.get('valor', '').strip()
    descripcion = request.POST.get('descripcion', '').strip()
    activo = request.POST.get('activo') == 'on'

    if not clave or not valor:
        messages.error(request, 'Clave y valor son obligatorios.')
        return redirect('dashboard_admin')

    param, _ = ParametroSistema.objects.update_or_create(
        clave=clave,
        defaults={
            'categoria': categoria if categoria in ('FUNCION', 'MENSAJE', 'ALERTA') else 'FUNCION',
            'valor': valor,
            'descripcion': descripcion,
            'activo': activo,
            'actualizado_por': request.user,
        },
    )
    registrar_auditoria(
        accion='CONFIG',
        modelo='ParametroSistema',
        objeto_id=param.id,
        detalle=f'Parámetro {clave} actualizado (activo={activo})',
        request=request,
    )
    messages.success(request, f'Parámetro "{clave}" guardado correctamente.')
    return redirect('dashboard_admin')