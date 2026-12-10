import hashlib
import secrets
from datetime import timedelta

from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.core.cache import cache
from django.db import models
from django.db.models import F, Q
from django.utils import timezone


# =====================================================
# 1. PERFIL DE USUARIO (Dirección y contacto)
# =====================================================
class PerfilUsuario(models.Model):
    usuario = models.OneToOneField(User, on_delete=models.CASCADE, related_name='perfil')
    telefono = models.CharField(max_length=20, blank=True, null=True)
    direccion = models.CharField(max_length=255, blank=True, null=True)

    def __str__(self):
        return f"Perfil de {self.usuario.username}"


# =====================================================
# 2. DISPOSITIVOS (AQUABRAIN II), SENSORES JACK Y CULTIVOS
# =====================================================
class Dispositivo(models.Model):
    MINUTOS_TIMEOUT_CONEXION = 10

    mac_address = models.CharField(max_length=17, unique=True, help_text="MAC del AquaBrain II / ESP32")
    usuario_encargado = models.ForeignKey(User, on_delete=models.CASCADE, related_name='dispositivos')
    nombre_instalacion = models.CharField(max_length=100)
    modelo_hardware = models.CharField(max_length=50, default='AquaBrain II')
    estado_conexion = models.BooleanField(default=False)
    ultima_comunicacion = models.DateTimeField(null=True, blank=True, help_text="Última telemetría recibida")
    fecha_registro = models.DateTimeField(auto_now_add=True)
    latitud = models.FloatField(null=True, blank=True, help_text="Latitud GPS del AquaBrain")
    longitud = models.FloatField(null=True, blank=True, help_text="Longitud GPS del AquaBrain")
    api_key = models.CharField(max_length=64, unique=True, blank=True, null=True)

    def save(self, *args, **kwargs):
        if not self.api_key:
            self.api_key = secrets.token_hex(24)
        super().save(*args, **kwargs)

    class Meta:
        indexes = [
            models.Index(fields=['usuario_encargado', 'estado_conexion'], name='idx_disp_user_estado'),
        ]

    @property
    def esta_en_linea(self):
        if not self.ultima_comunicacion:
            return False
        timeout = int(ParametroSistema.obtener('TIMEOUT_CONEXION_MIN', self.MINUTOS_TIMEOUT_CONEXION))
        limite = timezone.now() - timedelta(minutes=timeout)
        return self.ultima_comunicacion >= limite

    def __str__(self):
        return f"{self.nombre_instalacion} ({self.modelo_hardware}) - {self.mac_address}"


class SensorExterno(models.Model):
    """Hasta 6 sensores externos opcionales conectados por puerto Jack en AquaBrain II."""
    TIPOS_SENSOR = [
        ('PH', 'Sensor de pH'),
        ('NITROGENO', 'Nitrógeno en Agua (NO3)'),
        ('OXIGENO', 'Oxígeno Disuelto (DO)'),
        ('EC', 'Conductividad Eléctrica (EC)'),
        ('NUT_A', 'Nivel Nutriente A'),
        ('NUT_B', 'Nivel Nutriente B'),
        ('TEMP_AGUA', 'Temperatura del Agua'),
        ('OTRO', 'Otro Sensor'),
    ]
    PUERTOS_JACK = [(i, f'Jack {i}') for i in range(1, 7)]

    dispositivo = models.ForeignKey(Dispositivo, on_delete=models.CASCADE, related_name='sensores_externos')
    puerto_jack = models.PositiveSmallIntegerField(choices=PUERTOS_JACK)
    tipo_sensor = models.CharField(max_length=20, choices=TIPOS_SENSOR)
    nombre_personalizado = models.CharField(max_length=80, blank=True, default='')
    unidad = models.CharField(max_length=20, blank=True, default='')
    activo = models.BooleanField(default=True)
    configurado_por = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='sensores_configurados'
    )
    actualizado_en = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['dispositivo', 'puerto_jack'],
                name='uq_sensor_dispositivo_jack',
            ),
            models.CheckConstraint(
                condition=Q(puerto_jack__gte=1) & Q(puerto_jack__lte=6),
                name='chk_puerto_jack_1_a_6',
            ),
        ]
        ordering = ['puerto_jack']

    def __str__(self):
        etiqueta = self.nombre_personalizado or self.get_tipo_sensor_display()
        return f"Jack {self.puerto_jack}: {etiqueta} ({self.dispositivo.nombre_instalacion})"


