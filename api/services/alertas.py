from django.utils import timezone
from ..models import AlertaGenerada, ParametroSistema

VARIABLES_MONITOREO = {
    'TEMP': ('temperatura', 'Temperatura', '°C'),
    'HUM_AMB': ('humedad_ambiente', 'Humedad ambiente', '%'),
    'PH': ('ph', 'pH', ''),
    'AGUA': ('nivel_agua', 'Nivel de agua', '%'),
    'NUT_A': ('nutriente_a', 'Nutriente A', ' ml/L'),
    'NUT_B': ('nutriente_b', 'Nutriente B', ' ml/L'),
}


def procesar_medicion_y_alertas(medicion):
    dispositivo = medicion.dispositivo
    dispositivo.ultima_comunicacion = timezone.now()
    dispositivo.estado_conexion = True
    dispositivo.save(update_fields=['ultima_comunicacion', 'estado_conexion'])

    if ParametroSistema.obtener('ALERTAS_ACTIVAS', 'true').lower() != 'true':
        return []

    plantilla = ParametroSistema.obtener(
        'PLANTILLA_ALERTA',
        'ALERTA ({planta}): {nombre} fuera de rango ({valor}{unidad}). Ideal: {minimo}-{maximo}{unidad}.',
    )

    cultivos = dispositivo.cultivos.filter(activo=True).prefetch_related('reglas')
    alertas_a_crear = []
    extras = medicion.lecturas_extra or {}

    for cultivo in cultivos:
        reglas_por_variable = {r.variable: r for r in cultivo.reglas.all()}

        for variable, (campo, nombre, unidad) in VARIABLES_MONITOREO.items():
            valor = getattr(medicion, campo)
            if valor is None and variable in extras:
                valor = extras.get(variable)
            if valor is None:
                continue

            regla = reglas_por_variable.get(variable)
            if regla and (valor < regla.rango_minimo or valor > regla.rango_maximo):
                alertas_a_crear.append(
                    AlertaGenerada(
                        medicion=medicion,
                        cultivo=cultivo,
                        variable=variable,
                        mensaje=plantilla.format(
                            planta=cultivo.tipo_planta,
                            nombre=nombre,
                            valor=valor,
                            unidad=unidad,
                            minimo=regla.rango_minimo,
                            maximo=regla.rango_maximo,
                        )[:255],
                    )
                )

    if alertas_a_crear:
        AlertaGenerada.objects.bulk_create(alertas_a_crear)

    return alertas_a_crear