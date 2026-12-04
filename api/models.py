from datetime import timedelta
from django.db import models
from django.db.models import F, Q
from django.contrib.auth.models import User
from django.utils import timezone
import secrets


# =====================================================
# 1. PERFIL DE USUARIO (Para dirección y contacto)
# =====================================================
class PerfilUsuario(models.Model):
    usuario = models.OneToOneField(User, on_delete=models.CASCADE, related_name='perfil')
    telefono = models.CharField(max_length=20, blank=True, null=True)
    direccion = models.CharField(max_length=255, blank=True, null=True)

    def __str__(self):
        return f"Perfil de {self.usuario.username}"


# =====================================================
# 2. DISPOSITIVOS Y CULTIVOS
# =====================================================
class Dispositivo(models.Model):
    MINUTOS_TIMEOUT_CONEXION = 10  # Si no transmite en 10 min, se considera desconectado

    mac_address = models.CharField(max_length=17, unique=True, help_text="MAC del ESP32")
    usuario_encargado = models.ForeignKey(User, on_delete=models.CASCADE, related_name='dispositivos')
    nombre_instalacion = models.CharField(max_length=100)
    estado_conexion = models.BooleanField(default=False)
    ultima_comunicacion = models.DateTimeField(null=True, blank=True, help_text="Última telemetría recibida")
    fecha_registro = models.DateTimeField(auto_now_add=True)
    latitud = models.FloatField(null=True, blank=True, help_text="Latitud para Google Maps")
    longitud = models.FloatField(null=True, blank=True, help_text="Longitud para Google Maps")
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
        """Detección automática de conexión basada en la última transmisión."""
        if not self.ultima_comunicacion:
            return False
        limite = timezone.now() - timedelta(minutes=self.MINUTOS_TIMEOUT_CONEXION)
        return self.ultima_comunicacion >= limite

    def __str__(self):
        return f"{self.nombre_instalacion} - {self.mac_address}"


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
            return f"¡{self.tipo_planta} lista para cosechar hoy!"
        if dias == 1:
            return f"Mañana estará lista tu cosecha de {self.tipo_planta}."
        return f"En {dias} días más tu cultivo de {self.tipo_planta} estará listo."

    def __str__(self):
        return f"{self.tipo_planta} ({self.dispositivo.nombre_instalacion})"


class ReglaUmbral(models.Model):
    VARIABLE_CHOICES = [
        ('TEMP', 'Temperatura'),
        ('PH', 'Nivel de pH'),
        ('AGUA', 'Nivel de Agua'),
        ('NUT_A', 'Nutriente A'),
        ('NUT_B', 'Nutriente B'),
    ]
    cultivo = models.ForeignKey(Cultivo, on_delete=models.CASCADE, related_name='reglas')
    variable = models.CharField(max_length=10, choices=VARIABLE_CHOICES)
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
# 3. MEDICIONES Y ALERTAS
# =====================================================
class Medicion(models.Model):
    dispositivo = models.ForeignKey(Dispositivo, on_delete=models.CASCADE, related_name='mediciones')
    temperatura = models.FloatField(null=True, blank=True)
    nivel_agua = models.FloatField(null=True, blank=True)
    ph = models.FloatField(null=True, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)
    nutriente_a = models.FloatField(null=True, blank=True, help_text="Nivel del Componente A (Nutrientes)")
    nutriente_b = models.FloatField(null=True, blank=True, help_text="Nivel del Componente B (Nutrientes)")
    idempotency_key = models.CharField(
        max_length=64, null=True, blank=True, unique=True,
        help_text="Clave opcional para evitar duplicados en reintentos offline"
    )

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
    variable = models.CharField(max_length=10, choices=ReglaUmbral.VARIABLE_CHOICES, null=True, blank=True)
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
# 4. INFORMES DE FALLA (Para el flujo Admin -> Supervisor)
# =====================================================
class InformeFalla(models.Model):
    ESTADOS = [
        ('POR_ASIGNAR', 'Reportado por Cliente (Por Asignar)'),
        ('PENDIENTE', 'Pendiente de Revisión'),
        ('REVISION', 'En Revisión por Supervisor'),
        ('RESUELTO', 'Problema Resuelto'),
    ]

    dispositivo = models.ForeignKey(Dispositivo, on_delete=models.CASCADE, related_name='informes_falla')
    administrador_creador = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='informes_creados'
    )
    supervisor_asignado = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='informes_asignados'
    )

    reporte_cliente = models.TextField(null=True, blank=True, help_text="Motivo o descripción enviada por el cliente desde la app")
    descripcion = models.TextField(blank=True, default='', help_text="Detalles técnicos agregados por el Administrador")
    estado = models.CharField(max_length=20, choices=ESTADOS, default='PENDIENTE')

    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    comentario_resolucion = models.TextField(null=True, blank=True, help_text="Feedback técnico de cómo se solucionó")
    fecha_resolucion = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=['estado', '-fecha_creacion'], name='idx_falla_estado_fecha'),
        ]

    def __str__(self):
        return f"Informe de {self.dispositivo.nombre_instalacion} - {self.get_estado_display()}"


# =====================================================
# 5. BITÁCORA DE AUDITORÍA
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
    accion = models.CharField(max_length=20, choices=ACCIONES)
    modelo = models.CharField(max_length=50)
    objeto_id = models.CharField(max_length=50, blank=True, default='')
    detalle = models.TextField(blank=True, default='')
    ip_origen = models.GenericIPAddressField(null=True, blank=True)
    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['accion', '-fecha'], name='idx_auditoria_accion_fecha'),
            models.Index(fields=['modelo', '-fecha'], name='idx_auditoria_modelo_fecha'),
        ]
        ordering = ['-fecha']

    def __str__(self):
        user_str = self.usuario.username if self.usuario else 'Anónimo'
        return f"[{self.accion}] {self.modelo} por {user_str}"

class ConfiguracionSeguridad(models.Model):
    max_intentos_fallidos = models.PositiveIntegerField(
        default=5,
        help_text="Cantidad máxima de intentos fallidos antes de bloquear la cuenta."
    )
    minutos_bloqueo = models.PositiveIntegerField(
        default=15,
        help_text="Tiempo de bloqueo en minutos tras superar el máximo de intentos."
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