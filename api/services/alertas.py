from django.utils import timezone
from ..models import AlertaGenerada

VARIABLES_MONITOREO = {
    'TEMP': ('temperatura', 'Temperatura', '°C'),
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

    cultivos = dispositivo.cultivos.filter(activo=True).prefetch_related('reglas')
    alertas_a_crear = []

    for cultivo in cultivos:
        reglas_por_variable = {r.variable: r for r in cultivo.reglas.all()}

        for variable, (campo, nombre, unidad) in VARIABLES_MONITOREO.items():
            valor = getattr(medicion, campo)
            if valor is None:
                continue

            regla = reglas_por_variable.get(variable)
            if regla and (valor < regla.rango_minimo or valor > regla.rango_maximo):
                alertas_a_crear.append(
                    AlertaGenerada(
                        medicion=medicion,
                        cultivo=cultivo,
                        variable=variable,
                        mensaje=(
                            f'ALERTA ({cultivo.tipo_planta}): {nombre} fuera de rango '
                            f'({valor}{unidad}). Ideal: {regla.rango_minimo}-{regla.rango_maximo}{unidad}.'
                        ),
                    )
                )

    if alertas_a_crear:
        AlertaGenerada.objects.bulk_create(alertas_a_crear)

    return alertas_a_crear