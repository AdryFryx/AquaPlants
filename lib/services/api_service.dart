import 'dart:async';
import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:http/http.dart' as http;

class ApiService {
  final String baseUrl = 'https://aquaplants.onrender.com/api';
  static const _storage = FlutterSecureStorage();
  static const _timeout = Duration(seconds: 15);

  static const _keyAccess = 'jwt_access';
  static const _keyRefresh = 'jwt_refresh';

  Future<String?> _getAccessToken() => _storage.read(key: _keyAccess);
  Future<String?> _getRefreshToken() => _storage.read(key: _keyRefresh);

  /// Verifica si existe una sesión guardada al iniciar la app
  Future<bool> tieneSesionActiva() async {
    final access = await _getAccessToken();
    final refresh = await _getRefreshToken();
    return (access != null && access.isNotEmpty) ||
        (refresh != null && refresh.isNotEmpty);
  }

  /// INICIAR SESIÓN (devuelve null si fue exitoso, o mensaje de error)
  Future<String?> login(String email, String password) async {
    try {
      final response = await http
          .post(
            Uri.parse('$baseUrl/token/'),
            headers: {'Content-Type': 'application/json'},
            body: jsonEncode({
              'username': email.trim(),
              'password': password,
            }),
          )
          .timeout(_timeout);

      if (response.statusCode == 200) {
        final data = jsonDecode(response.body);
        await _storage.write(key: _keyAccess, value: data['access']);
        if (data['refresh'] != null) {
          await _storage.write(key: _keyRefresh, value: data['refresh']);
        }
        return null;
      }

      if (response.statusCode == 429) {
        return 'Demasiados intentos. Espera un minuto antes de reintentar.';
      }

      return 'Credenciales incorrectas.';
    } on TimeoutException {
      return 'El servidor tardó demasiado en responder. Reintenta.';
    } catch (e) {
      debugPrint('Error de conexión en login: $e');
      return 'Sin conexión con el servidor.';
    }
  }

  Future<Map<String, dynamic>> solicitarResetPassword(String email) async {
    try {
      final response = await http
          .post(
            Uri.parse('$baseUrl/password-reset/'),
            headers: {'Content-Type': 'application/json'},
            body: jsonEncode({'email': email.trim()}),
          )
          .timeout(_timeout);

      final body = jsonDecode(response.body);
      final mensaje = body['detail']?.toString() ?? 'Solicitud procesada.';
      return {
        'ok': response.statusCode == 200,
        'mensaje': mensaje,
      };
    } catch (_) {
      return {
        'ok': false,
        'mensaje': 'Error de conexión. Verifica tu internet e intenta nuevamente.',
      };
    }
  }

  /// CERRAR SESIÓN
  Future<void> logout() async {
    await _storage.delete(key: _keyAccess);
    await _storage.delete(key: _keyRefresh);
  }

  /// Renueva el access token usando el refresh token guardado
  Future<bool> _refreshToken() async {
    try {
      final refresh = await _getRefreshToken();
      if (refresh == null || refresh.isEmpty) return false;

      final response = await http
          .post(
            Uri.parse('$baseUrl/token/refresh/'),
            headers: {'Content-Type': 'application/json'},
            body: jsonEncode({'refresh': refresh}),
          )
          .timeout(_timeout);

      if (response.statusCode == 200) {
        final data = jsonDecode(response.body);
        await _storage.write(key: _keyAccess, value: data['access']);
        if (data['refresh'] != null) {
          await _storage.write(key: _keyRefresh, value: data['refresh']);
        }
        return true;
      }

      await logout();
      return false;
    } catch (e) {
      debugPrint('Error al refrescar token: $e');
      return false;
    }
  }

  /// Wrapper centralizado para peticiones autenticadas con auto-refresh ante 401
  Future<http.Response?> _authorizedRequest(
    Future<http.Response> Function(Map<String, String> headers) requestFn,
  ) async {
    String? token = await _getAccessToken();
    if (token == null) return null;

    var headers = {
      'Content-Type': 'application/json',
      'Authorization': 'Bearer $token',
    };

    var response = await requestFn(headers).timeout(_timeout);

    if (response.statusCode == 401) {
      final refreshed = await _refreshToken();
      if (!refreshed) return response;

      token = await _getAccessToken();
      if (token == null) return response;

      headers['Authorization'] = 'Bearer $token';
      response = await requestFn(headers).timeout(_timeout);
    }

    return response;
  }

  // OBTENER MEDICIONES
Future<List<dynamic>> getMediciones({
  int? dias,
  String? fecha,
  int? dispositivoId,
}) async {
  try {
    final params = <String, String>{};
    if (fecha != null && fecha.isNotEmpty) {
      params['fecha'] = fecha;
    } else if (dias != null) {
      params['dias'] = dias.toString();
    }
    if (dispositivoId != null) {
      params['dispositivo_id'] = dispositivoId.toString();
    }

    final uri = Uri.parse('$baseUrl/mediciones/').replace(
      queryParameters: params.isNotEmpty ? params : null,
    );

    final response = await _authorizedRequest(
      (headers) => http.get(uri, headers: headers),
    );

    if (response != null && response.statusCode == 200) {
      return jsonDecode(response.body);
    }
    return [];
  } catch (e) {
    debugPrint('Error al obtener mediciones: $e');
    return [];
  }
}