class Cultivo(models.Model):
    dispositivo = models.ForeignKey(Dispositivo, on_delete=models.CASCADE, related_name='cultivos')
    tipo_planta = models.CharField(max_length=100)
    fecha_inicio = models.DateField(auto_now_add=True)
    fecha_fin = models.DateField(null=True, blank=True, help_text="Fecha de cierre del ciclo (trazabilidad histórica)")
    activo = models.BooleanField(default=True)
    semanas_ciclo = models.IntegerField(default=4, help_text="Semanas totales estimadas para la cosecha")

    class Meta:
        indexes = [
            models.Index(fields=['dispositivo', 'activo'], name='idx_cultivo_disp_activo'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(semanas_ciclo__gt=0),
                name='chk_cultivo_semanas_positivas',
            ),
        ]

    @property
    def fecha_estimada_cosecha(self):
        return self.fecha_inicio + timedelta(weeks=self.semanas_ciclo)

    @property
    def dias_para_cosecha(self):
        return (self.fecha_estimada_cosecha - timezone.localdate()).days

    @property
    def listo_para_cosechar(self):
        return self.dias_para_cosecha <= 0

    @property
    def mensaje_cosecha(self):
        dias = self.dias_para_cosecha
        if dias <= 0:
            plantilla = ParametroSistema.obtener(
                'MSG_COSECHA_LISTA', '¡{planta} lista para cosechar hoy!'
            )
            return plantilla.format(planta=self.tipo_planta, dias=0)
        if dias == 1:
            return f"Mañana estará lista tu cosecha de {self.tipo_planta}."
        return f"En {dias} días más tu cultivo de {self.tipo_planta} estará listo."

    def __str__(self):
        return f"{self.tipo_planta} ({self.dispositivo.nombre_instalacion})"


class ReglaUmbral(models.Model):
    VARIABLE_CHOICES = [
        ('TEMP', 'Temperatura Ambiente'),
        ('HUM_AMB', 'Humedad Ambiente'),
        ('AGUA', 'Nivel de Agua'),
        ('PH', 'Nivel de pH'),
        ('NUT_A', 'Nutriente A'),
        ('NUT_B', 'Nutriente B'),
        ('NITROGENO', 'Nitrógeno en Agua'),
        ('OXIGENO', 'Oxígeno Disuelto'),
        ('EC', 'Conductividad Eléctrica'),
    ]
    cultivo = models.ForeignKey(Cultivo, on_delete=models.CASCADE, related_name='reglas')
    variable = models.CharField(max_length=15, choices=VARIABLE_CHOICES)
    rango_minimo = models.FloatField()
    rango_maximo = models.FloatField()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(rango_minimo__lt=F('rango_maximo')),
                name='chk_regla_min_menor_max',
            ),
            models.UniqueConstraint(
                fields=['cultivo', 'variable'],
                name='uq_regla_cultivo_variable',
            ),
        ]

    def __str__(self):
        return f"Regla {self.variable} para {self.cultivo.tipo_planta}"


# =====================================================
# 3. MEDICIONES (INMUTABLES) Y ALERTAS
# =====================================================
class Medicion(models.Model):
    dispositivo = models.ForeignKey(Dispositivo, on_delete=models.CASCADE, related_name='mediciones')
    # Sensores base AquaBrain II
    temperatura = models.FloatField(null=True, blank=True)
    humedad_ambiente = models.FloatField(null=True, blank=True, help_text="Humedad ambiente (%) - AquaBrain II")
    nivel_agua = models.FloatField(null=True, blank=True)
    latitud = models.FloatField(null=True, blank=True)
    longitud = models.FloatField(null=True, blank=True)
    # Sensores adicionales frecuentes + JSON flexible para los 6 puertos Jack
    ph = models.FloatField(null=True, blank=True)
    nutriente_a = models.FloatField(null=True, blank=True, help_text="Nivel del Componente A (Nutrientes)")
    nutriente_b = models.FloatField(null=True, blank=True, help_text="Nivel del Componente B (Nutrientes)")
    lecturas_extra = models.JSONField(default=dict, blank=True, help_text="Lecturas de sensores externos Jack 1-6")

    timestamp = models.DateTimeField(auto_now_add=True)
    idempotency_key = models.CharField(
        max_length=64, null=True, blank=True, unique=True,
        help_text="Clave opcional para evitar duplicados en reintentos offline"
    )
    hash_integridad = models.CharField(max_length=64, blank=True, default='', editable=False)

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise PermissionDenied("Las mediciones de telemetría son inmutables y no pueden modificarse.")
        cadena = (
            f"{self.dispositivo_id}|{self.temperatura}|{self.humedad_ambiente}|"
            f"{self.nivel_agua}|{self.ph}|{self.nutriente_a}|{self.nutriente_b}|{self.lecturas_extra}"
        )
        self.hash_integridad = hashlib.sha256(cadena.encode('utf-8')).hexdigest()
        super().save(*args, **kwargs)

    class Meta:
        indexes = [
            models.Index(fields=['dispositivo', '-timestamp'], name='idx_medicion_disp_ts'),
        ]
        ordering = ['-timestamp']

    def __str__(self):
        return f"Medición {self.dispositivo.mac_address} a las {self.timestamp.strftime('%H:%M:%S')}"


