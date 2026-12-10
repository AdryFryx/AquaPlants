import re
from django.contrib.auth.models import User, Group
from django.contrib.auth.password_validation import validate_password
from django.db import transaction

from rest_framework import serializers

from .models import Dispositivo, Medicion

MAC_REGEX = re.compile(r'^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$')


class DispositivoSerializer(serializers.ModelSerializer):
    esta_en_linea = serializers.ReadOnlyField()

    class Meta:
        model = Dispositivo
        fields = '__all__'


class MedicionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Medicion
        fields = '__all__'


class TelemetriaIoTSerializer(serializers.Serializer):
    mac_address = serializers.CharField(max_length=17)
    temperatura = serializers.FloatField(min_value=-10.0, max_value=60.0)
    humedad_ambiente = serializers.FloatField(min_value=0.0, max_value=100.0, required=False, allow_null=True)
    nivel_agua = serializers.FloatField(min_value=0.0, max_value=100.0)
    latitud = serializers.FloatField(min_value=-90.0, max_value=90.0, required=False, allow_null=True)
    longitud = serializers.FloatField(min_value=-180.0, max_value=180.0, required=False, allow_null=True)
    ph = serializers.FloatField(min_value=0.0, max_value=14.0, required=False, allow_null=True)
    nutriente_a = serializers.FloatField(min_value=0.0, max_value=20.0, required=False, allow_null=True)
    nutriente_b = serializers.FloatField(min_value=0.0, max_value=20.0, required=False, allow_null=True)
    lecturas_extra = serializers.DictField(required=False, default=dict)
    idempotency_key = serializers.CharField(
        max_length=64, required=False, allow_blank=True, allow_null=True
    )

    def validate_mac_address(self, value):
        mac = value.strip().upper()
        if not MAC_REGEX.match(mac):
            raise serializers.ValidationError(
                'Formato de MAC inválido. Debe ser XX:XX:XX:XX:XX:XX.'
            )
        return mac

    def validate_idempotency_key(self, value):
        if value is None:
            return None
        limpia = value.strip()
        return limpia or None


class RegistroSerializer(serializers.ModelSerializer):

    password = serializers.CharField(
        write_only=True,
        style={'input_type': 'password'}
    )

    confirmar_password = serializers.CharField(
        write_only=True,
        style={'input_type': 'password'}
    )

    class Meta:
        model = User
        fields = [
            'username',
            'first_name',
            'last_name',
            'email',
            'password',
            'confirmar_password'
        ]

    def validate_email(self, value):
        value = value.strip().lower()

        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError(
                'Este correo ya está registrado.'
            )

        return value

    def validate(self, attrs):
        password = attrs.get('password')
        confirmar_password = attrs.pop('confirmar_password')

        if password != confirmar_password:
            raise serializers.ValidationError({
                'confirmar_password': 'Las contraseñas no coinciden.'
            })

        usuario = User(
            username=attrs.get('username'),
            email=attrs.get('email'),
            first_name=attrs.get('first_name'),
            last_name=attrs.get('last_name')
        )

        validate_password(password, user=usuario)

        return attrs

    @transaction.atomic
    def create(self, validated_data):
        password = validated_data.pop('password')

        usuario = User.objects.create_user(
            password=password,
            **validated_data
        )

        grupo, _ = Group.objects.get_or_create(
            name='CLIENTE'
        )

        usuario.groups.add(grupo)

        return usuario