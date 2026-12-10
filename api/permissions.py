from rest_framework.permissions import BasePermission, SAFE_METHODS


def tiene_rol(usuario, rol):
    if not usuario or not usuario.is_authenticated:
        return False
    if usuario.is_superuser:
        return True
    return usuario.groups.filter(name=rol).exists()


def es_administrador(usuario):
    return tiene_rol(usuario, 'ADMINISTRADOR')


def es_supervisor(usuario):
    return tiene_rol(usuario, 'SUPERVISOR')


def es_tecnico(usuario):
    return tiene_rol(usuario, 'TECNICO')


def es_cliente(usuario):
    return tiene_rol(usuario, 'CLIENTE')


def es_staff_aquaplants(usuario):
    return es_administrador(usuario) or es_supervisor(usuario) or es_tecnico(usuario)


class EsAdministrador(BasePermission):
    message = 'No tienes permisos de administrador.'

    def has_permission(self, request, view):
        return es_administrador(request.user)


class SoloLecturaOAdministrador(BasePermission):
    message = 'Solo los administradores pueden crear, modificar o eliminar este recurso.'

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        if request.method in SAFE_METHODS:
            return True
        return es_administrador(request.user)


class EsAdministradorOSupervisor(BasePermission):
    message = 'No tienes permisos para acceder a este recurso.'

    def has_permission(self, request, view):
        return es_administrador(request.user) or es_supervisor(request.user)

    def has_object_permission(self, request, view, obj):
        if es_administrador(request.user):
            return True
        if es_supervisor(request.user):
            return request.method in SAFE_METHODS
        return False


class EsTecnico(BasePermission):
    message = 'Este recurso está disponible solo para personal Técnico.'

    def has_permission(self, request, view):
        return es_tecnico(request.user) or es_administrador(request.user)


class EsCliente(BasePermission):
    message = 'Este recurso está disponible para clientes.'

    def has_permission(self, request, view):
        return es_cliente(request.user)