class AlertaGenerada(models.Model):
    medicion = models.ForeignKey(Medicion, on_delete=models.CASCADE, related_name='alertas')
    cultivo = models.ForeignKey(Cultivo, on_delete=models.SET_NULL, null=True, blank=True, related_name='alertas')
    variable = models.CharField(max_length=15, choices=ReglaUmbral.VARIABLE_CHOICES, null=True, blank=True)
    mensaje = models.CharField(max_length=255)
    resuelta = models.BooleanField(default=False)
    fecha_alerta = models.DateTimeField(auto_now_add=True)
    fecha_resolucion = models.DateTimeField(null=True, blank=True)
    resuelta_por = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='alertas_resueltas'
    )

    class Meta:
        indexes = [
            models.Index(fields=['resuelta', '-fecha_alerta'], name='idx_alerta_resuelta_fecha'),
        ]
        ordering = ['-fecha_alerta']

    def __str__(self):
        return f"ALERTA: {self.mensaje}"


# =====================================================
# 4. CANAL DE INCIDENCIAS (TÉCNICAS Y PRODUCCIÓN)
# =====================================================
class InformeFalla(models.Model):
    TIPOS_INCIDENCIA = [
        ('TECNICA', 'Falla Técnica (Sensores / Bombas / Hardware)'),
        ('PRODUCCION', 'Incidencia de Producción (Cultivo / Nutrientes)'),
    ]
    ESTADOS = [
        ('POR_ASIGNAR', 'Reportado por Cliente (Por Asignar)'),
        ('PENDIENTE', 'Pendiente de Revisión'),
        ('REVISION', 'En Revisión / Terreno'),
        ('RESUELTO', 'Problema Resuelto'),
    ]

    dispositivo = models.ForeignKey(Dispositivo, on_delete=models.CASCADE, related_name='informes_falla')
    tipo_incidencia = models.CharField(max_length=20, choices=TIPOS_INCIDENCIA, default='TECNICA')
    operador_responsable = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='incidencias_reportadas'
    )
    administrador_creador = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='informes_creados'
    )
    supervisor_asignado = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='informes_asignados'
    )
    tecnico_asignado = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='informes_tecnicos'
    )

    reporte_cliente = models.TextField(null=True, blank=True, help_text="Motivo enviado por el cliente/operador")
    descripcion = models.TextField(blank=True, default='', help_text="Detalles técnicos o de producción")
    estado = models.CharField(max_length=20, choices=ESTADOS, default='PENDIENTE')
    levantada_en_terreno = models.BooleanField(default=False, help_text="True si el Técnico la levantó tras visita")

    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    comentario_resolucion = models.TextField(null=True, blank=True, help_text="Feedback técnico de resolución")
    fecha_resolucion = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=['estado', '-fecha_creacion'], name='idx_falla_estado_fecha'),
            models.Index(fields=['tipo_incidencia', 'estado'], name='idx_falla_tipo_estado'),
        ]

    @property
    def responsable_actual(self):
        return self.tecnico_asignado or self.supervisor_asignado or self.administrador_creador

    def __str__(self):
        return f"[{self.tipo_incidencia}] {self.dispositivo.nombre_instalacion} - {self.get_estado_display()}"