  // OBTENER CONFIGURACIÓN DEL CULTIVO
  Future<dynamic> obtenerConfiguracion() async {
    try {
      final response = await _authorizedRequest(
        (headers) =>
            http.get(Uri.parse('$baseUrl/configuracion/'), headers: headers),
      );

      if (response != null && response.statusCode == 200) {
        return jsonDecode(response.body) as Map<String, dynamic>;
      }
      return null;
    } catch (e) {
      debugPrint('Error al obtener configuración: $e');
      return null;
    }
  }

  // GUARDAR CONFIGURACIÓN DEL CULTIVO (incluye nutrientes A y B)
  Future<bool> guardarConfiguracion(
    String tipoPlanta,
    String tempMin,
    String tempMax,
    String phMin,
    String phMax,
    String aguaMin,
    String aguaMax, {
    String? nutAMin,
    String? nutAMax,
    String? nutBMin,
    String? nutBMax,
  }) async {
    try {
      final payload = <String, dynamic>{
        'tipo_planta': tipoPlanta.trim(),
        'temp_min': double.parse(tempMin),
        'temp_max': double.parse(tempMax),
        'ph_min': double.parse(phMin),
        'ph_max': double.parse(phMax),
        'agua_min': double.parse(aguaMin),
        'agua_max': double.parse(aguaMax),
      };

      if (nutAMin != null &&
          nutAMax != null &&
          nutAMin.isNotEmpty &&
          nutAMax.isNotEmpty) {
        payload['nut_a_min'] = double.parse(nutAMin);
        payload['nut_a_max'] = double.parse(nutAMax);
      }
      if (nutBMin != null &&
          nutBMax != null &&
          nutBMin.isNotEmpty &&
          nutBMax.isNotEmpty) {
        payload['nut_b_min'] = double.parse(nutBMin);
        payload['nut_b_max'] = double.parse(nutBMax);
      }

      final response = await _authorizedRequest(
        (headers) => http.post(
          Uri.parse('$baseUrl/configuracion/'),
          headers: headers,
          body: jsonEncode(payload),
        ),
      );

      return response != null && response.statusCode == 200;
    } catch (e) {
      debugPrint('Error al guardar configuración: $e');
      return false;
    }
  }

  // OBTENER ALERTAS
  Future<List<dynamic>> getAlertas({bool incluirResueltas = false}) async {
    try {
      final uri = Uri.parse('$baseUrl/alertas/').replace(
        queryParameters: incluirResueltas ? {'incluir_resueltas': 'true'} : null,
      );

      final response = await _authorizedRequest(
        (headers) => http.get(uri, headers: headers),
      );

      if (response != null && response.statusCode == 200) {
        return jsonDecode(response.body);
      }
      return [];
    } catch (e) {
      debugPrint('Error al obtener alertas: $e');
      return [];
    }
  }

  // RESOLVER ALERTA
  Future<bool> resolverAlerta(int id) async {
    try {
      final response = await _authorizedRequest(
        (headers) => http.post(
          Uri.parse('$baseUrl/alertas/'),
          headers: headers,
          body: jsonEncode({'id': id}),
        ),
      );

      return response != null && response.statusCode == 200;
    } catch (e) {
      debugPrint('Error al resolver alerta: $e');
      return false;
    }
  }

  // REPORTAR FALLA (CLIENTE -> ADMIN)
  Future<bool> reportarFalla(
    String motivo,
    String detalle, {
    String tipoIncidencia = 'TECNICA',
  }) async {
    try {
      final response = await _authorizedRequest(
        (headers) => http.post(
          Uri.parse('$baseUrl/reportar-falla/'),
          headers: headers,
          body: jsonEncode({
            'tipo_incidencia': tipoIncidencia,
            'motivo': motivo,
            'detalle': detalle,
          }),
        ),
      );

      return response != null && response.statusCode == 201;
    } catch (e) {
      debugPrint('Error al reportar falla: $e');
      return false;
    }
  }

  // OBTENER PLANTACIONES ASIGNADAS AL USUARIO
  Future<List<dynamic>> getMisCultivos() async {
    try {
      final response = await _authorizedRequest(
        (headers) =>
            http.get(Uri.parse('$baseUrl/mis-cultivos/'), headers: headers),
      );

      if (response != null && response.statusCode == 200) {
        return jsonDecode(response.body);
      }
      return [];
    } catch (e) {
      debugPrint('Error al cargar cultivos: $e');
      return [];
    }
  }
}