# =====================================================
# 5. BITÁCORA DE AUDITORÍA (INMUTABLE)
# =====================================================
class BitacoraAuditoria(models.Model):
    ACCIONES = [
        ('CREATE', 'Creación'),
        ('UPDATE', 'Actualización'),
        ('DELETE', 'Eliminación'),
        ('LOGIN_OK', 'Inicio de sesión exitoso'),
        ('LOGIN_FAIL', 'Intento de sesión fallido'),
        ('CONFIG', 'Cambio de configuración/umbrales'),
        ('ALERTA_RESUELTA', 'Resolución de alerta'),
    ]

    usuario = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='auditorias')
    accion = models.CharField(max_length=25, choices=ACCIONES)
    modelo = models.CharField(max_length=50)
    objeto_id = models.CharField(max_length=50, blank=True, default='')
    detalle = models.TextField(blank=True, default='')
    ip_origen = models.GenericIPAddressField(null=True, blank=True)
    fecha = models.DateTimeField(auto_now_add=True)
    hash_integridad = models.CharField(max_length=64, blank=True, default='', editable=False)

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise PermissionDenied("Los registros de BitacoraAuditoria son inmutables.")
        cadena = f"{self.usuario_id}|{self.accion}|{self.modelo}|{self.objeto_id}|{self.detalle}|{self.ip_origen}"
        self.hash_integridad = hashlib.sha256(cadena.encode('utf-8')).hexdigest()
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionDenied("No está permitido eliminar registros de BitacoraAuditoria.")

    class Meta:
        indexes = [
            models.Index(fields=['accion', '-fecha'], name='idx_auditoria_accion_fecha'),
            models.Index(fields=['modelo', '-fecha'], name='idx_auditoria_modelo_fecha'),
        ]
        ordering = ['-fecha']

    def __str__(self):
        user_str = self.usuario.username if self.usuario else 'Anónimo'
        return f"[{self.accion}] {self.modelo} por {user_str}"


# =====================================================
# 6. PARAMETRIZACIÓN DE SISTEMA Y SEGURIDAD
# =====================================================
class ParametroSistema(models.Model):
    """Permite al Admin parametrizar funciones, mensajes y alertas sin valores fijos en código."""
    CACHE_KEY = 'parametros_sistema_activos'
    CATEGORIAS = [
        ('FUNCION', 'Función del Sistema'),
        ('MENSAJE', 'Mensaje de Usuario'),
        ('ALERTA', 'Plantilla / Regla de Alerta'),
    ]

    clave = models.CharField(max_length=60, unique=True)
    categoria = models.CharField(max_length=20, choices=CATEGORIAS, default='FUNCION')
    valor = models.TextField()
    descripcion = models.CharField(max_length=200, blank=True, default='')
    activo = models.BooleanField(default=True)
    actualizado_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['categoria', 'clave']

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        cache.delete(self.CACHE_KEY)

    def delete(self, *args, **kwargs):
        res = super().delete(*args, **kwargs)
        cache.delete(self.CACHE_KEY)
        return res

    def __str__(self):
        return f"{self.clave} = {self.valor[:40]}"

    @classmethod
    def obtener(cls, clave, default=''):
        try:
            datos = cache.get(cls.CACHE_KEY)
            if datos is None:
                datos = dict(cls.objects.filter(activo=True).values_list('clave', 'valor'))
                cache.set(cls.CACHE_KEY, datos, timeout=60)
            return datos.get(clave, default)
        except Exception:
            return default


class ConfiguracionSeguridad(models.Model):
    max_intentos_fallidos = models.PositiveIntegerField(
        default=5,
        help_text="Cantidad máxima de intentos fallidos antes de bloquear la cuenta."
    )
    minutos_bloqueo = models.PositiveIntegerField(
        default=15,
        help_text="Tiempo de bloqueo en minutos tras superar el máximo de intentos."
    )
    captcha_habilitado = models.BooleanField(
        default=True,
        help_text="Exige verificación antisuplantación (Turnstile/CAPTCHA) en el login web."
    )
    actualizado_en = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Configuración de Seguridad"
        verbose_name_plural = "Configuración de Seguridad"

    def __str__(self):
        return f"Máx. {self.max_intentos_fallidos} intentos / Bloqueo {self.minutos_bloqueo} min"

    @classmethod
    def obtener(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class ControlBloqueoLogin(models.Model):
    username = models.CharField(max_length=150, unique=True, db_index=True)
    intentos_fallidos = models.PositiveIntegerField(default=0)
    bloqueado_hasta = models.DateTimeField(null=True, blank=True)
    ultimo_intento = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.username} ({self.intentos_fallidos} intentos)"